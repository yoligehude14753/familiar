# 他在各台设备上用的其他 AI 工具最近在做什么（context.agent_sessions 的 handler，docs/design/presence.md「先看记录」）。
# 只读 agent_ingest 已经采集进库的会话记录（agent_ingest_files：每个会话一行，state.pending 是还没结束的那个回合；
# 已结束的回合在 observations 的 agent.transcript 里），不向任何设备发命令：设备没响应、不在线时照样能答，答的是「记录新到几点」时的样子。
# 对所有已接入的工具一视同仁：工具名只来自 agent_ingest.sources.NAMES，这里不认任何一家。
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design
from ..base.clock import window_now
from ..jobs import bg as jobs_bg
from ..mem import privacy_scope

if TYPE_CHECKING:
    from ..app import App

DEFAULTS = {"since_hours": 24.0, "limit": 6, "max_limit": 12, "total_chars": 8000, "session_chars": 1500, "ask_chars": 300, "step_chars": 120,
            "scan": 300, "files": 5, "budget_s": 6.0, "chunk": 16}
_CHUNK = re.compile(r"\n\n(?=\[(?:user\]|assistant\]|tool [^\n\]]*\]))")  # 会话原文一条消息一块：[user] … / [assistant] … / [tool 名] 文件


def pol(key: str) -> Any:
    return design.policy("tools").get(f"agent_sessions.{key}", DEFAULTS[key])


def _at(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="minutes")


def _clip(text: str, n: int) -> str:
    text = text.strip()
    return text if len(text) <= n else text[: max(0, n - 1)].rstrip() + "…"


def _readable(app: "App", agent: str, device: str) -> bool:
    """这个工具在这台设备上的记录让不让读：数据接入总开关、唯一逻辑 Agent 策略、那台设备单独的开关。"""
    from ..agent_ingest import source_id

    ing, src = app.ingest, source_id(f"agent:{agent}")
    if not ing.on():
        return False
    ai = getattr(app, "agent_ingest", None)
    if ai is not None and hasattr(ai, "agent_on"):
        if not ai.agent_on(agent):
            return False
    else:
        from ..agent_ingest import policy

        adb = getattr(app, "agent_db", None) or app.db
        if not policy.effective_read(app.db, agent, sources_db=adb):
            return False
    if not hasattr(ing, "device_on"):
        return True
    return all(ing.device_on(sid, device or None) for sid in {src, f"agent.{agent}"})


def _path_list(raw: Any) -> list[str]:
    try:
        vals = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [f for f in vals if isinstance(f, str) and f] if isinstance(vals, list) else []


def _pending_files(raw: Any) -> list[str]:
    try:
        msgs = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(msgs, list):
        return []
    out: list[str] = []
    for m in msgs:
        if not isinstance(m, dict):
            continue
        for key in ("files", "privacy_files"):
            vals = m.get(key)
            if isinstance(vals, list):
                out.extend(f for f in vals if isinstance(f, str) and f)
    return out


