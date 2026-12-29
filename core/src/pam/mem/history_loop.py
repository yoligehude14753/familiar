# 系统预设目标「跟上你在做的事」（loops.PRESETS["projects"]，docs/design/loop.md「系统预设目标」）的工作段：从用户的历史内容里持续理出他在做的事。
# 这一版只接一种来源：agent_ingest 入库的其他 AI 工具会话（段名 agent_sessions）。以后接别的历史来源，照 SOURCES 加一项（取会话、取正文两个函数）再登记一段。
# 一圈：真停下的会话（最后活动超过 [history] idle_hours，子会话 / 程序派出去的不单独看）由近到远取一小批（游标 new_at / old_at），
#   按「设备 + 项目」分组，每组一次模型调用（后台档）理出项目现状（记进 history_projects）和没做完、还能接着做的事；核对同一项目更晚的会话、Familiar 的记忆和目标。
#   采集时已经停够 idle_hours 或没有消息时间的会话只记现状。其余经模型判断还在乎、没在别处做完的 → 进后台候选（history_candidates，同一项目合成一个候选），不建目标；
#   同时在做的接过来的目标不到 loop.handoff_running_max 个时（refill，每拍一次），按「项目最近有动静的在前」从候选里取一个、项目已停够 idle_hours 的，
#   这时才建成目标并开 loop：只在闲时推进，做到只差最后一步就 loop_finish 交给用户；做完、交出、停下就让出名额，再取下一个。
#   同一件事并到已有目标上；其余只记进项目现状。前台让路、并发、算力闸、重启恢复、运行记录都由 loop 管。
# 设备：会话、项目、候选、目标（loop_cfg.device）都记来自哪台设备（node_id，Core 本机为空）；移除设备时 drop_device 收起它拉来的候选和目标。
# 升级迁移 recall：已有的接过来的目标里没真正开工的、和超出名额的在做的，收回候选（目标标 retired、loop_reason=recalled，数据不删，轮到时原样重开）。
# 用法：install(app)（App 装配时，在 agent_ingest 之后）；auth.remove_device 发 device.removed 事件，install 里的观察者调 drop_device。
from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any

from ..base import oscompat
from ..base import design, jsonx, locale as i18n
from ..jobs import bg as jobs_bg
from ..store import events
from .. import prompts
from ..conf import switches
from ..model import context_budget, llm_json, model_gate
from ..model.segments import run_segments, split_by_budget
from ..model.tokens import estimate_text_budget
from . import privacy_scope, work_graph
from .memory import display_brand
from ..base.shown_path import project_label
from ..store.db import dumps, missing_table, new_id, now

if TYPE_CHECKING:
    from ..app import App
    from ..tasking.loops import Round

log = logging.getLogger("pam.history_loop")

def _agent_db(app: "App"):
    return getattr(app, "agent_db", None) or app.db
