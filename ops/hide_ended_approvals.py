#!/usr/bin/env python3
"""临时操作：把主聊天里已结束（已作废 / 已过期 / 已拒绝）的审批卡藏起来，录屏前后可重复用。

背景：0.3.9.79 的线上 Core 还没有「删审批卡」（approvals.delete 在 claude/card-delete，等发版）。线上 Core 不重启，所以这里不走 Core 进程，
直接对 pam.db 做最小改动：把这几张卡的 approvals.audit 置 1。approvals.list 从一开始就只列 audit=0 的（审计行不出卡，sentinel.for_session），
所以各端下次拉列表（刷新、重开聊天）就不再带它们；同时删掉补推表 events 里这几张卡的 approval.* 事件，断线重连不会把卡送回去。
行本身、状态、结果都留着；不读也不输出任何正文（只看 id、状态、时间、卡种、渠道、作废原因这几个结构字段）。

默认只列出（--dry-run 等价）；--apply 才改，改之前先用 sqlite 在线备份 API 备份整库（不停 Core，分页拷、不占写锁），备份文件路径和改了哪几行写进同目录 .json 清单。
只动：audit=0、status 不是 pending、在主聊天里（会话是主聊天，或来源是定时任务 / 点子 / 动态 / 主动提醒）、
      status 在 --statuses 里（默认 timed_out,denied，也就是「没执行」的那两类）、已结束至少 --min-age-min 分钟（默认 10）、
      发起它的手机任务（approvals.turn_id = phone_runs.run_id）已经不在跑的卡。进行中的、普通对话、用户自己的消息一律不碰。
--ids 显式指定时只处理这几个（仍然必须已结束、在主聊天里、手机任务不在跑；不看 --statuses / --min-age-min）。

用法：
  python3 ops/hide_ended_approvals.py                         # 列出会处理哪些（不改）
  python3 ops/hide_ended_approvals.py --apply                 # 备份后执行
  python3 ops/hide_ended_approvals.py --ids apr_xxx apr_yyy --apply
  python3 ops/hide_ended_approvals.py --restore <备份.json>   # 回滚：把清单里的行 audit 改回 0、补回删掉的事件（默认也只列；加 --apply 才执行）
  --db 换库路径（默认 ~/.pam/pam.db）；--backup-dir 换备份目录（默认 ~/pam-archive）
刷新生效：Mac / 网页刷新页面，手机重开聊天；Android 本进程里已经载入的卡要杀掉重开才消失（客户端按 id 合并列表、不会因列表里少了就去掉）。
线上写操作只在用户明确要求时做；正式的做法是 claude/card-delete 的 approvals.delete（发版后用 App 里的「删除」）。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

MAIN_CARD_ORIGINS = ("schedule", "idea", "feed", "proactive")  # 同 core/src/pam/jobs/origins.py：这些来源的卡本来就回主聊天
EVENT_TYPES = ("approval.requested", "approval.decided", "approval.later")
VOID = {"stopped": "喊停", "archived": "对话归档", "ended": "任务结束", "dismissed": "选了不用了", "overflow": "堆太多清理", "expired": "放太久", "gone": "任务不在了", "replaced": "被新的代替"}


def connect(path: str, rw: bool) -> sqlite3.Connection:
    uri = f"file:{path}?mode={'rw' if rw else 'ro'}"
    c = sqlite3.connect(uri, uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=30000")
    return c


def main_session(c: sqlite3.Connection) -> str:
    r = c.execute("SELECT session_id FROM sessions WHERE kind='main' AND json_extract(context,'$.bot_id') IS NULL ORDER BY created_at LIMIT 1").fetchone()
    if not r:
        sys.exit("找不到主聊天会话")
    return r["session_id"]


def describe(r: sqlite3.Row) -> dict:
    t = lambda x: time.strftime("%m-%d %H:%M:%S", time.localtime(x)) if x else ""  # noqa: E731
    return {"id": r["approval_id"], "created": t(r["created_at"]), "decided": t(r["decided_at"]), "status": r["status"], "kind": r["kind"] or "", "channel": r["channel"] or "",
            "via": VOID.get(r["via"], r["via"] or ""), "origin": r["origin"], "run_state": r["run_state"] or ""}


SELECT = ("SELECT a.approval_id, a.status, a.origin, a.created_at, a.decided_at, a.audit, a.turn_id, json_extract(a.card,'$.kind') AS kind, json_extract(a.card,'$.channel') AS channel,"
          " json_extract(a.decided_by,'$.via') AS via, p.status AS run_state, p.ended_at AS run_ended FROM approvals a LEFT JOIN phone_runs p ON p.run_id=a.turn_id")


def candidates(c: sqlite3.Connection, a: argparse.Namespace) -> tuple[list[sqlite3.Row], list[tuple[str, str]]]:
    """返回 (要处理的, 跳过的 [(id, 原因)])。"""
    main = main_session(c)
    where = f"a.audit=0 AND (a.session_id=? OR a.origin IN ({','.join('?' * len(MAIN_CARD_ORIGINS))}))"
    rows = c.execute(f"{SELECT} WHERE {where} AND a.status!='pending' ORDER BY a.created_at", (main, *MAIN_CARD_ORIGINS)).fetchall()
    by_id = {r["approval_id"]: r for r in rows}
    ok: list[sqlite3.Row] = []
    skip: list[tuple[str, str]] = []
    if a.ids:
        for i in a.ids:
            r = by_id.get(i)
            if not r:
                row = c.execute("SELECT status, audit, session_id FROM approvals WHERE approval_id=?", (i,)).fetchone()
                skip.append((i, "不存在" if not row else "还在等批准，不动" if row["status"] == "pending" else "已经藏过（audit=1）" if row["audit"] else "不在主聊天里"))
                continue
            ok.append(r)
    else:
        statuses = set(a.statuses.split(","))
        for r in rows:
            if r["status"] not in statuses:
                skip.append((r["approval_id"], f"状态 {r['status']} 不在 --statuses 里"))
            elif (r["decided_at"] or r["created_at"]) > time.time() - a.min_age_min * 60:
                skip.append((r["approval_id"], f"结束不到 {a.min_age_min} 分钟"))
            else:
                ok.append(r)
    out = []
    for r in ok:
        if r["turn_id"] and r["run_state"] is not None and r["run_ended"] is None:
            skip.append((r["approval_id"], f"发起它的手机任务还在跑（{r['run_state']}），不动"))
        else:
            out.append(r)
    return out, skip


def backup(path: str, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"pam-before-hide-approvals-{time.strftime('%Y%m%d-%H%M%S')}.db"
    src = connect(path, rw=False)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst, pages=2000, sleep=0.02)  # 在线备份：每次拷 2000 页、歇 20ms，Core 照常读写
        ok = dst.execute("PRAGMA quick_check").fetchone()[0]
        if ok != "ok":
            raise SystemExit(f"备份校验失败：{ok}")
    finally:
        dst.close()
        src.close()
    os.chmod(dest, 0o600)
    return dest


def apply(a: argparse.Namespace, rows: list[sqlite3.Row]) -> None:
    ids = [r["approval_id"] for r in rows]
    bak = backup(a.db, Path(a.backup_dir).expanduser())
    manifest = bak.with_suffix(".json")
    manifest.write_text(json.dumps({"db": a.db, "backup": str(bak), "ids": ids, "made_at": time.time(), "note": "audit 0→1，并删了这几张卡的 approval.* 补推事件"}, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(manifest, 0o600)
    print(f"备份：{bak}\n清单：{manifest}")
    c = connect(a.db, rw=True)
    try:
        c.execute("BEGIN IMMEDIATE")
        n = e = 0
        for i in ids:
            n += c.execute("UPDATE approvals SET audit=1 WHERE approval_id=? AND audit=0 AND status!='pending'", (i,)).rowcount
            e += c.execute(f"DELETE FROM events WHERE type IN ({','.join('?' * len(EVENT_TYPES))}) AND json_extract(payload,'$.approval_id')=?", (*EVENT_TYPES, i)).rowcount
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    finally:
        c.close()
    print(f"已处理 {n} 张卡（audit→1），删掉补推事件 {e} 条。回滚：python3 {sys.argv[0]} --restore {manifest} --apply")


def restore(a: argparse.Namespace) -> None:
    m = json.loads(Path(a.restore).expanduser().read_text(encoding="utf-8"))
    ids, bak = m["ids"], m["backup"]
    print(f"回滚 {len(ids)} 张：{', '.join(ids)}（来自备份 {bak}）")
    if not a.apply:
        print("（只列出；加 --apply 才执行）")
        return
    c = connect(a.db, rw=True)
    try:
        c.execute("ATTACH DATABASE ? AS bak", (bak,))
        c.execute("BEGIN IMMEDIATE")
        q = ",".join("?" * len(ids))
        n = c.execute(f"UPDATE approvals SET audit=0 WHERE approval_id IN ({q}) AND audit=1", ids).rowcount
        e = c.execute(f"INSERT OR IGNORE INTO main.events SELECT * FROM bak.events WHERE type IN ({','.join('?' * len(EVENT_TYPES))}) AND json_extract(payload,'$.approval_id') IN ({q})",
                      (*EVENT_TYPES, *ids)).rowcount
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    finally:
        c.close()
    print(f"已恢复 {n} 张卡（audit→0），补回事件 {e} 条。")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(Path("~/.pam/pam.db").expanduser()))
    ap.add_argument("--backup-dir", default="~/pam-archive")
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--statuses", default="timed_out,denied", help="默认只处理没执行的：timed_out（作废 / 过期）、denied")
    ap.add_argument("--min-age-min", type=float, default=10)
    ap.add_argument("--apply", action="store_true", help="真的改（默认只列出）")
    ap.add_argument("--dry-run", action="store_true", help="只列出（默认就是）")
    ap.add_argument("--restore", help="按备份清单 .json 回滚")
    a = ap.parse_args()
    if a.restore:
        return restore(a)
    c = connect(a.db, rw=False)
    rows, skip = candidates(c, a)
    c.close()
    print(f"会处理 {len(rows)} 张（主聊天、已结束、没执行、手机任务不在跑）：")
    for r in rows:
        d = describe(r)
        print(f"  {d['id']}  建于 {d['created']}  结束 {d['decided']}  {d['status']}  卡种 {d['kind']}/{d['channel']}  原因 {d['via']}  来源 {d['origin']}")
    for i, why in skip:
        print(f"  跳过 {i}：{why}")
    if a.apply and not a.dry_run:
        if not rows:
            return print("没有要处理的。")
        apply(a, rows)
    else:
        print("（只列出，没改任何东西；确认后加 --apply）")


if __name__ == "__main__":
    main()
