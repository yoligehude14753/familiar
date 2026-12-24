# 外部 SQLite（Cursor state.vscdb、OpenCode opencode.db、Devin sessions.db）：每家一条只读 SELECT（query）+ 把结果行还原成消息（convert）。
# 本机核：python -m pam.agent_ingest.sqlite_child <kind> <db_path> 在只读子进程里跑（锁、坏库、超大库都不拖住 Core 主进程），
#   stdin 一个 JSON {cursor, limit, skip}，stdout 一个 JSON {cursor, rows:[…], more}（more：这一批取满了，库里还有）。
# Core 不在那台机器上：agents.ingest.plan / push 把同一条 query（SQL + 参数）下发，客户端只读打开、原样执行、把结果行（数组）传回，Core 用 convert 还原。
# 字段在 SQL 里就裁好（json_extract + substr，坏 JSON 的行在子查询里置空），客户端不用懂各家的格式，上传也只带解析要用的字段。
# rows 每行 {sid, cwd?, title?, msg:{role,text,ts,tool?,files?,code?}}，按会话内时间顺序；cursor 只在写入成功后才存。
from __future__ import annotations

import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from typing import Any, Callable

from .parse import LINE_CAP, _blocks, iso, result_msg, tool_msg

CAP = LINE_CAP


def _open(path: str) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
    c.execute("PRAGMA query_only = ON")
    return c


def _json(v: Any) -> Any:
    if not isinstance(v, str):
        return v
    try:
        return json.loads(v)
    except ValueError:
        return v


# ---------- OpenCode：part 按 time_updated 递增；只取 60 秒内没再变的（流式写入中的 part 下一轮再拿） ----------
OPENCODE_SQL = (
    "SELECT p.id, p.session_id, p.time_updated, json_extract(p.d, '$.type'), substr(json_extract(p.d, '$.text'), 1, ?), "
    "json_extract(p.d, '$.synthetic'), json_extract(p.d, '$.tool'), substr(json_extract(p.d, '$.state.input'), 1, ?), "
    "substr(json_extract(p.d, '$.state.output'), 1, ?), json_extract(p.d, '$.files'), json_extract(m.d, '$.role'), s.directory, s.title, "
    "p.message_id, json_extract(m.d, '$.tokens'), json_extract(m.d, '$.time.created'), "
    "json_extract(m.d, '$.model.modelID'), json_extract(m.d, '$.modelID'), "
    "CASE WHEN json_type(m.d, '$.model') = 'text' THEN json_extract(m.d, '$.model') END "
    "FROM (SELECT id, session_id, message_id, time_updated, CASE WHEN json_valid(data) THEN data END AS d FROM part "
    "      WHERE time_updated < ? AND (time_updated > ? OR (time_updated = ? AND id > ?))) p "
    "JOIN (SELECT id, CASE WHEN json_valid(data) THEN data END AS d FROM message) m ON m.id = p.message_id "
    "JOIN session s ON s.id = p.session_id WHERE s.parent_id IS NULL{extra} ORDER BY p.time_updated, p.id LIMIT ?")


def _extra(column: str, sids: list[str] | tuple[str, ...]) -> tuple[str, list]:
    """把「只看这些会话」下推成 SQL 条件（首拍限量的唯一实现）：**没给 sids 就是空串 + 空参数**，
    拼出来的 SQL 与不传时逐字节相同（远端客户端拿到的 query 形状不变）。"""
    if not sids:
        return "", []
    return f" AND {column} IN ({','.join('?' * len(sids))})", list(sids)


def opencode_query(cur: dict, limit: int, sids: list[str] | tuple[str, ...] = ()) -> tuple[str, list]:
    t0, last_id = int(cur.get("t") or 0), str(cur.get("id") or "")
    settled = int(time.time() * 1000) - 60_000
    extra, args = _extra("p.session_id", sids)
    return OPENCODE_SQL.format(extra=extra), [CAP, CAP, CAP, settled, t0, t0, last_id, *args, limit]


def opencode_convert(got: list, cur: dict, limit: int, skip: set[str]) -> tuple[dict, list[dict], bool]:
    rows = []
    seen_usage: set[str] = set()
    for values in got:
        if len(values) == 13:
            values = (*values, None, None, None, None, None, None)
        (pid, sid, tu, kind, text, synthetic, tool, tin, tout, files, role, cwd, ttl,
         mid, tokens_raw, msg_time, model_nested, model_id, model_flat) = values
        cur = {"t": tu, "id": pid}
        ts = float(tu or 0) / 1000
        msgs: list[dict] = []
        if kind == "text" and role in ("user", "assistant") and not synthetic:
            msgs = _blocks(role, text or "", ts)
        elif kind == "tool":
            msgs = [tool_msg(tool or "", _json(tin), ts)]
            if r := result_msg(tout, ts):
                msgs.append(r)
        elif kind == "patch" and (fl := _json(files)) and isinstance(fl, list):
            msgs = [{"role": "tool", "tool": "patch", "text": "\n".join(map(str, fl)), "files": [str(f) for f in fl][:20], "ts": ts}]
        rows += [{"sid": sid, "cwd": cwd, "title": ttl, "msg": x} for x in msgs]
        if role == "assistant" and tokens_raw is not None:
            tokens = _json(tokens_raw)
            usage_key = str(mid or f"a:{msg_time or tu or 0}")
            if isinstance(tokens, dict) and usage_key not in seen_usage:
                seen_usage.add(usage_key)
                rows.append({"sid": sid, "cwd": cwd, "title": ttl, "msg": {
                    "role": "__usage__", "ts": msg_time if msg_time else tu, "key": f"oc:{usage_key}",
                    "models": [model_nested, model_id, model_flat], "tokens": tokens}})
    return cur, rows, len(got) >= limit


