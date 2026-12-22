#!/usr/bin/env python3
"""线上收尾：把之前「临时隐藏」的审批卡改成真删除（approvals.delete，软删除），并撤掉临时隐藏。

背景：0.3.9.79 的线上 Core 没有 approvals.delete，录屏前用 ops/hide_ended_approvals.py 把已结束的卡藏了——做法是直接改 pam.db：approvals.audit 0→1
（approvals.list 只列 audit=0），并删掉补推表 events 里这几张卡的 approval.* 事件；改之前整库备份在 daheng ~/pam-archive/pam-before-hide-approvals-*.db，
同名 .json 清单里是被藏的 id。0.3.9.80 起 Core 有 approvals.delete（sentinel.delete_card：设 approvals.deleted_at、删补推事件、广播 approval.deleted），
但它把 audit=1 的行当「自动放行的审计记录」，回 not_found——所以要先把 audit 改回 0，再调 approvals.delete；这个脚本把两步绑在一起，一张一张做。

每张卡的处理（先看它现在的样子，只处理已结束的）：
  已结束 + audit=1（临时隐藏的）      → audit→0 → approvals.delete；删失败就立刻把 audit 改回 1（不会留下一张重新露出来的卡）
  已结束 + audit=0（已经露出来）      → 直接 approvals.delete
  已经 deleted_at（删过了）            → 跳过（幂等）
  还在等批准 pending / 发起它的手机任务还在跑 → 保留，不动，列出来
  行不存在                             → 跳过
「没执行」的卡（timed_out / denied：付款没付、短信没发）也是已结束，默认一并删；删除只是软删除，行、状态、结果、授权来源都留着，要保留哪张用 --exclude 点名。

用法（默认 --dry-run，只读；--apply 才改；--rollback 撤销上一次 --apply）：
  python3 ops/approvals_hide_to_delete.py                       # 看这批卡现在的样子和计划（只读 daheng 的 pam.db，不连 Core）
  python3 ops/approvals_hide_to_delete.py --apply               # 执行：Core 探测 → 逐张解除隐藏并删除 → 核对 → 写清单
  python3 ops/approvals_hide_to_delete.py --rollback            # 看上一次 --apply 能撤销什么（清单默认取最新的一份；加 --apply 才执行）
  python3 ops/approvals_hide_to_delete.py --rollback --apply    # 撤销：deleted_at 清掉、audit 回 1（回到「临时隐藏」的样子）；--visible 则 audit 回 0（卡重新出现）
  --ids apr_x apr_y     只处理这几张（默认 = daheng ~/pam-archive/pam-before-hide-approvals-*.json 清单里的全部 id）
  --exclude apr_z       从默认集合里去掉（用来保留）
  --ssh daheng          Core 所在机器（默认 daheng）；DB 的读写和 Core 的 RPC 隧道都走它
  --db PATH             不走 ssh，直接读写本机这份 pam.db（脚本拷到 Core 机器上跑，或测试用的隔离库）
  --core-url URL        Core 的明文 /v1/ws 地址（已有的 ssh -L 隧道，如 http://127.0.0.1:28810）；不给就用 ops/core_tunnel.py 开一条到 --ssh 机器 18810 的隧道
  --token-file PATH     owner 令牌文件（默认 ~/.cache/familiar-demo/token-28810-familiar-demo-drv；只用来连接，从不打印）
  --manifest PATH       --apply 写 / --rollback 读的清单（默认 ~/.cache/familiar-demo/approvals-delete-<时间>.json；rollback 取最新）

安全：发版期间不碰线上——用了 --ssh / --core-url 时，本机有 release_now.sh / release_ota.sh / release_daheng_build.sh 在跑就直接拒绝（--force-during-release 才越过）。
线上 DB 的写只有两种：audit 0↔1（解除 / 恢复隐藏）和 deleted_at（rollback 清掉）；都是单行 UPDATE、BEGIN IMMEDIATE、busy_timeout 30s，Core 照常读写。
不读也不输出任何卡的正文（只看 id、状态、时间、卡种、渠道、作废原因这几个结构字段）。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(globals().get("__file__", ".")).resolve().parent  # 经 ssh 从 stdin 跑时没有 __file__
TOKEN_DIR = Path.home() / ".cache" / "familiar-demo"
DEFAULT_TOKEN = TOKEN_DIR / "token-28810-familiar-demo-drv"
MANIFEST_GLOB = "approvals-delete-*.json"
RELEASE_PROCS = ("release_now.sh", "release_ota.sh", "release_daheng_build.sh")
EVENT_TYPES = ("approval.requested", "approval.decided", "approval.later")
VOID = {"stopped": "喊停", "archived": "对话归档", "ended": "任务结束", "dismissed": "选了不用了", "overflow": "堆太多清理", "expired": "放太久", "gone": "任务不在了", "replaced": "被新的代替"}
UNEXECUTED = {"timed_out", "denied"}


# ======================================================================================================
# 数据库侧（本机直接跑，或经 ssh 在 Core 机器上跑同一份代码）
# ======================================================================================================
def connect(path: str, rw: bool) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{os.path.expanduser(path)}?mode={'rw' if rw else 'ro'}", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=30000")
    return c


def _tm(x):
    return time.strftime("%m-%d %H:%M", time.localtime(x)) if x else ""


def op_inspect(c: sqlite3.Connection, ids: list[str]) -> dict:
    """每张卡现在的样子（结构字段）。库里没有 deleted_at 列 = Core 还没带 approvals.delete 的版本。"""
    cols = {r[1] for r in c.execute("PRAGMA table_info(approvals)")}
    has_deleted = "deleted_at" in cols
    out: dict[str, dict] = {}
    for i in ids:
        r = c.execute("SELECT a.approval_id, a.status, a.origin, a.session_id, a.audit, a.created_at, a.decided_at, a.turn_id, "
                      + ("a.deleted_at" if has_deleted else "NULL AS deleted_at")
                      + ", json_extract(a.card,'$.kind') AS kind, json_extract(a.card,'$.channel') AS channel, json_extract(a.decided_by,'$.via') AS via,"
                      " a.tool, p.status AS run_state, p.ended_at AS run_ended FROM approvals a LEFT JOIN phone_runs p ON p.run_id=a.turn_id WHERE a.approval_id=?", (i,)).fetchone()
        if not r:
            out[i] = {"found": False}
            continue
        events = c.execute(f"SELECT COUNT(*) FROM events WHERE type IN ({','.join('?' * len(EVENT_TYPES))}) AND json_extract(payload,'$.approval_id')=?", (*EVENT_TYPES, i)).fetchone()[0]
        out[i] = {"found": True, "status": r["status"], "origin": r["origin"], "session_id": r["session_id"], "audit": r["audit"], "deleted_at": r["deleted_at"],
                  "created": _tm(r["created_at"]), "decided": _tm(r["decided_at"]), "kind": r["kind"] or r["tool"] or "", "channel": r["channel"] or "",
                  "via": VOID.get(r["via"], r["via"] or ""), "turn_id": r["turn_id"], "run_state": r["run_state"], "run_live": bool(r["turn_id"] and r["run_state"] is not None and r["run_ended"] is None),
                  "events": events}
    return {"has_deleted_at": has_deleted, "cards": out}


def op_unhide(c: sqlite3.Connection, ids: list[str]) -> dict:
    """audit 1→0（只动已结束、没删过的）。返回实际改了哪些。"""
    changed = []
    c.execute("BEGIN IMMEDIATE")
    try:
        for i in ids:
            if c.execute("UPDATE approvals SET audit=0 WHERE approval_id=? AND audit=1 AND status!='pending' AND deleted_at IS NULL", (i,)).rowcount:
                changed.append(i)
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    return {"changed": changed}


def op_rehide(c: sqlite3.Connection, ids: list[str]) -> dict:
    """audit 0→1（还没删成功的卡恢复隐藏）；已经 deleted_at 的不碰。"""
    changed = []
    c.execute("BEGIN IMMEDIATE")
    try:
        for i in ids:
            if c.execute("UPDATE approvals SET audit=1 WHERE approval_id=? AND audit=0 AND status!='pending' AND deleted_at IS NULL", (i,)).rowcount:
                changed.append(i)
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    return {"changed": changed}


def op_undelete(c: sqlite3.Connection, ids: list[str], visible: bool = False) -> dict:
    """deleted_at 清掉；audit 回 1（回到临时隐藏）或 0（卡重新出现，visible）。只动 deleted_at 非空且已结束的。"""
    changed = []
    c.execute("BEGIN IMMEDIATE")
    try:
        for i in ids:
            if c.execute("UPDATE approvals SET deleted_at=NULL, audit=? WHERE approval_id=? AND deleted_at IS NOT NULL AND status!='pending'", (0 if visible else 1, i)).rowcount:
                changed.append(i)
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    return {"changed": changed}


def op_manifests(c: sqlite3.Connection, ids: list[str], backup_dir: str = "~/pam-archive") -> dict:  # noqa: ARG001 - c 不用，统一签名
    """被临时隐藏的 id：备份目录里 pam-before-hide-approvals-*.json 清单的并集（按清单时间排序，不读库）。"""
    d = Path(os.path.expanduser(backup_dir))
    out = []
    for f in sorted(d.glob("pam-before-hide-approvals-*.json")):
        try:
            m = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"file": f.name, "backup": m.get("backup"), "ids": [i for i in m.get("ids", []) if isinstance(i, str)], "made_at": m.get("made_at")})
    return {"manifests": out}


OPS = {"inspect": (op_inspect, False), "unhide": (op_unhide, True), "rehide": (op_rehide, True), "undelete": (op_undelete, True), "manifests": (op_manifests, False)}


def run_op(db_path: str, op: str, ids: list[str], **kw) -> dict:
    fn, rw = OPS[op]
    c = connect(db_path, rw) if op != "manifests" else None
    try:
        return fn(c, ids, **kw)
    finally:
        if c:
            c.close()


class LocalDb:
    def __init__(self, path: str):
        self.path = path

    def op(self, op: str, ids: list[str], **kw) -> dict:
        return run_op(self.path, op, ids, **kw)


class SshDb:
    """在 Core 机器上跑同一份脚本（python3 - 读 stdin），只传 op 名和 id，结果是 JSON。"""

    def __init__(self, host: str, remote_db: str):
        self.host, self.remote_db = host, remote_db

    def op(self, op: str, ids: list[str], **kw) -> dict:
        payload = base64.b64encode(json.dumps({"op": op, "ids": ids, "kw": kw, "db": self.remote_db}).encode()).decode()
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", self.host, "python3", "-", "--remote-op", payload],
                           input=Path(__file__).read_text(encoding="utf-8"), capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise SystemExit(f"ssh {self.host} 上执行 {op} 失败（{r.returncode}）：{r.stderr.strip()[-400:]}")
        return json.loads(r.stdout.strip().splitlines()[-1])


# ======================================================================================================
# 计划
# ======================================================================================================
def classify(card: dict) -> tuple[str, str]:
    """→ (动作, 说明)。动作：delete（要删）/ hold（保留）/ done（已删）/ missing。"""
    if not card.get("found"):
        return "missing", "库里没有这张卡"
    if card.get("deleted_at"):
        return "done", "已经删过了（deleted_at 有值）"
    if card["status"] == "pending":
        return "hold", "还在等批准，不删（先批准或拒绝）"
    if card["run_live"]:
        return "hold", f"发起它的手机任务还在跑（{card['run_state']}），不删"
    return "delete", ("已结束；临时隐藏中（audit=1）：先解除隐藏再删" if card["audit"] else "已结束；现在是露出来的（audit=0）：直接删")


def plan(snapshot: dict, ids: list[str], exclude: set[str]) -> list[dict]:
    rows = []
    for i in ids:
        c = snapshot["cards"].get(i, {"found": False})
        action, why = ("hold", "用户点名保留（--exclude）") if i in exclude else classify(c)
        rows.append({"id": i, "action": action, "why": why, "card": c})
    return rows


def describe(row: dict) -> str:
    c = row["card"]
    if not c.get("found"):
        return f"  {row['id']}  —  {row['action']}：{row['why']}"
    kind = "没执行" if c["status"] in UNEXECUTED else "待批" if c["status"] == "pending" else "已批准过"
    return (f"  {row['id']}  {c['status']:<9} {kind}  {c['kind']}/{c['channel'] or '-'}  来源 {c['origin']}  建于 {c['created']} 结束 {c['decided']}"
            f"  原因 {c['via'] or '-'}  audit={c['audit']} events={c['events']}  → {row['action']}：{row['why']}")


# ======================================================================================================
# Core 侧
# ======================================================================================================
def release_running() -> list[str]:
    out = subprocess.run(["pgrep", "-fl", "|".join(RELEASE_PROCS)], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    return [ln for ln in out.splitlines() if ln.strip() and "approvals_hide_to_delete" not in ln and "pgrep" not in ln]


@contextlib.asynccontextmanager
async def core_session(a: argparse.Namespace):
    """连 Core 的 owner 会话；rpc 里有 call(method, params)。"""
    sys.path.insert(0, str(HERE))
    from core_tunnel import core_url  # noqa: PLC0415
    from inject_proactive_card import Rpc, find_token  # noqa: PLC0415

    import aiohttp  # noqa: PLC0415 - core 的 venv 里有

    token, node_id = find_token(a.token_file or (str(DEFAULT_TOKEN) if DEFAULT_TOKEN.exists() else None))
    with core_url(a.core_url or "", ssh="" if a.core_url else a.ssh, port=a.core_port) as base:
        async with aiohttp.ClientSession() as http:
            rpc = Rpc(http, base, token, node_id)
            await rpc.connect()
            yield rpc


async def probe_core(rpc) -> str:
    """approvals.delete 在不在：对一个不存在的 id 调一次，在 → not_found；老 Core → unknown_method（什么都没改）。"""
    try:
        await rpc.call("approvals.delete", {"approval_id": "apr_probe_does_not_exist"})
    except RuntimeError as e:
        msg = str(e)
        if "unknown_method" in msg:
            return "unknown_method：Core 版本太旧"
        if "not_found" in msg:
            return "yes"
        return f"unexpected: {msg}"
    return "unexpected: 探测居然成功了"


# ======================================================================================================
# 流程
# ======================================================================================================
def newest_manifest() -> Path:
    found = sorted(TOKEN_DIR.glob(MANIFEST_GLOB))
    if not found:
        raise SystemExit(f"{TOKEN_DIR} 里没有 {MANIFEST_GLOB}：没有 --apply 过，没东西可撤")
    return found[-1]


def write_manifest(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(path, 0o600)


def target_ids(a: argparse.Namespace, db) -> tuple[list[str], list[dict]]:
    mans = db.op("manifests", [], backup_dir=a.backup_dir)["manifests"]
    if a.ids:
        return list(dict.fromkeys(a.ids)), mans
    ids = list(dict.fromkeys(i for m in mans for i in m["ids"]))
    if not ids:
        raise SystemExit(f"{a.backup_dir} 里没有 pam-before-hide-approvals-*.json 清单；用 --ids 指定")
    return ids, mans


async def do_apply(a, db, rows: list[dict], core_factory, out) -> int:
    todo = [r for r in rows if r["action"] == "delete"]
    manifest = Path(a.manifest).expanduser() if a.manifest else TOKEN_DIR / f"approvals-delete-{time.strftime('%Y%m%d-%H%M%S')}.json"
    record = {"made_at": time.time(), "host": a.ssh if not a.db else "local", "core_url": a.core_url or f"ssh:{a.ssh}:{a.core_port}",
              "before": {r["id"]: {k: r["card"].get(k) for k in ("status", "audit", "deleted_at", "events", "origin", "session_id")} for r in rows if r["card"].get("found")},
              "results": {}}
    async with core_factory(a) as rpc:
        state = await probe_core(rpc)
        if state != "yes":
            out(f"✗ 这台 Core 没有可用的 approvals.delete（{state}）。什么都没改。")
            return 3
        out("Core 探测：approvals.delete 在（对不存在的 id 回 not_found）")
        write_manifest(manifest, record)  # 先落清单（改动前的状态），中途断了也能 --rollback
        for r in todo:
            i = r["id"]
            hidden = bool(r["card"]["audit"])
            try:
                if hidden:
                    db.op("unhide", [i])
                await rpc.call("approvals.delete", {"approval_id": i})
                record["results"][i] = {"result": "deleted", "was_hidden": hidden}
                out(f"  ✓ {i} 已删除{'（先解除了临时隐藏）' if hidden else ''}")
            except Exception as e:  # noqa: BLE001 - 任何失败都要把这张卡恢复成原样再继续
                if hidden:
                    with contextlib.suppress(Exception):
                        db.op("rehide", [i])
                record["results"][i] = {"result": "failed", "error": str(e)[:200], "was_hidden": hidden, "restored_hidden": hidden}
                out(f"  ✗ {i} 删除失败：{e}" + ("（已恢复成临时隐藏）" if hidden else ""))
            write_manifest(manifest, record)
        # 核对：库里 deleted_at 有值、没有补推事件；approvals.list 不再带这些卡
        after = db.op("inspect", [r["id"] for r in todo])["cards"]
        sessions = sorted({r["card"]["session_id"] for r in todo if r["card"].get("session_id")} | {"main"})
        listed = set()
        for s in sessions:
            listed |= {x["approval_id"] for x in (await rpc.call("approvals.list", {"session_id": s}))["approvals"]}
    bad = 0
    for r in todo:
        i, c = r["id"], after.get(r["id"], {})
        ok = record["results"].get(i, {}).get("result") == "deleted" and bool(c.get("deleted_at")) and c.get("events") == 0 and i not in listed
        record["results"].setdefault(i, {})["verified"] = ok
        bad += 0 if ok else 1
        out(f"  核对 {i}：deleted_at={'有' if c.get('deleted_at') else '无'} events={c.get('events')} approvals.list={'仍带它' if i in listed else '没有'} → {'OK' if ok else '不对'}")
    write_manifest(manifest, record)
    kept = [r for r in rows if r["action"] != "delete"]
    out(f"完成：删 {len(todo) - bad}/{len(todo)}；没动 {len(kept)}（{', '.join(r['id'] + ':' + r['action'] for r in kept) or '无'}）。清单：{manifest}")
    out(f"回滚：python3 {sys.argv[0]} --rollback --manifest {manifest} --apply" + ("" if not a.db else f" --db {a.db}"))
    return 0 if bad == 0 else 1


def do_rollback(a, db, out) -> int:
    path = Path(a.manifest).expanduser() if a.manifest else newest_manifest()
    m = json.loads(path.read_text(encoding="utf-8"))
    ids = [i for i, r in m["results"].items() if r.get("result") == "deleted"]
    ids = [i for i in ids if i in a.ids] if a.ids else ids
    back = "audit→0（卡重新出现）" if a.visible else "audit→1（回到临时隐藏）"
    out(f"回滚清单 {path.name}：{len(ids)} 张本次删掉的卡：{', '.join(ids) or '无'}；动作：deleted_at 清掉，{back}")
    if not a.apply:
        out("（只列出；加 --apply 才执行）")
        return 0
    res = db.op("undelete", ids, visible=a.visible)
    out(f"已恢复 {len(res['changed'])} 张。端上已经按 approval.deleted 拿掉的卡，要刷新页面 / 重开聊天才会重新出现（--visible 时）；补推事件不会补回（要的话用 hide_ended_approvals.py --restore 对应的备份清单）。")
    return 0


async def run(a: argparse.Namespace, db=None, core_factory=None, out=print) -> int:
    if (a.ssh and not a.db) or a.core_url:
        if not a.force_during_release and (busy := release_running()):
            out("✗ 本机有发版在跑，不碰线上（--force-during-release 才越过）：\n  " + "\n  ".join(busy))
            return 4
    if db is None:
        db = LocalDb(a.db) if a.db else SshDb(a.ssh, a.remote_db)
    if a.rollback:
        return do_rollback(a, db, out)
    ids, mans = target_ids(a, db)
    out(f"目标 {len(ids)} 张（来自 {len(mans)} 份隐藏清单：{', '.join(m['file'] for m in mans) or '--ids'}）：")
    snap = db.op("inspect", ids)
    if not snap["has_deleted_at"]:
        out("✗ 库里没有 approvals.deleted_at 列：这台 Core 还没升到带 approvals.delete 的版本（0.3.9.80+），先升级。")
        return 3
    exclude = set(a.exclude or [])
    rows = plan(snap, ids, exclude)
    for r in rows:
        out(describe(r))
    n = {k: sum(1 for r in rows if r["action"] == k) for k in ("delete", "hold", "done", "missing")}
    out(f"计划：删 {n['delete']}；保留 {n['hold']}；已删 {n['done']}；不存在 {n['missing']}。")
    if not a.apply:
        out("（dry-run：只读了库，没连 Core、没改任何东西；确认后加 --apply）")
        return 0
    if not n["delete"]:
        out("没有要处理的。")
        return 0
    return await do_apply(a, db, rows, core_factory or core_session, out)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--exclude", nargs="*")
    ap.add_argument("--ssh", default="daheng")
    ap.add_argument("--remote-db", default="~/.pam/pam.db")
    ap.add_argument("--db", help="直接读写本机这份 pam.db（不走 ssh）")
    ap.add_argument("--backup-dir", default="~/pam-archive", help="隐藏清单所在目录（在 Core 机器上）")
    ap.add_argument("--core-url")
    ap.add_argument("--core-port", type=int, default=18810)
    ap.add_argument("--token-file")
    ap.add_argument("--manifest")
    ap.add_argument("--visible", action="store_true", help="--rollback：audit 回 0（卡重新出现），默认回 1（临时隐藏）")
    ap.add_argument("--force-during-release", action="store_true")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="只列出（默认）")
    g.add_argument("--apply", action="store_true", help="真改")
    ap.add_argument("--rollback", action="store_true", help="撤销上一次 --apply（默认只列，加 --apply 才执行）")
    ap.add_argument("--remote-op", help=argparse.SUPPRESS)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    if a.remote_op:  # 经 ssh 在 Core 机器上执行：只做库操作，打印一行 JSON
        req = json.loads(base64.b64decode(a.remote_op))
        print(json.dumps(run_op(req["db"], req["op"], req["ids"], **req.get("kw", {})), ensure_ascii=False))
        return 0
    return asyncio.run(run(a))


if __name__ == "__main__":
    sys.exit(main())