def _turn(body: str, budget: int, ask_n: int) -> tuple[str, str]:
    """一个回合的原文 → (他最近提的要求, 最新几步)。工具输出只留头一行（哪个工具、动了哪些文件），回复留开头；从结尾往前装满 budget。"""
    step_n = int(pol("step_chars"))
    chunks = [c.strip() for c in _CHUNK.split(body) if c.strip()]
    last = max((i for i, c in enumerate(chunks) if c.startswith("[user]")), default=-1)
    ask = _clip(chunks[last][len("[user]"):], ask_n) if last >= 0 else ""
    steps = [c for c in chunks[last + 1:] if c.startswith(("[assistant]", "[tool "))]
    out: list[str] = []
    left, said = budget, False
    for c in reversed(steps):
        if c.startswith("[tool "):
            line = _clip(c.split("\n", 1)[0], step_n)
        else:  # 最新一段回复给足篇幅（进展和结论多半在这），更早的只留开头
            line = _clip(c, step_n * 2 if said else max(step_n * 2, left // 2))
            said = True
        if len(line) > left:
            if out:
                break
            line = _clip(line, left)
        out.append(line)
        left -= len(line) + 1
        if left <= 0:
            break
    return ask, "\n".join(reversed(out))


def _body(app: "App", s: dict, st: dict, *, scope: privacy_scope.PrivacyScope | None = None) -> str:  # default-ok: 缺省按当前 app 策略读取，不跳过过滤
    """最近一个回合的原文：还没结束的在 state.pending（未脱敏，这里过一遍），已结束的取最后几片 agent.transcript（入库时已脱敏）。"""
    from ..agent_ingest.obs import _line, redact
    from ..mem.history_loop import session_text

    scope = scope or privacy_scope.load(app)
    pending = [m for m in st.get("pending") or [] if isinstance(m, dict) and m.get("role")]
    done = session_text(app, s, int(pol("session_chars")) * 8, scope=scope)
    if not pending:
        return done
    live_parts = []
    for m in pending:
        clean = scope.scrub(redact(_line(m)), at=m.get("ts") or s.get("ts")).strip()
        if clean:
            live_parts.append(clean)
    live = "\n\n".join(live_parts)
    if not live:
        return done
    # 回合中途被闲置收过一次尾：他那句要求在已入库的前半段里，接上才看得到
    return live if any(m["role"] == "user" for m in pending) else f"{done}\n\n{live}"


async def agent_sessions(app: "App", ctx, a) -> dict:
    """整段在登记线程里跑：候选最多 scan（300）个，每个读整行 state + 原文区间 + 脱敏，同步串着做曾经一次占住事件循环 12–18 s（11-20 线上）。
    线程里照样有时间预算（budget_s）：超了就用已经挑到的会话答，note 里说明。"""
    return await jobs_bg.current().thread(_collect, app, a, kind="agent_sessions", name="context.agent_sessions")


def _collect(app: "App", a) -> dict:
    """他用的其他 AI 工具最近的会话：每段给工具、项目、设备、最近的要求、最新几步与回复、最后活动时间；tools 是每个工具的记录新到几点。
    tool / project 按名字、目录包含过滤；queries 里一个 query 的词都出现才算命中，几个 query 命中任一个即可；since_hours 时间窗。"""
    from ..agent_ingest.sources import NAMES
    from ..mem.history_loop import _TOP, SESSION_TS, _device_name, _device_of, _session

    scope = privacy_scope.load(app)
    hours = float(a.get("since_hours") or pol("since_hours"))
    wn = window_now()  # since_hours 窗口与「几分钟前」的基准：冻结时钟下跟冻结时间走（行的 ts 仍是真实入库时间）
    out: dict[str, Any] = {"category": "agent_sessions", "since_hours": hours, "now": _at(wn), "sessions": [], "tools": []}
    if not app.agent_ingest.on() or not app.ingest.on():
        return {**out, "read_off": True, "note": "用户没有开启其他 AI 工具会话记录的采集，读不到；要用得请用户自己在 设置 › 数据源 打开"}
    limit = max(1, min(int(a.get("limit") or pol("limit")), int(pol("max_limit"))))
    tool_q, proj_q = str(a.get("tool") or "").strip().lower(), str(a.get("project") or "").strip().lower()
    from ..base.tool_api import as_list

    qs = [q.lower().split() for q in as_list(a.get("queries")) if isinstance(q, str) and q.strip()]
    since = wn - hours * 3600

    def wanted(agent: str) -> bool:
        return not tool_q or tool_q in agent.lower() or tool_q in NAMES.get(agent, agent).lower()

    # 每个工具的记录新到几点（含子会话；不受时间窗限制：窗口里没有时也能说「最近一次是什么时候」）。按设备分开取，关掉读取的那台不算
    hidden: set[str] = set()
    fresh: dict[str, float] = {}
    dev = "CASE WHEN path LIKE 'node:%' THEN substr(path, 6, instr(substr(path, 6), ':') - 1) ELSE '' END"
    adb = getattr(app, "agent_db", None) or app.db
    for r in adb.all(f"SELECT agent, path, json_extract(state,'$.cwd') AS cwd, json_extract(state,'$.files') AS files, "
                        f"json_extract(state,'$.privacy_files') AS privacy_files, json_extract(state,'$.pending') AS pending, "
                        f"{dev} AS device, {SESSION_TS} AS ts FROM agent_ingest_files"):
        if not wanted(r["agent"]) or not r["ts"]:
            continue
        if scope.path_blocked(r["path"]) or scope.path_blocked(r["cwd"]):
            continue
        state_files = [*_path_list(r.get("files")), *_path_list(r.get("privacy_files")), *_pending_files(r.get("pending"))]
        if scope.paths_blocked(state_files, cwd=r["cwd"]):
            continue
        name = NAMES.get(r["agent"], r["agent"])
        if not _readable(app, r["agent"], r["device"]):
            hidden.add(name)
            continue
        fresh[name] = max(fresh.get(name, 0.0), float(r["ts"]))
    out["tools"] = [{"tool": k, "records_until": _at(v), "minutes_ago": max(0, int((wn - v) / 60))} for k, v in sorted(fresh.items(), key=lambda kv: -kv[1])]

    # 候选只取小字段（state 里的 pending 可能很大），挑中的才读整行
    rows = adb.all(
        f"SELECT path, agent, {SESSION_TS} AS ts, json_extract(state,'$.sid') AS sid, json_extract(state,'$.cwd') AS cwd"
        f" FROM agent_ingest_files WHERE {_TOP} AND json_extract(state,'$.turns')>0 AND {SESSION_TS}>=? ORDER BY ts DESC LIMIT ?", (since, int(pol("scan"))))
    kids: dict[tuple[str, str, str], tuple[float, int]] = {}  # 派出去的子会话算在父会话头上：按设备 + 来源 + 父会话号精确归并
    for r in adb.all(f"SELECT json_extract(state,'$.parent') AS p, path, agent, json_extract(state,'$.cwd') AS cwd,"
                        f"json_extract(state,'$.files') AS files, json_extract(state,'$.privacy_files') AS privacy_files,"
                        f"json_extract(state,'$.pending') AS pending, {SESSION_TS} AS ts FROM agent_ingest_files"
                        f" WHERE json_extract(state,'$.parent') IS NOT NULL AND {SESSION_TS}>=?", (since,)):
        if not r["p"] or scope.path_blocked(r["path"]) or scope.path_blocked(r["cwd"]):
            continue
        device = _device_of(r["path"])
        state_files = [*_path_list(r.get("files")), *_path_list(r.get("privacy_files")), *_pending_files(r.get("pending"))]
        if scope.paths_blocked(state_files, cwd=r["cwd"]) or not _readable(app, r["agent"], device):
            continue
        p = str(r["p"])
        key = (device, str(r["agent"]), p)
        prev_ts, prev_n = kids.get(key, (0.0, 0))
        kids[key] = (max(prev_ts, float(r["ts"] or 0)), prev_n + 1)
    cands = [(max(float(r["ts"] or 0), kids.get((_device_of(r["path"]), str(r["agent"]), str(r["sid"] or "")), (0.0, 0))[0]), r["path"]) for r in rows
             if wanted(r["agent"]) and (not proj_q or proj_q in str(r["cwd"] or "").lower())
             and not scope.path_blocked(r["path"]) and not scope.path_blocked(r["cwd"])]
    picked: list[tuple[float, dict, dict, str]] = []
    ordered = sorted(cands, key=lambda x: -x[0])
    chunk, t0, cut = max(1, int(pol("chunk"))), time.monotonic(), False
    for i in range(0, len(ordered), chunk):
        if picked and len(picked) >= limit:
            break
        if time.monotonic() - t0 > float(pol("budget_s")):
            cut = True
            break
        part = ordered[i:i + chunk]
        fulls = {r["path"]: r for r in adb.all(  # 一批读整行，不再一个 path 一次往返
            f"SELECT path, source_id, agent, state, {SESSION_TS} AS ts FROM agent_ingest_files WHERE path IN ({','.join('?' * len(part))})", tuple(p for _, p in part))}
        for ts, path in part:
            full = fulls.get(path)
            if not full:
                continue
            s, st = _session(full), json.loads(full["state"] or "{}")
            if not _readable(app, s["agent"], s["device"]):
                hidden.add(s["tool"])
                continue
            if scope.session_blocked(s) or scope.path_blocked(path):
                continue
            body = _body(app, s, st, scope=scope)
            title_text = scope.scrub(str(s["title"] or ""), at=s.get("title_ts") or ts).strip()
            project_text = scope.scrub(str(s["project"] or ""), at=ts).strip()
            if qs and not any(all(w in f"{title_text}\n{project_text}\n{body}".lower() for w in q) for q in qs):
                continue
            picked.append((ts, s, st, body))
            if len(picked) >= limit:
                break

    per = int(pol("total_chars")) // max(1, len(picked))  # 每段会话的篇幅：总量均分，先放固定的几项，剩下的给要求和最新几步
    for ts, s, st, body in picked:
        name = scope.scrub(str(_device_name(app, s["device"]) or s["device"]), at=ts).strip()
        n_kids = kids.get((s["device"], str(s["agent"]), s["sid"]), (0.0, 0))[1] if s["sid"] else 0
        project_text = scope.scrub(str(s["project"] or ""), at=ts).strip()
        title_text = scope.scrub(str(s["title"] or ""), at=s.get("title_ts") or ts).strip()
        root = str(s["project"] or "").rstrip("/") + "/"
        files = []
        all_files = s.get("privacy_files") or (st.get("files") or [])
        for f in all_files[-int(pol("files")):]:
            if scope.path_blocked(f):
                continue
            rel = f[len(root):] if s["project"] and str(f).startswith(root) else str(f)
            rel = scope.scrub(rel, at=ts).strip()
            if rel:
                files.append(rel)
        row = {"tool": s["tool"], "project": project_text, **({"device": name} if name else {}),
               "started_with": _clip(title_text, int(pol("step_chars"))), "turns": int(st.get("turns") or 0),
               "last_active": _at(ts), "minutes_ago": max(0, int((wn - ts) / 60)),
               **({"subsessions": n_kids} if n_kids else {}), **({"files": files} if files else {})}
        room = min(int(pol("session_chars")), per - len(json.dumps(row, ensure_ascii=False)))
        ask, recent = _turn(body, max(int(pol("step_chars")), room * 2 // 3), min(int(pol("ask_chars")), max(40, room // 3)))
        out["sessions"].append({**row, **({"asked": ask} if ask else {}), "recent": recent})
    notes = []
    if not out["sessions"]:
        notes.append("这段时间的记录里没有符合条件的会话" + ("；tools 里是各工具最近一次有记录的时间" if out["tools"] else ""))
    else:
        notes.append("recent 是每段会话最近一个回合的最新几步（工具调用只留名字和文件）和回复；这是记录到 last_active 为止的样子，不是此刻的屏幕")
    if cut:
        notes.append(f"候选太多、没扫完（只看了最近的 {min(len(ordered), i)} 个）：想找更早的会话请把时间窗、工具或项目缩小")
    if hidden:
        out["read_off"] = sorted(hidden)
        notes.append("用户在 设置 › 数据源 关掉了这些工具（或其中某台设备）的读取，没有返回：" + "、".join(sorted(hidden)))
    out["note"] = "；".join(notes)
    return out