# ---------- Devin：message_nodes 按 row_id 递增 ----------
DEVIN_SQL = (
    "SELECT n.row_id, n.session_id, json_extract(n.d, '$.role'), json_type(n.d, '$.content'), substr(json_extract(n.d, '$.content'), 1, ?), "
    "substr(json_extract(n.d, '$.tool_calls'), 1, ?), n.created_at, s.working_directory, s.title "
    "FROM (SELECT row_id, session_id, created_at, CASE WHEN json_valid(chat_message) THEN chat_message END AS d FROM message_nodes "
    "      WHERE row_id > ? ORDER BY row_id LIMIT ?) n JOIN sessions s ON s.id = n.session_id{extra} ORDER BY n.row_id")


def devin_query(cur: dict, limit: int, sids: list[str] | tuple[str, ...] = ()) -> tuple[str, list]:
    extra, args = _extra("n.session_id", sids)
    return DEVIN_SQL.format(extra=extra), [CAP, CAP * 4, int(cur.get("row") or 0), limit, *args]


def devin_convert(got: list, cur: dict, limit: int, skip: set[str]) -> tuple[dict, list[dict], bool]:
    rows = []
    for rid, sid, role, ctype, content, calls, created, cwd, ttl in got:
        cur = {"row": rid}
        ts = iso(created)
        content = _json(content) if ctype in ("array", "object") else content
        msgs: list[dict] = []
        if role in ("user", "assistant"):
            msgs = _blocks(role, content or "", ts)
            for tc in _json(calls) if isinstance(_json(calls), list) else []:
                if isinstance(tc, dict):
                    f = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                    msgs.append(tool_msg(f.get("name") or "", f.get("arguments") or f.get("input"), ts))
        elif role == "tool":
            if r := result_msg(content, ts):
                msgs = [r]
        rows += [{"sid": sid, "cwd": cwd, "title": ttl, "msg": x} for x in msgs]
    return cur, rows, len(got) >= limit


# ---------- Cursor IDE 聊天：cursorDiskKV 的 bubbleId:<composerId>:<bubbleId>（type 1 = 用户、2 = 助手）；已有 agent-transcripts 的会话跳过 ----------
CURSOR_SQL = (
    "SELECT rowid, key, json_extract(v, '$.type'), substr(json_extract(v, '$.text'), 1, ?), json_extract(v, '$.createdAt'), "
    "json_extract(v, '$.timingInfo.clientStartTime'), json_extract(v, '$.toolFormerData.name'), "
    "substr(coalesce(json_extract(v, '$.toolFormerData.rawArgs'), json_extract(v, '$.toolFormerData.params')), 1, ?) "
    "FROM (SELECT rowid, key, CASE WHEN json_valid(value) THEN value END AS v FROM cursorDiskKV "
    "      WHERE rowid > ? AND key LIKE 'bubbleId:%'{extra} ORDER BY rowid LIMIT ?)")


CURSOR_SID = "substr(key, 10, instr(substr(key, 10), ':') - 1)"  # bubbleId:<composerId>:<bubbleId> → composerId


def cursor_query(cur: dict, limit: int, sids: list[str] | tuple[str, ...] = ()) -> tuple[str, list]:
    extra, args = _extra(CURSOR_SID, sids)
    return CURSOR_SQL.format(extra=extra), [CAP, CAP, int(cur.get("row") or 0), *args, limit]


def cursor_convert(got: list, cur: dict, limit: int, skip: set[str]) -> tuple[dict, list[dict], bool]:
    rows = []
    for rid, key, btype, text, created, started, tname, targs in got:
        cur = {"row": rid}
        parts = str(key).split(":")
        if len(parts) < 3 or parts[1] in skip:
            continue
        ts = iso(created or started or 0)
        role = {1: "user", 2: "assistant"}.get(btype)
        msgs: list[dict] = []
        if role and isinstance(text, str) and text.strip():
            msgs = _blocks(role, text, ts, raw_user=True)
        if tname:
            msgs.append(tool_msg(tname, _json(targs), ts))
        rows += [{"sid": parts[1], "msg": x} for x in msgs]
    return cur, rows, len(got) >= limit