PRESET = "projects"
DEAD_LOOPS = ("stalled", "failing", "finished")  # loop 已停下、不会再自己推进
ORIGIN = "agent_history"  # 建成的目标：loop_cfg.origin（不占用户 loop 的个数上限，一圈按后台档排队）
RECALL_KV = "history_loop.recall_v1"  # 升级迁移做过了
SCHEMA = [
    """CREATE TABLE IF NOT EXISTS history_projects (
  project TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', goal TEXT NOT NULL DEFAULT '', progress TEXT NOT NULL DEFAULT '',
  blocker TEXT NOT NULL DEFAULT '', next TEXT NOT NULL DEFAULT '', open TEXT NOT NULL DEFAULT '[]', tools TEXT NOT NULL DEFAULT '[]',
  last_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL, device TEXT NOT NULL DEFAULT '')""",
    # 后台候选：理出来、还没开工的事，一个项目（设备 + 路径）一行，items 是这个项目里的几件事；status queued / started / dropped / removed / stale（来源复核未通过）。
    # goal_id：开工后建成的目标，或迁移时收回来的那个目标（轮到时重开它）；progress：收回时已做到哪
    """CREATE TABLE IF NOT EXISTS history_candidates (
  cand_id TEXT PRIMARY KEY, project TEXT NOT NULL, path TEXT NOT NULL DEFAULT '', device TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
  items TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'queued', goal_id TEXT, progress TEXT NOT NULL DEFAULT '',
  last_at REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ix_history_candidates ON history_candidates(status, last_at)",
]
_NODE = re.compile(r"^node:([^:]+):")


def hpol(key: str, default: Any) -> Any:
    return design.policy("goals").get(f"history.{key}", default)


def _norm(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(s or "")).lower()


_PATH_TOKEN = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|(?<![\w.])[\\/](?=[^\s\\/：:，,;；「」（）()]+[\\/]))[^\s：，,;；「」（）()\"'`]*")
_MEANINGLESS = re.compile(r"^(?:[0-9a-f]{6,}|\d{4}[-_.]?\d{2}[-_.]?\d{2}|\d+|tmp|temp|workspace|project|untitled|new)$", re.I)


_ACTIONS = {
    "context.agent_sessions": ("查询历史对话", "Search past chats"),
    "memory.search": ("搜索记忆", "Search memories"),
    "exec.run": ("执行命令", "Run command"), "system.run": ("执行命令", "Run command"),
    "fs.read": ("读取文件", "Read file"), "fs.write": ("写入文件", "Write file"),
    "device.invoke": ("操作设备", "Use device"),
    "goal.history": ("目标历史", "Goal history"), "chat.history": ("聊天记录", "Chat history"),
    "chat.stream": ("消息实时传输", "Message streaming"), "chat.vet": ("消息审核", "Message review"),
    "browser.browse": ("浏览网页", "Browse web pages"), "browser.submit": ("提交网页表单", "Submit web form"),
    "phone.task.tap": ("点击手机屏幕", "Tap phone screen"),
}
_ACTION = re.compile(r"(?<![\w.])\x60?(?:device\|\|)?(" + "|".join(map(re.escape, _ACTIONS)) + r")\x60?(?!\w)", re.ASCII)
_SESSION = re.compile(r"(?<!\w)(?:会话\s*|对话\s*|session\s+)?\x60?session-[0-9a-f]+(?:-[0-9a-f]+)*\x60?(?!\w)(?: +(?=[\u4e00-\u9fff]))?", re.I | re.ASCII)


def goal_text(text: str, lang: str = "zh") -> str:
    """只整理面向用户的记录。候选的 source、任务游标和执行参数仍用原值。"""
    if not text:
        return text
    if "session-" in text.lower():
        text = _SESSION.sub("chat" if lang == "en" else "对话", text)
    text = display_brand(text)
    if "device_id=" in text or "device.invoke" in text:
        text = re.sub(r"device\.invoke describe\([^)]+\)", "查看设备信息" if lang != "en" else "View device information", text)
        text = re.sub(r"[（(]device_id=[\w.-]+[）)]", "", text)
    if "." in text and any(prefix in text for prefix in ("context.", "memory.", "exec.", "system.", "fs.", "device.", "goal.", "chat.", "browser.", "phone.")):
        text = _ACTION.sub(lambda m: _ACTIONS[m[1]][lang == "en"], text)
    text = text.replace("往工作区外 exec", "在工作区外执行命令")
    return re.sub(r"被守卫拦下?(?:，没执行)?", "因权限限制未执行", text)


def _clip(text: str, limit: int) -> str:
    """留出省略号的位置，不拆开括号或结尾的英文单词。"""
    if len(text) <= limit:
        return text
    head = text[:limit - 1]
    opened = []
    for i, ch in enumerate(head):
        if ch in "（(":
            opened.append(i)
        elif ch in "）)" and opened:
            opened.pop()
    if opened and opened[0]:
        head = head[:opened[0]]
    elif re.match(r"[A-Za-z0-9_./-]", text[len(head)]):
        head = re.sub(r"[A-Za-z0-9_./-]+$", "", head) or head
    if opened and not opened[0]:
        head = head.lstrip("（( ")
    return head.rstrip(" \n\t；。.…") + "…"


def _join_parts(parts: Iterable[str]) -> str:
    return "；".join(s for part in parts if (s := part.strip().rstrip("。；. \n\t\r")))


def _tail(path: str) -> str:
    """路径里最后一段有意义的目录名（哈希、日期、纯数字这类机器起的名字不算）；没有返回空。"""
    path = str(path or "").strip()
    if not re.search(r"[\\/]", path):  # Cursor 把路径压成 Users-用户-Documents-项目 这样的一段：去掉外层再当名字
        return project_label(path)
    # 目录名里的「（Mac/Linux）」是一个整体，只有括号外的斜杠才分隔目录。
    parts = []
    start = depth = 0
    for i, ch in enumerate(path + "/"):
        if ch in "（(":
            depth += 1
        elif ch in "）)" and depth:
            depth -= 1
        elif ch in "/\\" and not depth:
            part = path[start:i].strip()
            if part and not re.fullmatch(r"[A-Za-z]:", part):
                parts.append(part)
            start = i + 1
    for p in reversed(parts[-2:]):
        if not _MEANINGLESS.match(p):
            return _clip(p, 60)
    return ""


def project_name(raw: str, path: str, tool: str, lang: str = "zh") -> str:
    """接过来的事的项目名，给卡片 / 目标标题用：模型给的名字里带着路径就取最后一段，机器起的目录名（日期、哈希）不当名字，
    都没有就用「{工具名} 里的项目」。不让本机路径原样出现在标题里（11-15 sunny：卡片标题是 C:\\Users\\…\\a5c4c19e）。"""
    raw = str(raw or "").strip()
    if re.search(r"[（(].*[\\/].*[）)]", raw) and not re.match(r"^(?:[A-Za-z]:)?[\\/]", raw):
        raw = clean_title(raw, lang)
    elif raw and (re.search(r"[\\/]", raw) or re.match(r"^[A-Za-z]:", raw)):
        raw = _tail(raw)
    elif raw and _MEANINGLESS.match(raw):
        raw = ""
    # 旧候选可能只剩路径末段和包住路径的右括号。
    for left, right in (("（", "）"), ("(", ")")):
        while raw.endswith(right) and raw.count(right) > raw.count(left):
            raw = raw[:-1].rstrip()
    return _clip(raw, 60) or _tail(path) or i18n.t("loop.projects.name_fallback", lang, tool=tool or "AI")


def clean_title(title: str, lang: str = "zh") -> str:
    """标题里夹着的本机路径换成最后一段目录名（没有有意义的就去掉）。"""
    def sub(m: "re.Match[str]") -> str:
        return _tail(m.group(0)) or ""
    out = _PATH_TOKEN.sub(sub, str(title or ""))
    out = re.sub(r"^[\s：:，,\-—]+", "", re.sub(r"\s{2,}", " ", out)).strip()
    return out or str(title or "").strip()


def _day(ts: float, app: "App") -> str:
    return datetime.fromtimestamp(ts, tz=app.tasks.tz).strftime("%Y-%m-%d") if ts else "?"


# ---------- 来源：其他 AI 工具的会话 ----------
SESSION_TS = "COALESCE(json_extract(state,'$.last_ts'), mtime)"


def _ready_ts() -> str:
    """一段会话什么时候起可以读：入库（seen_at）和停够（最后活动 + idle_hours）里晚的那个。往新读的游标按它推进——
    新设备同步来的旧会话入库晚、活动时间早，按活动时间推进会落进读过的窗口再也读不到。"""
    return f"MAX(seen_at, {SESSION_TS} + {_idle_s():.0f})"


_TOP = "json_extract(state,'$.parent') IS NULL AND json_extract(state,'$.spawned') IS NULL"  # 子会话、程序派出去的会话归父会话，不单独看


def readable(app: "App", agent: str | None = None, device: str | None = None) -> bool:  # default-ok: 未指定 agent/设备只判全局开关，指定时追加精确来源/设备开关
    """「其他 AI 工具的会话」和「目标」都开着、（给了 agent 时）这个工具的读取也开着，才读会话、才拉目标（T-110）。"""
    mods = app.modules
    if not (mods.enabled("agent_ingest") and mods.enabled("goals")):
        return False
    ai = getattr(app, "agent_ingest", None)
    if agent is not None and ai is not None and not ai.agent_on(agent):
        return False
    if agent is not None and device is not None:
        ing = getattr(app, "ingest", None)
        if ing is not None and hasattr(ing, "device_on"):
            from ..agent_ingest import source_id

            return all(ing.device_on(src, device) for src in {source_id(f"agent:{agent}"), f"agent.{agent}"})
    return True


def _agents_on(app: "App") -> list[str]:
    from ..agent_ingest.sources import AGENTS

    if not readable(app):
        return []
    ai = getattr(app, "agent_ingest", None)
    return [a for a in AGENTS if ai is None or ai.agent_on(a)]


def has_sessions(app: "App") -> bool:
    """每个工具只探索引首条。设备关闭时按二进制序跳过整个 node:<设备>: 前缀（: 的后继是 ;）。"""
    agents = _agents_on(app)
    if not agents:
        return False
    try:
        for agent in agents:
            lower = ""
            while row := _agent_db(app).one(
                "SELECT path FROM agent_ingest_files INDEXED BY ix_agent_session_gate"
                " WHERE closed=1 AND CASE WHEN json_valid(state) THEN json_extract(state,'$.turns')>0 END"
                " AND agent=? AND path>=? ORDER BY path LIMIT 1", (agent, lower)
            ):
                device = _device_of(row["path"])
                if readable(app, agent, device):
                    return True
                if not device:
                    break
                lower = f"node:{device};"
        return False
    except sqlite3.OperationalError as e:  # 表还没建（agent_ingest 没装）
        if not missing_table(e):
            raise
        return False


def _idle_s() -> float:
    return float(hpol("idle_hours", 24)) * 3600


def _device_of(path: str) -> str:
    m = _NODE.match(path or "")
    return m.group(1) if m else ""


def _on_device(device: str) -> tuple[str, tuple]:
    return ("path LIKE ?", (f"node:{device}:%",)) if device else ("path NOT LIKE 'node:%'", ())


def _observed_live(st: dict, seen_at: float) -> bool:
    """采到最后一条消息时还没停够。旧库用最近一次入库时间作保守判断，mtime 只供回读。"""
    ts = float(st.get("last_ts") or 0)
    seen = float(st.get("last_ts_seen_at") or seen_at)
    return 0 < ts <= seen < ts + _idle_s()


def _all_session_files(st: dict, cwd: str = "") -> list[str]:
    """会话状态里出现过的完整文件集合（privacy_files 不截断；包含只有 files 的历史行与 pending 消息）。
    隐私判断必须看全量，展示/摘要再按各自的预算裁剪。"""
    from .privacy_scope import resolve_path

    out: list[str] = []
    seen: set[str] = set()

    def add(vals: object) -> None:
        if not isinstance(vals, (list, tuple)):
            return
        for f in vals:
            if isinstance(f, str) and f:
                resolved = resolve_path(f, cwd) or f
                if resolved not in seen:
                    seen.add(resolved)
                    out.append(resolved)

    for key in ("privacy_files", "files"):
        add(st.get(key))
    for m in st.get("pending") or []:
        if not isinstance(m, dict):
            continue
        for key in ("files", "privacy_files"):
            add(m.get(key))
    return out


def _session(r: dict) -> dict:
    from ..agent_ingest.sources import NAMES

    st = json.loads(r["state"] or "{}")
    path = _NODE.sub("", r["path"])
    cwd = str(st.get("cwd") or "").rstrip("/\\") or ""
    all_files = _all_session_files(st, cwd)
    shown = list(st.get("files") or [])[:20] if isinstance(st.get("files"), (list, tuple)) else all_files[:20]
    return {"key": r["path"], "agent": r["agent"], "tool": NAMES.get(r["agent"], r["agent"]), "sid": str(st.get("sid") or ""),
            "source_id": str(r.get("source_id") or r["agent"]),
            "project": cwd, "device": _device_of(r["path"]), "title": str(st.get("title") or ""),
            "ts": float(r["ts"] or 0), "title_ts": float(st.get("first_ts") or r["ts"] or 0),
            "ready": float(r.get("ready") or 0), "observed_live": _observed_live(st, r.get("seen_at") or 0),
            "files": [str(f) for f in shown], "privacy_files": all_files,
            "ref": "file://" + path.split("#")[0].replace("\\", "/")}


def sessions(app: "App", *, after: float | None = None, before: float | None = None, project: tuple[str, str] | None = None,
             limit: int = 10, settled: bool = True) -> list[dict]:
    """已结束、有用户回合、读取开着的工具的顶层会话（关掉的工具已入库的也不读）。after：比它新的，从旧到新取（补上两圈之间新来的）；before：比它旧的，从新到旧取（回读历史）。
    project：(设备, 路径)。settled：只要最后活动已超过 idle_hours 的（真停下的；还在跑或刚结束的不看）。"""
    agents = _agents_on(app)
    if not agents:
        return []
    where, args = ["closed=1", "json_extract(state,'$.turns')>0", _TOP, f"agent IN ({','.join('?' * len(agents))})"], list(agents)
    if settled:
        where.append(f"{SESSION_TS}<=?")
        args.append(now() - _idle_s())
    if after is not None:  # 往新读按「可以读的时刻」比，不按活动时间（见 _ready_ts）
        where.append(f"{_ready_ts()}>?")
        args.append(after)
    if before is not None:
        where.append(f"{SESSION_TS}<?")
        args.append(before)
    if project is not None:
        q, a = _on_device(project[0])
        where += ["RTRIM(json_extract(state,'$.cwd'),'/\\')=?", q]
        args += [project[1], *a]
    order = "ready ASC" if after is not None and before is None else "ts DESC"
    rows = _agent_db(app).all(f"SELECT path, source_id, agent, state, seen_at, {SESSION_TS} AS ts, {_ready_ts()} AS ready FROM agent_ingest_files WHERE {' AND '.join(where)} ORDER BY {order}",
                      tuple(args))
    out = []
    for r in rows:
        if not readable(app, r["agent"], _device_of(r["path"])):
            continue
        out.append(_session(r))
        if len(out) >= int(limit):
            break
    return out


def owner(s: dict) -> str:
    """一段会话归哪个项目：有工作目录就是目录；没有的（Cursor 聊天库、Gemini、Hermes 这类工具的存储里就没有目录）按会话各自成一项，不并成「某工具的无名桶」——
    桶里混着不相干的事，理出来的候选、目标、现状都只有一个，之后再也分不开（11-19 daheng：?Cursor 一天 79 次调用、115 段）。"""
    return s["project"] or f"?{s['tool']}:{s['sid'] or s['key']}"


def last_activity(app: "App", device: str, path: str) -> float:
    """这个项目在这台设备上最后一次有动静（任何工具、含还没结束的会话和子会话）。"""
    if not path:
        return 0.0
    q, a = _on_device(device)
    rows = _agent_db(app).all(f"SELECT agent, {SESSION_TS} AS t FROM agent_ingest_files WHERE RTRIM(json_extract(state,'$.cwd'),'/\\')=? AND {q}", (path, *a))
    return max((float(r["t"] or 0) for r in rows if readable(app, r["agent"], device)), default=0.0)


def _next_settle(app: "App", after: float | None) -> float | None:
    """还没停够的会话里最早那段什么时候算停下（到时再醒来看）；没有 None。"""
    where, args = ["closed=1", "json_extract(state,'$.turns')>0", _TOP, f"{SESSION_TS}>?"], [now() - _idle_s()]
    if after is not None:  # 游标 new_at 是「可以读的时刻」，同口径比
        where.append(f"{_ready_ts()}>?")
        args.append(after)
    rows = _agent_db(app).all(f"SELECT path, agent, {SESSION_TS} AS t FROM agent_ingest_files WHERE {' AND '.join(where)}", tuple(args))
    nums = [float(r["t"]) for r in rows if r.get("t") and readable(app, r["agent"], _device_of(r["path"]))]
    return min(nums) + _idle_s() + 60 if nums else None


def _obs_session_meta(row: dict) -> list[dict]:
    ents = row.get("entities")
    if isinstance(ents, str):
        try:
            ents = json.loads(ents or "[]")
        except ValueError:
            return []
    return [e for e in (ents if isinstance(ents, list) else [])
            if isinstance(e, dict) and e.get("type") == privacy_scope.SESSION_ENTITY]


def _transcript_belongs(s: dict, row: dict) -> bool:
    """观察是否属于这段精确会话：来源、设备、会话身份三者都核对；旧观察没有元数据时才按精确 header 兜底。"""
    expected_dev = str(s.get("device") or "")
    row_dev = str(row.get("device_id") or "")
    metas = _obs_session_meta(row)
    if metas:
        # 新元数据：空设备 ID 是本机，不是通配符；必须与目标设备完全相同，避免 node:mac 与本地同路径同 sid 串读。
        if row_dev != expected_dev:
            return False
        for meta in metas:
            if str(meta.get("agent") or s.get("agent") or "") != s.get("agent"):
                continue
            if str(meta.get("sid") or "") != str(s.get("sid") or ""):
                continue
            if str(meta.get("device_id") or "") != expected_dev:
                continue
            return True
        return False
    # 查询本身明确带 o.device_id：没有新元数据的旧观察也必须严格匹配设备（本机是空串），不能按 header 把旧本机行串给具名远端。
    if row_dev != expected_dev:
        return False
    sid = str(s.get("sid") or "")
    header = str(row.get("text") or "").split("\n", 1)[0]
    return not sid or header.endswith(f" · 会话 {sid}")


def session_text(app: "App", s: dict, chars: int | None = None, *, scope: privacy_scope.PrivacyScope | None = None) -> str:  # default-ok: 缺省按当前 app 策略读取，不跳过过滤
    """这段会话的原文（agent.transcript，已脱敏）。
    chars 不给（历史回读）：取这段会话的全部片段、一个字不截——放不下模型窗口由 _one_project 分段，不在这里截（用户 11-25 定）。
    chars 给了（ingest/agent_recent 看最近一个回合，不在这次改动范围）：照旧只取最后 3 片、留末尾 chars 字。"""
    adb = _agent_db(app)
    with app.db.snapshot(), adb.snapshot():
        scope = scope or privacy_scope.load(app)
        if scope.session_blocked(s) or not readable(app, s.get("agent"), s.get("device")):
            return ""
        rows = _transcript_parts(app, s, scope, recent=chars is not None)
    parts = [t for text, at in reversed(rows) if (t := scope.scrub(text.split("\n\n", 1)[-1], at=at))]
    body = "\n\n".join(parts)
    return body[-chars:] if chars is not None and len(body) > chars else body


def _transcript_parts(app: "App", s: dict, scope: privacy_scope.PrivacyScope, *, recent: bool) -> list[tuple[str, float]]:
    """在调用方的读快照中按新到旧取原文，冷表只读已核准的行。"""
    from ..agent_ingest import source_id

    source = source_id(f"agent:{s.get('agent') or s.get('source_id') or ''}")
    refs = [s["ref"]]
    raw_key = str(s.get("key") or "").split("#", 1)[0]
    if raw_key:
        full_ref = "file://" + raw_key.replace("\\", "/")
        if full_ref not in refs:
            refs.append(full_ref)
    # raw_ref = "<ref>#<片号>"：按区间取（'$' 紧跟 '#'），走 ix_observations_transcript；LIKE 用不上索引，几万片原文整表扫会卡住事件循环
    spans = " OR ".join("(o.raw_ref>=? AND o.raw_ref<?)" for _ in refs)
    span_args: list[Any] = []
    for ref in refs:
        span_args += [ref + "#", ref + "$"]
    expected_dev = str(s.get("device") or "")
    adb = _agent_db(app)
    scan = ("SELECT o.id, o.created_at, o.observed_at, o.device_id, o.source, o.raw_ref, o.entities, o.rowid AS rowid"
            " FROM agent_observations o WHERE o.source=? AND o.kind='agent.transcript' AND (" + spans + ") AND COALESCE(o.device_id,'')=?")
    scan_args = [source, *span_args, expected_dev]
    sid = str(s.get("sid") or "")

    page_size = 32
    order = " ORDER BY o.observed_at DESC, o.rowid DESC LIMIT ?"

    def page(last: dict | None) -> list[dict]:
        if last is None:
            return adb.all(scan + order, (*scan_args, page_size))
        at = last["observed_at"]
        batch = adb.all(scan + " AND o.observed_at=? AND o.rowid<?" + order, (*scan_args, at, last["rowid"], page_size))
        if len(batch) < page_size:
            batch.extend(adb.all(scan + " AND o.observed_at<?" + order, (*scan_args, at, page_size - len(batch))))
        return batch

    chosen: list[tuple[str, float]] = []
    pending: list[tuple[str, float]] = []

    def fetch_pending() -> None:
        ids = tuple(mid for mid, _ in pending)
        rows = adb.all(f"SELECT obs_id, text FROM agent_observation_bodies WHERE obs_id IN ({','.join('?' * len(ids))})", ids)
        bodies = {r["obs_id"]: r["text"] for r in rows}
        chosen.extend((bodies[mid], at) for mid, at in pending if mid in bodies)
        pending.clear()

    last = None
    while batch := page(last):
        for row in batch:
            # 会话文件列表可能在构造 s 后扩充，按热行中的最新归属和路径重新核对。
            if scope.observation_blocked(row):
                continue
            if sid and not _obs_session_meta(row):  # 旧格式只探测首行，确认 sid 后才取正文
                line = adb.one("SELECT CASE WHEN instr(text, char(10))>0 THEN substr(text, 1, instr(text, char(10))) ELSE text END AS text"
                               " FROM agent_observation_bodies WHERE obs_id=?", (row["id"],))
                row = {**row, "text": str((line or {}).get("text") or "")}
            if not _transcript_belongs(s, row):
                continue
            pending.append((row["id"], row["observed_at"] or row["created_at"]))
            if len(pending) == (3 - len(chosen) if recent else page_size):
                fetch_pending()
                if recent and len(chosen) == 3:
                    return chosen
        if len(batch) < page_size:
            break
        last = batch[-1]
    if pending:
        fetch_pending()
    return chosen


# ---------- 一圈 ----------
class Pull:
    """一圈里进候选 / 并进 / 只记的计数。"""

    def __init__(self):
        self.projects = self.pulled = self.merged = self.noted = self.done = self.bad = self.skipped = 0


async def agent_sessions_segment(app: "App", rnd: "Round") -> str:
    """一圈：取一小批没看过、真停下的会话（先补新来的，再往旧里读），按设备 + 项目理一遍；还有就马上接着，看完了等新会话或等下一段停够。"""
    cur = rnd.state.get("cursor") or {}
    new_at, old_at = cur.get("new_at"), cur.get("old_at")
    batch = int(hpol("batch", 6))
    if new_at is None:
        picked, newer = await jobs_bg.current().thread(partial(sessions, app, limit=batch), kind="history_read", name="history.sessions"), True
    else:
        picked, newer = await jobs_bg.current().thread(partial(sessions, app, after=float(new_at), limit=batch), kind="history_read", name="history.sessions"), True
        if not picked:
            floor = float(hpol("backfill_days", 0) or 0)
            stop_at = now() - floor * 86400 if floor else None
            picked, newer = await jobs_bg.current().thread(partial(sessions, app, before=float(old_at), limit=batch), kind="history_read", name="history.sessions"), False
            if stop_at:
                picked = [s for s in picked if s["ts"] >= stop_at]
    if not picked:
        await _wake_later(app, rnd, new_at)
        return await work_graph.belong_step(app, rnd)  # 这一圈没有会话可读：顺手把还没归到项目下面的目录 / 目标归一小批（一圈一次调用）
    done = set(cur.get("done") or [])  # 这一批里上一圈已经理完的会话：被叫停时游标不动（还是这一批），但理完的不再重做，不重复花模型（11-19：一圈白跑 894 秒）
    groups: dict[tuple[str, str], list[dict]] = {}
    for s in picked:
        if s["key"] not in done:
            groups.setdefault((s["device"], owner(s)), []).append(s)
    tally = Pull()
    for key, ss in groups.items():
        if not readable(app):
            return ""  # 这一圈半路上关了读取或目标：不再理、不再拉，游标不动
        if not await rnd.pause_point():
            return ""  # 该收工：游标不动，下一圈接着理这一批里还没理完的
        await _one_project(app, rnd, key, ss, tally)
        done |= {s["key"] for s in ss}
        rnd.save(cursor={"done": sorted(done)})
    ts = [s["ts"] for s in picked]
    ready = [s["ready"] for s in picked]
    patch = {"new_at": max([*ready, float(new_at)]) if new_at is not None else max(ready),
             "old_at": min([*ts, float(old_at)]) if old_at is not None else min(ts),
             "seen": int(cur.get("seen") or 0) + len(picked), "done": [], "timeouts": {}}
    lang = i18n.effective(app)
    more = bool(await jobs_bg.current().thread(partial(sessions, app, after=patch["new_at"], limit=1), kind="history_read", name="history.more")
                or await jobs_bg.current().thread(partial(sessions, app, before=patch["old_at"], limit=1), kind="history_read", name="history.more"))
    reach = _day(patch["old_at"], app)
    rnd.save(progress=i18n.t("loop.projects.agent.progress", lang, n=patch["seen"], day=reach), cursor=patch,
             next=i18n.t("loop.projects.agent.next_more" if more else "loop.projects.agent.next_new", lang))
    if more:
        rnd.wake("now")
    else:
        await _wake_later(app, rnd, patch["new_at"])
    return i18n.t("loop.projects.agent.note", lang, n=len(picked), projects=tally.projects, pulled=tally.pulled, merged=tally.merged,
                  noted=tally.noted, done=tally.done) + (i18n.t("loop.projects.agent.bad", lang, bad=tally.bad) if tally.bad else "") + ("" if newer else i18n.t("loop.projects.agent.older", lang, day=reach))


async def _wake_later(app: "App", rnd: "Round", after: float | None) -> None:
    at = await jobs_bg.current().thread(_next_settle, app, after, kind="history_read", name="history.next_settle")
    rnd.wake(datetime.fromtimestamp(at, tz=app.tasks.tz).isoformat() if at else "new_data")


def _goals_listing(app: "App") -> tuple[str, dict[str, dict]]:
    gs = app.goals.own("active")[: int(hpol("goals_max", 40))]  # 只列用户自己的目标：接来的目标 source 也是 user_goal，一百个也有，会把用户的挤出 40 个名额
    lines = [f"- {g['goal_id']}：{g['title']}" + (f"（{(g.get('summary') or '')[:80]}）" if g.get("summary") else "") for g in gs]
    return "\n".join(lines) or "（没有）", {g["goal_id"]: g for g in gs}


def _memory(app: "App", query: str) -> str:
    mem = getattr(app, "memory", None)
    if mem is None or not query.strip():
        return "（没有）"
    try:
        hits = mem.search(query, top_k=int(hpol("memory_hits", 5)))
    except Exception:  # 记忆检索出错不挡这一圈
        log.warning("history memory search failed", exc_info=True)
        return "（没有）"
    return "\n".join(f"- {str(h.get('text') or '')[:200]}" for h in hits) or "（没有）"


def _is_timeout(e: BaseException) -> bool:
    return isinstance(e, TimeoutError) or getattr(e, "kind", None) == "timeout" or isinstance(getattr(e, "inner", None), TimeoutError)


def _tkey(key: tuple[str, str]) -> str:
    return f"{key[0]}|{key[1]}"


def _timed_out(rnd: "Round", key: tuple[str, str]) -> bool:
    """这一组又超时了一次：记在这一段的游标里（cursor.timeouts，随游标存盘，Core 重启也接得上）。到上限返回 True = 跳过这一组（游标照常前进，计数随之清掉）；没到返回 False = 照旧抛出。
    计数不另起常驻字典：每一圈收尾写游标时 timeouts 整个换成空的（见 agent_sessions_segment），这一组成功 / 被跳过时也清掉自己那一条。"""
    from ..runtime import vars as v

    cap = v.get("PAM_BG_JSON_TIMEOUT_SKIP")
    cap = int(v.default("PAM_BG_JSON_TIMEOUT_SKIP") if cap is v.UNSET or cap is None else cap)
    tos = dict((rnd.state.get("cursor") or {}).get("timeouts") or {})
    n = int(tos.get(_tkey(key)) or 0) + 1
    if n >= cap:
        tos.pop(_tkey(key), None)
        rnd.save(cursor={"timeouts": tos})
        log.warning("history %s 连续超时 %d 次，这一组先跳过、游标往前走", _tkey(key)[:80], n)
        return True
    tos[_tkey(key)] = n
    rnd.save(cursor={"timeouts": tos})
    return False


def _clear_timeouts(rnd: "Round", key: tuple[str, str]) -> None:
    tos = dict(((getattr(rnd, "state", None) or {}).get("cursor") or {}).get("timeouts") or {})
    if tos.pop(_tkey(key), None) is not None:
        rnd.save(cursor={"timeouts": tos})


_SESSION_HEAD = re.compile(r"^### 会话 (\d+)：")


def _tasks_budget(llm: Any):
    """tasks 角色的生效上下文预算（档位、引擎自报、撞过超长后学到的上限取最小）；测试替身没有 cfg 时返回 None（不分段）。"""
    cfg = getattr(llm, "cfg", None)
    if cfg is None:
        return None
    model = cfg.model_for("tasks")
    learned_lookup = getattr(llm, "learned_ctx", None)
    learned = learned_lookup(model) if callable(learned_lookup) else None
    return context_budget.budget_for(cfg, model, learned)


def _later_budget(llm: Any) -> int:
    """「同一项目更晚的会话」最多占生效输入上限的 20%（至少 1000 token）；测试替身没有 cfg 时返回 0 = 不裁。"""
    budget = _tasks_budget(llm)
    if budget is None:
        return 0
    input_max = min(budget.input_max, budget.hard)
    return max(1000, input_max // 5)


def _fit_text(text: str, max_tokens: int) -> str:
    """把固定材料裁到 max_tokens 以内：保留前段，末尾注明省略。"""
    if max_tokens <= 0 or estimate_text_budget(text) <= max_tokens:
        return text
    note = "\n（内容过长，已省略）"
    keep = max(1, max_tokens - estimate_text_budget(note))
    return _prefix_within(text, keep) + note


def _prefix_within(text: str, budget_tokens: int) -> str:
    """用 split_by_budget 把 text 按预算切开，贪心取能放进预算的最长前段（保留原文顺序）。"""
    if budget_tokens <= 0 or estimate_text_budget(text) <= budget_tokens:
        return text
    pieces = [piece for segment in split_by_budget([text], budget_tokens) for piece in segment]
    out = ""
    for piece in pieces:
        candidate = out + piece
        if estimate_text_budget(candidate) <= budget_tokens:
            out = candidate
            continue
        rem = budget_tokens - estimate_text_budget(out)
        if not out or rem >= 32:
            take = max(1, len(piece) * max(1, rem) // max(1, estimate_text_budget(piece)))
            out = out + piece[:take]
        break
    while out and estimate_text_budget(out) > budget_tokens:
        out = out[: max(0, len(out) - max(1, len(out) // 100))]
    return out


def _fit_later(later_parts: list[str], budget_tokens: int) -> str:
    """更晚会话原文超预算时裁到预算内：每条保留标题行和能放进预算的前段片段，末尾附一句省略提示。"""
    text = "\n\n".join(later_parts) or "（没有）"
    if budget_tokens <= 0 or estimate_text_budget(text) <= budget_tokens:
        return text
    note = "（更晚会话原文过长，已省略部分内容）"
    join = "\n\n"
    join_cost = estimate_text_budget(join) * (len(later_parts) + 1)
    available = max(1, budget_tokens - estimate_text_budget(note) - 32 - join_cost)
    share = max(1, available // max(1, len(later_parts)))
    kept: list[str] = []
    for part in later_parts:
        if estimate_text_budget(part) <= share:
            kept.append(part)
            continue
        head, sep, body = part.partition("\n")
        head_tokens = estimate_text_budget(head)
        if sep and head_tokens < share - 80:
            snippet = _prefix_within(body, max(32, share - head_tokens - 8))
            kept.append(f"{head}\n{snippet}")
        else:
            kept.append(_prefix_within(part, share))
    return join.join([*kept, note])


def _sessions_budget(llm: Any, prompt_without_sessions: str) -> int:
    """这一组会话原文能用多少 token：tasks 角色模型的生效 input_max 减去提示词其余部分（说明、更晚的会话、记忆、目标列表、belong）和 JSON 壳余量。
    其余部分已经占满时不再倒加一个正 floor 去撑爆窗口：只留最小可分段值并记日志。
    配置从模型客户端拿（llm.cfg 就是应用配置，不再多一处 app.cfg 直取）；客户端没有配置（测试替身）时返回 0 = 不分段。"""
    budget = _tasks_budget(llm)
    if budget is None:
        return 0
    input_max = min(budget.input_max, budget.hard)
    fixed = estimate_text_budget(prompt_without_sessions)
    remaining = input_max - fixed - 512
    if remaining >= 1024:
        return remaining
    floor = max(256, min(remaining, input_max // 8))
    log.warning("goal.history 提示词其余部分约 %d token，tasks 模型生效输入上限 %d，会话原文按 %d token 分段", fixed, input_max, floor)
    return floor


def _segment_sessions(segments: list[list[str]]) -> list[set[int]]:
    """每段里有哪些会话（下标从 0 起）。单条超预算被切开的会话，后面几片没有「### 会话 N：」标题，算进上一个出现的会话。"""
    owned: list[set[int]] = []
    current = -1
    for segment in segments:
        members: set[int] = set()
        for piece in segment:
            head = _SESSION_HEAD.match(piece)
            if head:
                current = int(head.group(1)) - 1
            if current >= 0:
                members.add(current)
        owned.append(members)
    return owned


def merge_history_outputs(segments: list[list[str]], results: list[Any], ss: list[dict]) -> Any:
    """分段跑出来的几份 goal.history 结果合成一份，格式和一次调用的输出相同（{"project", "todos", "belongs"}）。
    会话编号全组统一（第 2 段里还是「会话 4」），todos[].session 不用改号。合并规则：
    - project：每个字段取「含最新会话的那一段」的非空值，空的再按各段最新会话从新到旧往下找；
    - todos：按段的顺序拼接，title 归一化（_norm）后相同的只留第一条；
    - belongs.to：拼接去重保序；belongs.new：拼接，ref（没有 ref 用 name）归一化后相同的只留第一条；
    - 其余键：取第一份里有的。
    不是 JSON 对象的那几段丢掉；全都不是时原样返回最后一份（由调用方按「返回的不是 JSON 对象」记账）。"""
    owned = _segment_sessions(segments)
    pairs = [(result, owned[index] if index < len(owned) else set()) for index, result in enumerate(results) if isinstance(result, dict)]
    if not pairs:
        return results[-1] if results else None

    def newest_in(members: set[int]) -> float:
        return max((ss[i]["ts"] for i in members if 0 <= i < len(ss)), default=0.0)

    merged_project: dict[str, Any] = {}
    for result, _members in sorted(pairs, key=lambda pair: newest_in(pair[1]), reverse=True):
        project_part = result.get("project")
        if not isinstance(project_part, dict):
            continue
        for field_name, value in project_part.items():
            if field_name not in merged_project or (not str(merged_project[field_name] or "").strip() and str(value or "").strip()):
                merged_project[field_name] = value

    merged_todos: list[Any] = []
    seen_titles: set[str] = set()
    belongs_to: list[Any] = []
    belongs_new: list[Any] = []
    seen_new: set[str] = set()
    has_belongs = False
    for result, _members in pairs:
        for todo in result.get("todos") or []:
            title_key = _norm(todo.get("title")) if isinstance(todo, dict) else ""
            if title_key and title_key in seen_titles:
                continue
            if title_key:
                seen_titles.add(title_key)
            merged_todos.append(todo)
        belongs = result.get("belongs")
        if not isinstance(belongs, dict):
            continue
        has_belongs = True
        for target_ref in belongs.get("to") or []:
            if target_ref not in belongs_to:
                belongs_to.append(target_ref)
        for new_item in belongs.get("new") or []:
            new_key = _norm((new_item.get("ref") or new_item.get("name")) if isinstance(new_item, dict) else new_item)
            if new_key and new_key in seen_new:
                continue
            if new_key:
                seen_new.add(new_key)
            belongs_new.append(new_item)

    merged: dict[str, Any] = {}
    for result, _members in pairs:
        for extra_key, value in result.items():
            merged.setdefault(extra_key, value)
    merged["project"] = merged_project
    merged["todos"] = merged_todos
    if has_belongs:
        merged["belongs"] = {"to": belongs_to, "new": belongs_new}
    return merged


async def _one_project(app: "App", rnd: "Round", key: tuple[str, str], ss: list[dict], tally: Pull) -> None:
    device, project = key
    real = "" if project.startswith("?") else project
    scope = privacy_scope.load(app)
    if scope.path_blocked(project):
        return
    ss = [s for s in ss if not scope.session_blocked(s) and readable(app, s.get("agent"), s.get("device"))]
    if not ss:
        return
    newest = max(s["ts"] for s in ss)

    def read() -> tuple[float, list[str], list[str]]:
        """这一组要喂给模型的原文：同项目更晚的会话 + 每个会话的全部原文（不截断，放不下就分段）。每个 session_text 是一次区间查库，一组最多 6 + 3 个，串着做占住事件循环（11-20 线上 ~10 分钟一次的 0.5 s），放登记线程"""
        last = max(newest, last_activity(app, device, real))
        later = ([s for s in sessions(app, after=newest, project=(device, real), limit=int(hpol("later_max", 3)), settled=False)
                  if not scope.session_blocked(s)] if real else [])
        blocks = []
        for i, s in enumerate(ss):
            title = scope.scrub(str(s["title"] or ""), at=s.get("title_ts") or s["ts"]).strip()
            body = scope.scrub(session_text(app, s, scope=scope), at=s["ts"])
            if not title and not body:
                continue
            blocks.append(f"### 会话 {i + 1}：{s['tool']}，{_day(s['ts'], app)}" + (f"，「{title}」" if title else "")
                          + f"\n{body or '（原文已不在了，只有标题）'}")
        later_parts = []
        for s in later:
            title = scope.scrub(str(s["title"] or ""), at=s.get("title_ts") or s["ts"]).strip()
            body = scope.scrub(session_text(app, s, scope=scope), at=s["ts"])
            if title or body:
                later_parts.append(f"- {s['tool']}，{_day(s['ts'], app)}" + (f"，「{title}」" if title else "")
                                   + (f"\n{body}" if body else ""))
        return last, blocks, later_parts

    proj_last, blocks, later_parts = await jobs_bg.current().thread(read, kind="history_read", name="history.read")
    if not blocks:
        return
    llm = app.llm

    def prepare():
        listing, goals = _goals_listing(app)
        ask = work_graph.ask_dir(app, device, real, ss)  # 还没归到哪件更大的事的目录：这一次顺带问（不多调模型）
        stamp = now()
        memory = _memory(app, " ".join([scope.scrub(_tail(real), at=stamp)]
                                       + [scope.scrub(str(s["title"] or ""), at=s.get("title_ts") or s["ts"]).strip() for s in ss]))
        project_text = scope.scrub(real or "（不知道在哪个目录）", at=stamp) or "（不知道在哪个目录）"
        memory_text = scope.scrub(memory, at=stamp)
        goals_text = scope.scrub(listing, at=stamp)
        belong_text = scope.scrub(ask.text if ask else "", at=stamp)
        # 更晚会话只用来核对，不是这一批要理的正文：超过生效输入上限的 20% 就裁到预算内（每条保留标题和前段片段），别把整段超长原文塞进固定外壳
        later_text = _fit_later(later_parts, _later_budget(llm))

        def render(sessions_body: str) -> str:
            return prompts.render("steps/history_sessions", today=_day(now(), app), project=project_text, project_last=_day(proj_last, app),
                                  sessions=sessions_body, later=later_text, memory=memory_text, goals=goals_text, belong=belong_text)

        tasks_budget = _tasks_budget(llm)
        if tasks_budget is not None:
            input_max = min(tasks_budget.input_max, tasks_budget.hard)
            if estimate_text_budget(render("")) > input_max - 1024:
                log.warning("goal.history 固定外壳约 %d token 占满 tasks 模型生效输入上限 %d，裁短超长的更晚会话 / 记忆 / 目标材料", estimate_text_budget(render("")), input_max)
                share = max(256, (input_max - 1024) // 4)
                memory_text = _fit_text(memory_text, share)
                goals_text = _fit_text(goals_text, share)
                later_text = _fit_later(later_parts, min(_later_budget(llm), share))

        # 会话原文放不下 tasks 模型的输入上限（扣掉提示词其余部分）时按会话装箱分段，每段跑一次同样的调用再合并；只有一段时和以前一模一样
        segments = split_by_budget(blocks, _sessions_budget(llm, render("")))
        return goals, ask, render, segments

    goals, ask, render, segments = await jobs_bg.current().thread(prepare, kind="history_read", name="history.prepare")
    if len(segments) > 1:
        log.info("goal.history %s：%d 段会话原文放不下一次调用，分 %d 段", project[:80], len(ss), len(segments))

    async def run_one(segment: list[str], _index: int) -> Any:
        task = render("\n\n".join(segment))
        with model_gate.level(model_gate.IDLE):
            return await app.background.model_call(lambda: llm.chat_json([{"role": "user", "content": task}], role="tasks", kind="goal.history"), stop=rnd.stop)

    async def merge(results: list[Any]) -> Any:
        return merge_history_outputs(segments, results, ss)

    try:
        out = await run_segments(segments, run_one, merge)
    except llm_json.JsonTruncated:
        # 上游把输出截断了、半截 JSON 解析不了：这一组放弃、游标照常往前走。不抛出去——抛了游标不动，下一圈把同一批原样再算一遍，还是写不完
        llm_json.note("goal.history", "skipped")
        tally.skipped += 1
        return
    except Exception as e:  # 超时：偶发的照旧抛出（游标不动、下一圈重读）；同一组连着超时到上限就跳过，不再每圈烧一遍
        if getattr(e, "kind", None) == "too_long":
            # 输入仍超过上下文上限：确定性失败，重放同一批只会原地死循环；跳过这一组、游标照常往前走
            log.warning("goal.history %s：输入超过上下文上限（too_long），跳过这一组、游标往前走：%s", project[:80], str(e)[:200])
            llm_json.note("goal.history", "too_long_skipped")
            tally.skipped += 1
            return
        if not _is_timeout(e) or not _timed_out(rnd, key):
            raise
        llm_json.note("goal.history", "timeout_skipped")
        tally.skipped += 1
        return
    _clear_timeouts(rnd, key)
    if not isinstance(out, dict):
        tally.bad += 1  # 行为不变（这一批不记、游标照走），但留一行日志、算进这一圈的计数，别无声无息
        log.warning("goal.history 返回的不是 JSON 对象（%s），这个项目这一批没记：%s", type(out).__name__, project)
        return
    tally.projects += 1
    # 项目多久没动还值不值得接不由天数定：最后有动静的时间在输入里（project_last），still_cares 由这一步的模型判断
    pull = bool(hpol("pull", True)) and app.modules.enabled("goals")
    still: list[dict] = []
    dropped = await jobs_bg.current().thread(_dropped, app, kind="history_read", name="history.dropped") if pull else set()
    posts = Posts()
    name = project_name(str((out.get("project") or {}).get("name") or ""), real, ss[-1]["tool"], i18n.effective(app))
    for t in out.get("todos") or []:
        if not isinstance(t, dict) or not str(t.get("title") or "").strip():
            continue
        idx = str(t.get("session") or "").strip().lstrip("会话").strip()
        source_known = idx.isdecimal() and 0 < int(idx) <= len(ss)
        src = ss[int(idx) - 1] if source_known else ss[-1]
        if t.get("done_elsewhere"):
            tally.done += 1
            continue
        if pull and (source_known or len(ss) == 1) and src["observed_live"] and t.get("still_cares") and _norm(t["title"]) not in dropped:
            if _merge(app, t, src, goals, posts):
                tally.merged += 1
            else:
                enqueue(app, device, real, name, t, src, proj_last, posts)
                tally.pulled += 1
            continue
        tally.noted += 1
        lang = i18n.effective(app)
        still.append({"title": _clip(goal_text(str(t["title"]), lang), 120), "missing": goal_text(str(t.get("missing") or ""), lang)[:200], "tool": src["tool"], "day": _day(src["ts"], app)})
    posts.flush(app)
    _record(app, device, real or project, out.get("project") or {}, still, ss, proj_last)
    if ask:
        work_graph.settle_dir(app, ask, out.get("belongs"))


def _device_name(app: "App", device: str) -> str:
    if not device:
        return ""
    r = app.db.one("SELECT COALESCE(custom_name, display_name) AS n FROM devices WHERE node_id=?", (device,))
    return str((r or {}).get("n") or "")


def _source_line(app: "App", src: dict, project: str) -> str:
    dev = _device_name(app, src.get("device") or "")
    return (f"{src['tool']} · {project or '未知目录'} · {_day(src['ts'], app)}" + (f" · {dev}" if dev else "")
            + (f" · 会话 {src['sid']}" if src["sid"] else ""))


def _merge(app: "App", t: dict, src: dict, goals: dict[str, dict], posts: "Posts | None" = None) -> str | None:
    """同一件事已经有目标了：并进去（时间线上记一笔新看到的情况），不另建。模型给的 same_as 优先，其次标题一致。
    时间线上的这一笔先攒进 posts，一次调用理出的几件合成一条、和最近的重样的不记（Posts.flush）。"""
    gid = str(t.get("same_as") or "").strip()
    if gid not in goals:
        key = _norm(t["title"])
        gid = next((g["goal_id"] for g in goals.values() if _norm(g["title"]) == key), "")
    if not gid:
        return None
    _post(app, posts, gid, _clip(goal_text(str(t["title"]).strip(), i18n.effective(app)), 80), str(t.get("done") or ""), str(t.get("missing") or ""), src)
    return gid


class Posts:
    """一次调用里要往各个目标时间线上记的事：按目标攒着，flush 时每个目标只记一条（列出这几件的标题）。"""

    def __init__(self) -> None:
        self.by_goal: dict[str, list[tuple[str, str, str, dict]]] = {}

    def add(self, gid: str, title: str, done: str, missing: str, src: dict) -> None:
        self.by_goal.setdefault(gid, []).append((title, done, missing, src))

    def flush(self, app: "App") -> None:
        by_goal, self.by_goal = self.by_goal, {}
        for gid, entries in by_goal.items():
            _write_timeline(app, gid, entries)


_TIMELINE_BULLET = "• "


def _post(app: "App", posts: "Posts | None", gid: str, title: str, done: str, missing: str, src: dict) -> None:
    if posts is not None:
        posts.add(gid, title, done, missing, src)
    else:
        _write_timeline(app, gid, [(title, done, missing, src)])


def _recent_titles(app: "App", gid: str) -> set[str]:
    """这个目标时间线上最近 N 条（N = 配置表 PAM_HISTORY_TIMELINE_DEDUP）里记过的标题（规范化后）：旧写法每条第一行是标题，新写法每件一行「• 标题」。"""
    from ..runtime import vars as runtime_vars

    n = int(runtime_vars.resolve("PAM_HISTORY_TIMELINE_DEDUP", app=app) or 0)
    if n <= 0:
        return set()
    out: set[str] = set()
    for summary in app.goals.recent_proactive(gid, n):
        lines = summary.split("\n")
        out |= {_norm(lines[0])} | {_norm(x[len(_TIMELINE_BULLET):]) for x in lines if x.startswith(_TIMELINE_BULLET)}
    out.discard("")
    return out


def _write_timeline(app: "App", gid: str, entries: list[tuple[str, str, str, dict]]) -> None:
    """一次调用对一个目标只记一条：列出这几件的标题；标题和最近几条里的精确相同（_norm 后相等）的跳过，同一次里重样的也只留一件。"""
    seen = _recent_titles(app, gid)
    keep: list[tuple[str, str, str, dict]] = []
    for e in entries:
        k = _norm(e[0])
        if k and k not in seen:
            seen.add(k)
            keep.append(e)
    if not keep:
        return
    lines: list[str] = []
    for title, done, missing, src in keep:
        lines.append(_TIMELINE_BULLET + title)
        if detail := (missing or done).strip().replace("\n", " "):
            lines.append("  " + detail[:120])
    tools = list(dict.fromkeys(e[3]["tool"] for e in keep))
    lines.append(_source_line(app, keep[-1][3], keep[-1][3].get("project") or ""))
    lang = i18n.effective(app)
    app.goals.add_update(gid, i18n.t("loop.projects.merged", lang, tool="、".join(tools)), goal_text("\n".join(lines), lang)[:1600], source="proactive")


# ---------- 后台候选 ----------
def _item(app: "App", t: dict, src: dict, project: str) -> dict:
    files = [str(f) for f in (t.get("files") or src["files"] or [])][:20]
    # 候选原题参与合并和撤销匹配。展示或生成目标时才移除其中的会话号。
    return {"title": _clip(str(t["title"]).strip(), 80), "what": str(t.get("what") or t["title"])[:400], "done": str(t.get("done") or "")[:400],
            "missing": _clip(str(t.get("missing") or ""), 400), "done_when": str(t.get("done_when") or "")[:300], "files": files,
            "tool": src["tool"], "agent": src.get("agent"), "source": _source_line(app, src, project), "ts": src["ts"],
            "source_checked": True}  # 历史整理只会把已核实实时采集的事交给 enqueue


def enqueue(app: "App", device: str, path: str, name: str, t: dict, src: dict, last_at: float, posts: "Posts | None" = None) -> str:
    """理出来的一件事进后台候选（不建目标）：同一项目（设备 + 路径）已有在排的候选就并进去；这个项目正在做的目标还开着就记在那个目标上。返回 cand_id。"""
    key = work_graph.dir_key(device, path or owner(src))
    item = _item(app, t, src, path)
    t_now = now()
    db = app.db
    row = db.one("SELECT * FROM history_candidates WHERE project=? AND status IN ('queued','started') ORDER BY status='queued' DESC, updated_at DESC LIMIT 1", (key,))
    if row and row["status"] == "started" and row["goal_id"]:
        g = db.one("SELECT status, loop FROM goals WHERE goal_id=?", (row["goal_id"],))
        # 只有目标还在做（loop 没停下）才记在它的时间线上；停滞 / 出错 / 已交出的目标没人在看，新理出的事要重新排队等开工，不能沉进去（11-19：800 条沉进两个停滞目标）
        if g and g["status"] == "active" and g["loop"] not in DEAD_LOOPS:
            _post(app, posts, row["goal_id"], item["title"], "", item["missing"], src)
            return row["cand_id"]
        row = None
    if row and row["status"] == "queued":
        items = json.loads(row["items"] or "[]")
        items = [x for x in items if _norm(x.get("title")) != _norm(item["title"])] + [item]
        with db.write() as c:
            c.execute("UPDATE history_candidates SET items=?, name=COALESCE(NULLIF(?,''), name), last_at=MAX(last_at, ?), updated_at=? WHERE cand_id=?",
                      (dumps(items[-int(hpol("items_max", 12)):]), name, last_at, t_now, row["cand_id"]))
        return row["cand_id"]
    cid = new_id("hc")
    with db.write() as c:
        c.execute("INSERT INTO history_candidates(cand_id,project,path,device,name,items,status,last_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (cid, key, path, device, name, dumps([item]), "queued", last_at, t_now, t_now))
    return cid


def candidates(app: "App") -> int:
    """还在排的候选有几件（「后台在做什么」里写「还有 N 件候选」）。"""
    try:
        r = app.db.one("SELECT COUNT(*) AS n FROM history_candidates WHERE status='queued'")
    except sqlite3.OperationalError as e:
        if not missing_table(e):
            raise
        return 0
    return int((r or {}).get("n") or 0)


def overview(app: "App", cand_limit: int = 30, project_limit: int = 20) -> dict:
    """给界面看的产出（「后台在做什么」里「接过来的事」一节）：还在排的候选（每件几条事、标题和差什么）和理出来的项目现状（目标、进展、卡点、下一步）。
    只给标题和短句，不给原文；候选 / 项目的名字不让本机路径原样出现。"""
    lang = i18n.effective(app)
    cands = []
    try:
        rows = app.db.all("SELECT * FROM history_candidates WHERE status='queued' ORDER BY last_at DESC, created_at LIMIT ?", (int(cand_limit),))
    except sqlite3.OperationalError as e:
        if not missing_table(e):
            raise
        return {"candidates": [], "projects": []}
    for c in rows:
        items = [x for x in json.loads(c["items"] or "[]") if isinstance(x, dict) and x.get("title")]
        tool = str((items[-1].get("tool") if items else "") or "AI")
        cands.append({"cand_id": c["cand_id"], "name": project_name(c["name"], c["path"], tool, lang), "tool": tool, "last_at": int(float(c["last_at"] or 0) * 1000),
                      "items": [{"title": _clip(goal_text(clean_title(str(x["title"]), lang), lang), 80), "missing": goal_text(str(x.get("missing") or ""), lang)[:120]} for x in items[-5:]], "count": len(items)})
    projs = [{"name": project_name(p["name"], "", (p["tools"] or ["AI"])[0], lang), "goal": p["goal"], "progress": p["progress"], "blocker": p["blocker"], "next": p["next"],
              "tools": p["tools"], "last_at": int(float(p["last_at"] or 0) * 1000),
              "open": [_clip(goal_text(clean_title(str(x.get("title") or ""), lang), lang), 80) for x in p["open"][:5] if isinstance(x, dict)]}
             for p in projects(app, project_limit)]
    return {"candidates": cands, "projects": projs}


def drop_candidate(app: "App", cand_id: str) -> bool:
    """用户说这件不用接：候选收起（dropped），之后同一件事（标题归一化后相同）不再拉。只收还在排的；已开工的走目标上的「撤销 / 放弃」。"""
    with app.db.write() as c:
        n = c.execute("UPDATE history_candidates SET status='dropped', updated_at=? WHERE cand_id=? AND status='queued'", (now(), cand_id)).rowcount
    return bool(n)


def running_max() -> int:
    return int(design.policy("goals").get("loop.handoff_running_max", 3))


def _check_sources(app: "App", c: dict) -> bool:
    """旧候选没有采集标记，逐项核对当时的会话和消息。不能用项目后来有动静替早先的事作证。"""
    items = json.loads(c["items"] or "[]")
    def needs_check(item: dict) -> bool:
        return not item.get("goal_id") and not item.get("source_checked")

    unchecked = [item for item in items if needs_check(item)]
    if not unchecked:
        return bool(items)
    q, a = _on_device(c["device"])
    rows = _agent_db(app).all(
        f"SELECT agent, state, seen_at FROM agent_ingest_files WHERE {q} AND {_TOP}"
        " AND COALESCE(RTRIM(json_extract(state,'$.cwd'),'/\\'),'')=?"
        f" AND json_extract(state,'$.last_ts') IN ({','.join('?' * len(unchecked))})",
        (*a, c["path"], *(item.get("ts") for item in unchecked)))
    live = set()
    for r in rows:
        st = json.loads(r["state"])
        if _observed_live(st, r["seen_at"]):
            live.add((r["agent"], str(st.get("sid") or ""), st["last_ts"]))
    keep = []
    for item in items:
        if needs_check(item):
            sid = _SID.search(item.get("source") or "")
            if not sid or (item.get("agent"), sid.group(1), item.get("ts")) not in live:
                continue
            item["source_checked"] = True
        keep.append(item)
    if not keep:
        _set_cand(app, c["cand_id"], status="stale")  # 不算用户撤销；以后真实追加仍可重新入队
        return False
    c["items"] = dumps(keep)
    _set_cand(app, c["cand_id"], items=c["items"])
    return True


def refill(app: "App") -> list[str]:
    """同时在做的接过来的目标不到上限时，从候选里按项目最近有动静的先、取项目已停够 idle_hours 的建成目标开做。返回这次开工的 goal_id。
    在做 = 目标没结束、loop 开着；交给用户（loop 结束）、暂停、卡住、出错的都让出名额。"""
    if not bool(hpol("pull", True)) or not readable(app) or not switches.on("history"):
        return []
    free = running_max() - len(app.loops.handoffs())
    if free <= 0:
        return []
    up: list[str] = []
    for c in app.db.all("SELECT * FROM history_candidates WHERE status='queued' ORDER BY last_at DESC, created_at"):
        if len(up) >= free:
            break
        if not _check_sources(app, c) or not readable(app, _cand_agent(c)):
            continue  # 拉来这件事的那个 AI 工具的读取关了：先不开工，开回来再说
        last = max(float(c["last_at"] or 0), last_activity(app, c["device"], c["path"]))
        if now() - last < _idle_s():
            continue  # 这个项目又有动静了：他还在做，先不接
        gid = _start(app, c)
        if gid:
            up.append(gid)
    return up


def _cand_agent(c: dict) -> str | None:
    """这条候选是从哪个 AI 工具的会话里理出来的（最新那件；旧候选没记就是 None）。"""
    try:
        items = json.loads(c["items"] or "[]")
    except ValueError:
        return None
    return next((x["agent"] for x in reversed(items) if isinstance(x, dict) and x.get("agent")), None)


def _set_cand(app: "App", cid: str, **kv: Any) -> None:
    with app.db.write() as c:
        c.execute(f"UPDATE history_candidates SET {', '.join(f'{k}=?' for k in kv)}, updated_at=? WHERE cand_id=?", (*kv.values(), now(), cid))


def _candidate_title(name: str, items: list[dict], lang: str) -> str:
    first = clean_title(items[0]["title"], lang)
    return first if len(items) == 1 else i18n.t("loop.projects.cand_title", lang, name=name, first=first, n=len(items), more=len(items) - 1)


def present_handoff_goals(app: "App", goals: list[dict]) -> None:
    """已有目标只在原文与当时的生成结果一致时重排。批量核对候选，不写库、不覆盖用户改名。"""
    pending = {}
    language = i18n.effective(app)
    for g in goals:
        if ORIGIN not in (g.get("loop_cfg") or ""):
            continue
        title, summary = g["title"], g["summary"] or ""
        for field in ("title", "summary", "description", "momentum"):
            if g.get(field):
                g[field] = goal_text(g[field], language)
        if not (len(title) == 80 or len(summary) == 200 or re.search(r"[）)][:：]", title) or re.search(r"[。；.]；", summary)):
            continue
        cfg = app.loops.cfg(g)
        if cfg.get("origin") == ORIGIN and cfg.get("candidate"):
            pending[cfg["candidate"]] = g, title, summary
    if not pending:
        return
    for c in app.db.all("SELECT cand_id, name, path, items FROM history_candidates WHERE cand_id IN (SELECT value FROM json_each(?))",
                        (dumps(list(pending)),)):
        g, title, summary = pending[c["cand_id"]]
        items = json.loads(c["items"])
        if not items:
            continue
        missing = [x["missing"] for x in items if x.get("missing")]
        if summary == "；".join(missing)[:200]:
            g["summary"] = _clip(goal_text(_join_parts(missing), language), 200)
        name = c["name"].strip()
        lang = "en" if title.startswith(name + ": ") else "zh"
        if title == _candidate_title(name, items, lang)[:80]:
            name = project_name(name, c["path"], items[-1].get("tool"), lang)
            g["title"] = _clip(goal_text(_candidate_title(name, items, lang), language), 80)


def _start(app: "App", c: dict) -> str | None:
    """轮到了：建成目标（迁移收回的那个目标原样重开）并开 loop，在主聊天说一声。"""
    lang = i18n.effective(app)
    items = json.loads(c["items"] or "[]") or [{"title": c["name"] or c["path"] or "?"}]
    # 旧候选仍保留核对来源所用的原始会话号。只处理本次生成目标的副本。
    for item in items:
        for field in ("title", "what", "done", "missing", "source"):
            if item.get(field):
                item[field] = goal_text(item[field], lang)
    new = [x for x in items if not x.get("goal_id")]
    tool_name = str((new or items)[-1].get("tool") or "AI")
    title = goal_text(_candidate_title(project_name(c["name"], c["path"], tool_name, lang), items, lang), lang)
    done_when = i18n.t("loop.projects.done_when", lang, done_when="；".join(str(x.get("done_when") or x.get("missing") or x["title"]).strip() for x in items)[:600])
    src = {"tool": (new or items)[-1].get("tool") or "AI"}
    g = app.db.one("SELECT * FROM goals WHERE goal_id=?", (c["goal_id"],)) if c["goal_id"] else None
    if g:
        cfg = {k: v for k, v in json.loads(g.get("loop_cfg") or "{}").items() if k != "recalled"}
        app.goals.reopen(g["goal_id"], cfg)
        gid = g["goal_id"]
        if new:
            app.goals.add_update(gid, i18n.t("loop.projects.merged", lang, tool=src["tool"]),
                                 "\n".join(f"- {x['title']}：{x.get('missing') or ''}" for x in new)[:800], source="proactive")
        done_when = cfg.get("done_when") or done_when
    else:
        what = "\n".join(f"- {x['title']}" + (f"：{x['what']}" if x.get("what") and x["what"] != x["title"] else "") for x in items) if len(items) > 1 else items[0].get("what") or title
        files = list(dict.fromkeys(f for x in items for f in x.get("files") or []))[:20]
        missing = _join_parts(x["missing"] for x in items if x.get("missing"))
        fields = dict(what=what, done=_join_parts(x["done"] for x in items if x.get("done")), missing=missing,
                      files=(", " if lang == "en" else "、").join(files), project=c["path"],
                      source=("; " if lang == "en" else "；").join(dict.fromkeys(x["source"] for x in items if x.get("source"))))
        # 先按模板行省略空项，再填值，保留多行任务内容；空路径也不会被 _where 当作真实目录。
        empty = tuple("{" + key + "}" for key, value in fields.items() if not (value or "").strip())
        desc = "\n".join(line.format(**fields) for line in i18n.t("loop.projects.goal_desc", lang).splitlines()
                         if not any(token in line for token in empty))
        g = app.goals.create(_clip(title, 80), _clip(missing, 200), desc)
        gid = g["goal_id"]
        app.goals.add_update(gid, i18n.t("loop.projects.pulled", lang, tool=src["tool"]), items[-1].get("source") or "", source="proactive")
    try:
        app.loops.start(gid, done_when=done_when, origin=ORIGIN, meta={"project": c["path"], "device": c["device"], "candidate": c["cand_id"], "tool": src["tool"]},
                        origin_from=_cand_agent(c))
    except ValueError:
        log.warning("候选没开成 loop：%s", gid, exc_info=True)
        return None
    _set_cand(app, c["cand_id"], status="started", goal_id=gid)
    _tell(app, app.goals._row(gid), src)
    return gid


def _tell(app: "App", g: dict, src: dict) -> None:
    """开工时在主聊天说一声（主动出口的通知，自己一条）带「撤销」：点了目标放弃、loop 一起停（proactive_exits._undo），之后同一件事不再拉。"""
    ex = getattr(app, "proactive_exits", None)
    if ex is None:
        return
    lang = i18n.effective(app)
    from . import last_step
    from ..initiative.proactive_exits import from_line

    title = goal_text(g["title"], lang)
    ex.post(exit="notice", seen=i18n.t("loop.projects.told.seen", lang, tool=src["tool"], title=title), did=i18n.t("loop.projects.told.did", lang),
            why=from_line(last_step.provenance(app, g), lang == "en"),
            button=ex.program_button("undo"), topic=title, kind=last_step.HANDOFF_NOTICE_KIND, goal_id=g["goal_id"])


def _dropped(app: "App") -> set[str]:
    """他撤销或放弃过的接过来的目标、收起的候选（标题归一化）：同一件事不再拉。迁移收回的（recalled）不算。"""
    db = app.db
    rows = db.all("SELECT title, loop_cfg FROM goals WHERE status='retired' AND loop_cfg LIKE ?", (f"%{ORIGIN}%",))
    out = {_norm(r["title"]) for r in rows if (lambda c: c.get("origin") == ORIGIN and not c.get("recalled"))(json.loads(r["loop_cfg"] or "{}"))}
    for r in db.all("SELECT items FROM history_candidates WHERE status IN ('dropped','removed')"):
        out |= {_norm(x.get("title")) for x in json.loads(r["items"] or "[]")}
    return out


def _record(app: "App", device: str, project: str, p: dict, still: list[dict], ss: list[dict], last_at: float) -> None:
    """项目现状：有新说法就覆盖，没说的沿用；没进候选的事留在 open 里（只记，不开做）。"""
    key = work_graph.dir_key(device, project)
    old = app.db.one("SELECT * FROM history_projects WHERE project=?", (key,)) or {}
    def keep(k: str) -> str:
        return goal_text(str(p.get(k) or "").strip() or old.get(k) or "", i18n.effective(app))[:400]
    opened = (still + [x for x in json.loads(old.get("open") or "[]") if _norm(x.get("title")) not in {_norm(s["title"]) for s in still}])[:20]
    tools = list(dict.fromkeys(json.loads(old.get("tools") or "[]") + [s["tool"] for s in ss]))
    with app.db.write() as c:
        c.execute("INSERT INTO history_projects(project,name,goal,progress,blocker,next,open,tools,last_at,updated_at,device) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
                  " ON CONFLICT(project) DO UPDATE SET name=excluded.name, goal=excluded.goal, progress=excluded.progress, blocker=excluded.blocker,"
                  " next=excluded.next, open=excluded.open, tools=excluded.tools, last_at=MAX(last_at, excluded.last_at), updated_at=excluded.updated_at",
                  (key, keep("name") or project.rsplit("/", 1)[-1], keep("goal"), keep("progress"), keep("blocker"), keep("next"),
                   dumps(opened), dumps(tools), last_at, now(), device))


_SRC_LINE = re.compile(r"^(.+?) · .+ · (\d{4}-\d{2}-\d{2}|\?)")


def forget_tool(app: "App", tool: str) -> dict:
    """用户删掉了某个 AI 工具读到的全部会话（sources.forget agent.*）：由它推出的目标和项目现状跟着改。
    Familiar 只从这个工具拉进来的目标整个删（工作区文件不动，goals.delete）；还并进过别的工具或是用户自己的目标，只删时间线上出自这个工具的几笔；
    项目现状去掉这个工具，只剩它的整条删。按时间线和说明里的出处行（_source_line）认。"""
    def tools_of(text: str) -> set[str]:
        return {m.group(1) for ln in (text or "").splitlines() if (m := _SRC_LINE.match(ln.strip()))}

    removed, trimmed = [], 0
    db = app.db
    for g in db.all("SELECT goal_id, source, loop_cfg FROM goals"):
        ups = db.all("SELECT update_id, summary FROM goal_updates WHERE goal_id=? AND source='proactive'", (g["goal_id"],))
        mine = [u["update_id"] for u in ups if tool in tools_of(u["summary"])]
        if not mine:
            continue
        others = set().union(*(tools_of(u["summary"]) for u in ups)) - {tool}
        pulled = (json.loads(g["loop_cfg"] or "{}") or {}).get("origin") == ORIGIN
        if pulled and not others and (g["source"] or "user_goal") == "user_goal":
            app.goals.delete(g["goal_id"])
            removed.append(g["goal_id"])
            continue
        app.goals.delete_updates(mine)
        trimmed += len(mine)
    projects_left = 0
    for r in app.db.all("SELECT project, open, tools FROM history_projects"):
        tools = [t for t in json.loads(r["tools"] or "[]") if t != tool]
        if len(tools) == len(json.loads(r["tools"] or "[]")):
            continue
        with app.db.write() as c:
            if not tools:
                c.execute("DELETE FROM history_projects WHERE project=?", (r["project"],))
            else:
                opened = [x for x in json.loads(r["open"] or "[]") if x.get("tool") != tool]
                c.execute("UPDATE history_projects SET tools=?, open=?, updated_at=? WHERE project=?", (dumps(tools), dumps(opened), now(), r["project"]))
                projects_left += 1
    work_graph.sweep(app)  # 删掉的目标、目录的归属行跟着删；下面什么都不剩、名字不是他定的分组一起删
    return {"goals_removed": len(removed), "goal_updates_removed": trimmed, "projects_kept": projects_left}


def projects(app: "App", limit: int = 50) -> list[dict]:
    """在做的项目现状，最近有动静的在前。"""
    rows = app.db.all("SELECT * FROM history_projects ORDER BY last_at DESC LIMIT ?", (int(limit),))
    for row in rows:
        for key in ("name", "goal", "progress", "blocker", "next"):
            row[key] = goal_text(row[key], i18n.effective(app))
    return [{**r, "open": json.loads(r["open"] or "[]"), "tools": json.loads(r["tools"] or "[]")} for r in rows]


# ---------- 设备移除 ----------
def drop_device(app: "App", device: str) -> dict:
    """移除设备：它拉来的候选收起（removed），它拉来、还开着的目标标成不再追踪（retired，挂着的 loop 一起停，数据不删）。"""
    if not device:
        return {"candidates": 0, "goals": 0}
    try:
        with app.db.write() as c:
            n = c.execute("UPDATE history_candidates SET status='removed', updated_at=? WHERE device=? AND status='queued'", (now(), device)).rowcount
    except sqlite3.OperationalError as e:  # 只有「表还没建」（没装 history_loop）算没东西要收；收不起来时往上抛，按设备删除报失败
        if not missing_table(e):
            raise
        return {"candidates": 0, "goals": 0}
    gids = [r["goal_id"] for r in app.db.all("SELECT goal_id, loop_cfg FROM goals WHERE status NOT IN ('retired','completed') AND loop_cfg LIKE ?", (f"%{ORIGIN}%",))
            if (lambda cf: cf.get("origin") == ORIGIN and cf.get("device") == device)(json.loads(r["loop_cfg"] or "{}"))]
    for gid in gids:
        app.goals.update(gid, status="retired", celebrate=False)
    return {"candidates": n, "goals": len(gids)}


# ---------- 升级迁移：已有的接过来的目标收回候选 ----------
_PATH = re.compile(r"(?:项目路径：|Project path: )(.+?)(?:（这是你那份| \(your copy)")
_SID = re.compile(r"会话 ([\w.-]+)\s*$", re.M)


def _spoke(app: "App", g: dict) -> bool:
    """用户在这个目标里说过话：讨论线程或它的会话里有他发的、不是系统插的消息。"""
    return bool(app.db.one(
        f"SELECT 1 AS x FROM messages WHERE role='user' AND COALESCE({jsonx.sql_meta('meta', '$.hidden')},0)=0 AND COALESCE({jsonx.sql_meta('meta', '$.origin')},'chat') IN ('chat','todo')"
        " AND (session_id=? OR session_id IN (SELECT session_id FROM sessions WHERE json_extract(context,'$.goal_id')=?)) LIMIT 1",
        (g.get("thread_session_id") or "", g["goal_id"])))


def _made(app: "App", g: dict) -> bool:
    arts = getattr(app, "artifacts", None)
    return bool(arts is not None and arts.for_goal(g["goal_id"], limit=1))


def _worked(app: "App", g: dict) -> bool:
    return bool(app.db.one("SELECT 1 AS x FROM goal_loop_runs WHERE goal_id=? AND status='succeeded' LIMIT 1", (g["goal_id"],)))


def _where(app: "App", g: dict, cfg: dict) -> tuple[str, str]:
    """老目标没记项目和设备：从说明里的项目路径、出处里的会话号找回来。"""
    path, device = str(cfg.get("project") or ""), str(cfg.get("device") or "")
    desc = g.get("description") or ""
    if not path:
        m = _PATH.search(desc)
        path = m.group(1).strip() if m and m.group(1).strip() not in ("—", "-") else ""
    if not device:
        m = _SID.search(desc)
        r = _agent_db(app).one("SELECT path FROM agent_ingest_files WHERE json_extract(state,'$.sid')=? LIMIT 1", (m.group(1),)) if m else None
        device = _device_of(r["path"]) if r else ""
    return path, device


def recall(app: "App") -> dict:
    """升级迁移（做一次，kv 记着；再跑不重复）：接过来的、还开着的目标里，
    用户说过话的、有产物的、已经把结果交给用户的不动；做过完整一圈的（在做的）按项目最近有动静的留前 running_max 个；
    其余（没开工的、超出名额的）收回候选：同一项目并成一个候选，目标标 retired（loop_reason=recalled，数据和工作状态都留着），轮到时原样重开。"""
    if app.db.kv_get(RECALL_KV):
        return {"recalled": 0, "kept": 0, "candidates": 0}
    rows = [g for g in app.db.all("SELECT * FROM goals WHERE status='active' AND loop_cfg LIKE ?", (f"%{ORIGIN}%",))
            if json.loads(g["loop_cfg"] or "{}").get("origin") == ORIGIN]
    keep, working, idle = [], [], []
    for g in rows:
        cfg = json.loads(g["loop_cfg"] or "{}")
        path, device = _where(app, g, cfg)
        g["_cfg"], g["_path"], g["_device"] = {**cfg, "project": path, "device": device}, path, device
        g["_last"] = last_activity(app, device, path) or float(g["created_at"])
        if _spoke(app, g) or _made(app, g) or (g.get("loop") == "finished" and g.get("loop_reason") == "done"):
            keep.append(g)
        elif _worked(app, g) and g.get("loop") == "active":
            working.append(g)
        else:
            idle.append(g)
    working.sort(key=lambda g: (-g["_last"], g["created_at"]))
    keep += working[:running_max()]
    back = working[running_max():] + idle
    t = now()
    made: dict[str, str] = {}
    with app.db.write() as c:
        for g in keep:
            app.goals.set_loop_cfg(g["goal_id"], g["_cfg"])
        for g in sorted(back, key=lambda g: (-g["_last"], g["created_at"])):
            key = work_graph.dir_key(g["_device"], g["_path"] or f"?{g['goal_id']}")
            st = json.loads(g.get("loop_state") or "{}") if g.get("loop_state") else {}
            item = {"title": g["title"], "what": g.get("summary") or "", "missing": g.get("summary") or "", "goal_id": g["goal_id"],
                    "progress": str(st.get("progress") or "")[:400], "ts": g["_last"]}
            if key in made:
                r = c.execute("SELECT items FROM history_candidates WHERE cand_id=?", (made[key],)).fetchone()
                c.execute("UPDATE history_candidates SET items=?, updated_at=? WHERE cand_id=?", (dumps(json.loads(r[0]) + [item]), t, made[key]))
            else:
                made[key] = new_id("hc")
                name = g["_path"].replace("\\", "/").rsplit("/", 1)[-1] if g["_path"] else ""
                c.execute("INSERT INTO history_candidates(cand_id,project,path,device,name,items,status,goal_id,progress,last_at,created_at,updated_at)"
                          " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                          (made[key], key, g["_path"], g["_device"], name, dumps([item]), "queued", g["goal_id"], item["progress"], g["_last"], t, t))
            app.goals.recall(g["goal_id"], {**g["_cfg"], "recalled": True}, t)
    app.db.kv_set(RECALL_KV, dumps({"at": t, "recalled": len(back), "kept": len(keep), "candidates": len(made)}))
    if back:
        log.info("接过来的目标收回候选：%d 个目标并成 %d 个候选，留着 %d 个", len(back), len(made), len(keep))
    return {"recalled": len(back), "kept": len(keep), "candidates": len(made)}


# 历史来源：段名 -> 这一圈怎么做、来了哪些来源的新观察就醒、这个用户用不用得上。以后接别的历史来源在这里加一项
SOURCES = {"agent_sessions": {"fn": agent_sessions_segment, "sources": ["agent."], "applies": has_sessions}}


def install(app: "App") -> None:
    app.db.ensure(SCHEMA, {"history_projects": {"device": "TEXT NOT NULL DEFAULT ''"}})
    for name, spec in SOURCES.items():
        app.loops.register_segment(PRESET, name, spec["fn"], sources=spec["sources"], applies=lambda f=spec["applies"]: f(app))
    def _on_device_removed(ev: dict) -> None:
        if ev.get("event") == events.DEVICE_REMOVED:
            drop_device(app, (ev.get("payload") or {}).get("node_id") or "")

    app.bus.observe(_on_device_removed)
    work_graph.install(app)  # 事情属于哪件更大的事：两张表
    app.loops.refill.append(lambda: refill(app))


# ---------- 遗忘钩子（forget_run） ----------
def drop_pulled_goal(app: "App", g: dict) -> bool:
    """拉进来的目标是 Familiar 自己从 AI 工具会话里理出来的，不是用户建的：直接删（说明、时间线、loop 每圈的会话、目标工作区），不只列出来。"""
    
    gid = g["goal_id"]
    rel = app.goals.goal_dir(g)
    rounds = [r["session_id"] for r in app.db.all("SELECT session_id FROM sessions WHERE kind='task' AND parent_id=?", (gid,))]
    try:
        app.goals.delete(gid)
    except (KeyError, ValueError):
        return False
    for sid in rounds:
        if app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)):
            app.session_store.delete_session(sid)
    try:
        oscompat.rmtree(app.ws.path(rel), ignore_errors=True)
    except ValueError:
        pass
    log.info("遗忘连带删掉拉进来的目标 %s（%s）", gid, ORIGIN)
    return True


def pulled_goals(app: "App") -> list[dict]:
    out = []
    for g in app.db.all("SELECT * FROM goals WHERE loop_cfg LIKE ?", (f"%{ORIGIN}%",)):
        try:
            cfg = json.loads(g.get("loop_cfg") or "{}") or {}
        except ValueError:
            cfg = {}
        if cfg.get("origin") == ORIGIN:
            out.append(g)
    return out


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子：项目现状里写到这件事的整行删；拉进来的目标（说明、时间线、更新里写到）整个删（只在活库做，目标连着会话和工作区文件）。
    设备删除的项目 / 候选由通用规则按 plan 点名的主键删。"""
    if not scope.matching:
        return {}
    d = scope.conn(app, cx)
    n = 0
    rows = scope.hit_rows(d, "history_projects", ("name", "goal", "progress", "blocker", "next", "open"))
    for part in scope.chunks([r["_rid"] for r in rows]):
        with d.write() as c:
            c.execute(f"DELETE FROM history_projects WHERE rowid IN ({','.join('?' * len(part))})", part)
    n += len(rows)
    if not scope.archive:
        pulled = pulled_goals(app)
        upd_by_goal: dict[str, list[str]] = {}
        if pulled:
            for u in app.db.all("SELECT goal_id, title, summary FROM goal_updates"):
                gid = u.get("goal_id")
                if gid:
                    upd_by_goal.setdefault(gid, []).append(f"{u.get('title') or ''} {u.get('summary') or ''}")
        for g in pulled:
            upd = " ".join(upd_by_goal.get(g["goal_id"], ()))
            if scope.hit(f"{g['title']} {g['summary']} {g['description']} {upd}") and drop_pulled_goal(app, g):
                n += 1
    return {"projects": n} if n else {}


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("history_loop.recall", "U10-memory", "recover", lambda app, ctx: recall(app), required=False)]