Query = Callable[[dict, int], tuple[str, list]]
Convert = Callable[[list, dict, int, set[str]], tuple[dict, list[dict], bool]]
KINDS: dict[str, tuple[Query, Convert]] = {"opencode": (opencode_query, opencode_convert), "devin": (devin_query, devin_convert),
                                           "cursor_db": (cursor_query, cursor_convert)}


def query(kind: str, cur: dict | None, limit: int, sids: list[str] | tuple[str, ...] = ()) -> dict:
    """下发给客户端的一批：{sql, params, cursor}（cursor 原样带回 push，Core 据此认出是不是按最新游标查的）。
    sids 只有本机首拍（极速首扫）用：给了就只看这几个会话；不给 = SQL 与以前逐字节相同。"""
    sql, params = KINDS[kind][0](dict(cur or {}), limit, sids)
    return {"sql": sql, "params": params, "cursor": dict(cur or {})}


# ---------- 首拍窗口：最近 N 天 + 最多 K 个会话，全部在 SQL 侧算 ----------
# 每条一个「最近写过的会话 id」查询：先问 SQL 拿最多 K 个会话，再让主查询只看它们（IN 条件由 _extra 拼）。
# 为什么要这样：Cursor / OpenCode 的库动辄几千个会话、多年历史，一个今天更新过的大库一次就能读上几分钟；
# 首拍要的是「这台机器现在在读什么」，2 秒内给个真实计数就够，整库留给 START_DELAY_S 之后的常规回填。
def _recent_opencode(c, since: float, limit: int) -> list[str]:
    settled = int(time.time() * 1000) - 60_000
    rows = c.execute("SELECT session_id FROM part WHERE time_updated < ? AND time_updated >= ? GROUP BY session_id "
                     "ORDER BY MAX(time_updated) DESC LIMIT ?", (settled, int(since * 1000), limit)).fetchall()
    return [str(r[0]) for r in rows]


def _recent_devin(c, since: float, limit: int) -> list[str]:
    stamp = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    rows = c.execute("SELECT session_id FROM message_nodes WHERE created_at >= ? GROUP BY session_id "
                     "ORDER BY MAX(row_id) DESC LIMIT ?", (stamp, limit)).fetchall()
    return [str(r[0]) for r in rows]


def _recent_cursor(c, since: float, limit: int) -> list[str]:
    """Cursor 的气泡没有可靠的写入时间（createdAt 常为空），所以这里只按「最后写过的」截前 K 个会话：
    限量本身就够（IN 里最多 K 个 id），不拿一个可能为 NULL 的时间列去做窗口过滤，免得把真在用的会话全筛掉。"""
    rows = c.execute(f"SELECT {CURSOR_SID} AS sid, MAX(rowid) AS last FROM cursorDiskKV WHERE key LIKE 'bubbleId:%' "
                     "GROUP BY sid ORDER BY last DESC LIMIT ?", (limit,)).fetchall()
    return [str(r[0]) for r in rows if r[0]]


RECENT: dict[str, Callable[..., list[str]]] = {"opencode": _recent_opencode, "devin": _recent_devin, "cursor_db": _recent_cursor}


def convert(kind: str, got: list, cur: dict | None, limit: int, skip: set[str] | None = None) -> dict:
    c, rows, more = KINDS[kind][1]([tuple(r) for r in got], dict(cur or {}), limit, skip or set())
    return {"cursor": c, "rows": rows, "more": more}


def run(kind: str, path: str, req: dict) -> dict:
    """req：{cursor, limit, skip, window?}。window（只有首拍会给）= {since: unix 秒, sessions: 会话上限}：
    先在 SQL 里挑出「最近写过的最多 sessions 个会话」，主查询只读它们 —— 窗口与上限都在库那边生效，
    不是把整库读上来再过滤。不给 window 就是今天的整轮行为（回填 / 远端推上来的路都不变）。"""
    limit, cur = int(req.get("limit") or 2000), dict(req.get("cursor") or {})
    window = req.get("window") if isinstance(req.get("window"), dict) else None
    c = _open(path)
    try:
        sids: list[str] = []
        if window is not None:
            picker = RECENT.get(kind)
            if picker is not None:
                sids = picker(c, float(window.get("since") or 0), int(window.get("sessions") or 0) or 15)
                if not sids:  # 窗口里一个会话都没有：这一轮什么都不用读（也不动游标）
                    return {"cursor": cur, "rows": [], "more": False, "sessions": 0}
        q = query(kind, cur, limit, sids)
        got = c.execute(q["sql"], q["params"]).fetchall()
    finally:
        c.close()
    out = convert(kind, got, cur, limit, set(req.get("skip") or []))
    if window is not None:
        out["sessions"] = len(sids)  # 首拍读到的会话数（测试与日志用）
    return out


def main(argv: list[str]) -> int:
    kind, path = argv[0], argv[1]
    req: dict[str, Any] = json.loads(sys.stdin.read() or "{}")
    try:
        out = run(kind, path, req)
    except (sqlite3.Error, KeyError, OSError) as e:
        out = {"error": f"{type(e).__name__}: {e}"}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
