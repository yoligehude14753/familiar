# 「交办的事」（T-021，docs/design/delegated.md）：一个会话派出去、还在做的事——子任务、后台命令、工作流、浏览器任务、手机任务，
# 每样一行（种类、标题、开始时刻、状态、点开只读看过程用的 id），各自能单停。用户点停止（Agent.cancel how=user）时，这一轮里用户本人触发的
# 手机任务、浏览器任务一起停（stop_with_turn）；定时 / 主动消息发起的、子任务、后台命令、工作流不连带，停止汇报说一句「后台还有 n 件在做」。
# 删除对话时由 Agent.stop_and_wait 调 stop_all 全部停掉。
# 用法：items(app, sid) → 列表（chat.delegated）；count(app, sid)（agent.status.background）；await stop(app, kind, key)（runs.stop）；stop_all(app, sid)；
# stop_with_turn(app, sid)（用户点停止时连带停手机 / 浏览器）；kind_titles(app, sid)（停止汇报逐件写标题）
from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any

from ..base.timeconv import ms
from ..base.toolresult import failed
from . import task_steer
from .run_center import LIVE_BROWSER

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.delegated")

KINDS = ("subagent", "command", "workflow", "browser", "phone")


# 后台命令落到 Mac、Mac 连接断了：先当它在重连，这么久还没连回来，任务条就不再算这一件。
# 命令本身不动（Core 还留着它等 Mac 连回来补交结果，最长 BG_MAX_S；exec.list / 运行中心仍看得到），连回来了条目自己回来。
# 否则 Mac 睡了 / 退出后，底栏会一直写「1 件事在后台做 · 已做 20 分钟」（2026-11-16 V3）。
OFFLINE_SHOW_S = 90

_ABS_PATH = re.compile(r"(?<![\w.:/-])(?:~|[A-Za-z]:)?[/\\](?:[^\s'\"/\\|;&<>()]+[/\\])+[^\s'\"/\\|;&<>()]*")


def command_title(command: str) -> str:
    """任务条 / 运行中心里一行的标题：命令第一行，绝对路径（/Users/xx/…、~/…、C:\\…）只留最后一段，不把用户的目录结构亮在界面上；/dev/null 这类原样。"""
    def short(m: "re.Match[str]") -> str:
        path = m.group(0)
        if path.startswith("/dev/"):
            return path
        parts = [x for x in re.split(r"[/\\]", path) if x and x != "~" and not re.fullmatch(r"[A-Za-z]:", x)]
        return parts[-1] if parts else "…"
    lines = command.strip().splitlines()
    return _ABS_PATH.sub(short, lines[0]).strip()[:80] if lines else ""


def _row(kind: str, key: str, title: str, started_at: float | None, state: str = "running", **view: Any) -> dict:
    """state：running 在做 / queued 排着 / stopping 正在停止 / needs_user 等你 / paused 已暂停。"""
    return {"kind": kind, "key": key, "title": title, "started_at": ms(started_at), "state": state, "view": {k: v for k, v in view.items() if v}}


# 手机代操这类高层执行体由装配时登记进来（layer_wiring）；这里只认「列出 / 标记已停 / 按编号停」四件事，不认识它们的状态词和标题。
# src 提供：items(app, sid) -> list[dict]（用 row() 造行）、started_by_user(app, key) -> bool、mark_stopped(app, key, by)、async stop(app, key, why) -> dict（没有这件抛 KeyError）。
_sources: dict[str, Any] = {}
_views: dict[str, Any] = {}


def register_source(name: str, src: Any) -> None:
    """登记一类派出去的执行体（name = 行的 kind；同名重复登记覆盖；没登记时按「没有这类」处理）。"""
    _sources[name] = src


def reset_sources() -> None:
    _sources.clear()


def register_view(name: str, fn: Any) -> None:
    """登记一类交办事项的只读过程查看（fn(app, key) -> dict | None；同名覆盖）。"""
    _views[name] = fn


def reset_views() -> None:
    _views.clear()


def registered_kinds() -> tuple[str, ...]:
    """当前认得的全部交办种类：内置几种 + 装配时登记过的执行体（不另抄一份枚举）。"""
    return tuple(dict.fromkeys((*KINDS, *_sources)))


def supports_view(kind: str) -> bool:
    """这一种交办事项有没有登记只读过程查看。"""
    src = _sources.get(kind)
    return callable(getattr(src, "view", None)) or kind in _views


def view(app: "App", kind: str, key: str) -> dict | None:
    """只读查看一件派出去的事做到哪了（没有这类 / 没有这件返回 None）。"""
    src = _sources.get(kind)
    fn = getattr(src, "view", None) if src is not None else None
    if not callable(fn):
        fn = _views.get(kind)
    if not callable(fn):
        return None
    return fn(app, key)


def row(kind: str, key: str, title: str, started_at: float | None, state: str = "running", **view: Any) -> dict:
    return _row(kind, key, title, started_at, state, **view)


def _browser_entries(app: "App", sid: str) -> list:
    mgr = getattr(app, "_browser_manager", None)
    return [e for e in list((mgr.entries if mgr else {}).values()) if e.parent_session_id == sid and e.task.status in LIVE_BROWSER and not e.dismissed]


def _steer_targets(app: "App", sid: str) -> dict[tuple[str, str], object]:
    try:
        return {(t.kind, t.id): t for t in task_steer.targets(app, sid)}
    except Exception:  # 任务能力读不出来不挡交办列表
        log.exception("delegated 读取可补充任务失败 %s", sid)
        return {}


def _subagent_device(app: "App", aid: str) -> str | None:
    try:
        row = app.db.one("SELECT session_id FROM subagents WHERE agent_id=?", (aid,))
        if not row:
            return None
        ctx = app.session_store.session(row["session_id"]).get("context") or {}
        dispatch = ctx.get("agent_worker_dispatch") if isinstance(ctx, dict) else None
        node = dispatch.get("target_node_id") if isinstance(dispatch, dict) else None
        return str(node) if node else None
    except Exception:  # noqa: BLE001
        return None


def _phone_device(app: "App", src: Any, key: str) -> str | None:
    fn = getattr(src, "device_id", None)
    if callable(fn):
        try:
            return fn(app, key)
        except Exception:  # noqa: BLE001
            return None
    return None


def _device_of(app: "App", row: dict, target: Any, browser_entries: dict, cmd_devices: dict, phone_src: Any) -> str | None:
    kind, key = row["kind"], row["key"]
    if kind == "browser":
        e = browser_entries.get(key)
        dev = getattr(e, "device_id", None) if e is not None else None
        if not dev and target is not None:
            dev = getattr(getattr(target, "entry", None), "device_id", None)
        return dev or None
    if kind == "phone":
        dev = _phone_device(app, phone_src, key)
        if not dev and target is not None:
            dev = getattr(getattr(target, "run", None), "node_id", None)
        return dev or None
    if kind == "subagent":
        return _subagent_device(app, key)
    if kind == "command":
        return cmd_devices.get(key)
    return None


def _enrich(app: "App", rows: list[dict], sid: str) -> list[dict]:
    """把「真实任务能力」附到每一行：可补充 / 进展 / 正在问用户 / 设备 id。不认识的种类保底给空值，旧字段原样保留。"""
    steerable = _steer_targets(app, sid)
    browser_entries = {e.task.task_id: e for e in _browser_entries(app, sid)}
    procs = getattr(app, "procs", None)
    cmd_devices = {c["proc_id"]: c.get("device_id") for c in (procs.running() if procs else [])}
    phone_src = _sources.get("phone")
    out = []
    for r in rows:
        t = steerable.get((r["kind"], r["key"]))
        progress = ""
        asking = None
        if t is not None:
            try:
                progress = str(t.progress() or "")
            except Exception:  # noqa: BLE001
                progress = ""
            try:
                q = t.asking()
                if isinstance(q, dict):
                    asking = {"ask_id": str(q.get("ask_id") or ""), "question": str(q.get("question") or ""),
                              "options": [str(x) for x in (q.get("options") or [])]}
            except Exception:  # noqa: BLE001
                asking = None
        elif r["kind"] == "browser":
            e = browser_entries.get(r["key"])
            progress = str(e.task.status) if e is not None else ""
        elif r["kind"] == "subagent":
            progress = r["state"]
        dev = _device_of(app, r, t, browser_entries, cmd_devices, phone_src)
        out.append({**r, "steerable": t is not None, "progress": progress, "asking": asking,
                    "device_id": str(dev) if dev else None})
    return out


def items(app: "App", sid: str, phone: bool = True) -> list[dict]:
    """这个会话派出去、此刻还在做的事，按开始先后；每行带真实能力（steerable / progress / asking / device_id）。"""
    out: list[dict] = []
    live = _browser_entries(app, sid)
    browser_aids = {e.agent_id for e in live if e.agent_id}  # 刚喊停、收尾还没完的浏览器任务，它在 subagents 表里那一行也不单列
    browsers = [e for e in live if not e.task.stopped_by]
    subs = getattr(app, "subagents", None)
    waiting = {aid for aid, _ in subs.waiting.get(sid, ())} if subs else set()
    for r in subs.in_flight(sid) if subs else []:
        if r["agent_id"] in browser_aids or (r["title"] or "").startswith("浏览器任务 · "):
            continue  # 浏览器任务也记在 subagents 表里：按浏览器那一行列
        row = app.db.one("SELECT session_id, created_at FROM subagents WHERE agent_id=?", (r["agent_id"],))
        position = subs.position(r["agent_id"], sid)
        item = _row("subagent", r["agent_id"], (r["title"] or r["task"] or "").strip()[:80], row["created_at"] if row else None,
                    "queued" if r["agent_id"] in waiting else "running", session_id=row["session_id"] if row else None)
        if position:
            item["position"] = position
        out.append(item)
    procs = getattr(app, "procs", None)
    for c in (procs.running() if procs else []):
        if c["session_id"] != sid:
            continue
        if c.get("offline_s", 0) >= OFFLINE_SHOW_S:
            continue  # Mac 已经断开好一阵：等它连回来补交，不在任务条上算「在做」
        title = app.redactor.redact(command_title(c["command"]))
        state = "needs_user" if c["confirming"] and c["status"] == "running" else c["status"]
        out.append(_row("command", c["proc_id"], title, c["started_at"], state, proc_id=c["proc_id"]))
    for w in app.db.all("SELECT run_id, name, status, created_at, started_at FROM wf_runs WHERE session_id=? AND status IN ('queued','running','paused') ORDER BY created_at",
                        (sid,)):
        out.append(_row("workflow", w["run_id"], w["name"], w["started_at"] or w["created_at"], w["status"],
                        run_id=w["run_id"]))
    for e in browsers:
        st = e.task.status
        out.append(_row("browser", e.task.task_id, e.task.title, e.task.created_at,
                        "queued" if st == "queued" else "needs_user" if st in ("awaiting_user_input", "needs_user") else "paused" if st == "user_controlled" else "running",
                        task_id=e.task.task_id))
    for name, src in list(_sources.items()):
        if name == "phone" and not phone:
            continue
        out.extend(src.items(app, sid))
    return _enrich(app, sorted(out, key=lambda x: x["started_at"] or 0), sid)


def count(app: "App", sid: str) -> int:
    try:
        return len(items(app, sid))
    except Exception:  # 数不出来不挡状态推送
        log.exception("delegated.count %s", sid)
        return 0


def kind_titles(app: "App", sid: str, kinds: tuple[str, ...] = ("phone", "browser")) -> list[tuple[str, str]]:
    """这个会话里此刻还在做的、指定种类的交办，按开始先后 [(种类, 标题)]；刚被连带停掉的（stopped_by 已记）不在里面。"""
    return [(r["kind"], r["title"]) for r in items(app, sid) if r["kind"] in kinds]


def _started_by_user(app: "App", kind: str, key: str) -> bool:
    """这件手机 / 浏览器任务是不是用户本人触发的（派出时记在任务记录上的发起来源，不看标题和文字）。"""
    from ..base.input_source import USER

    src = _sources.get(kind)
    if src is not None:
        return bool(src.started_by_user(app, key))
    mgr = getattr(app, "_browser_manager", None)
    e = (mgr.entries if mgr else {}).get(key)
    return e is not None and e.task.started_by == USER


def started_by(ctx: Any) -> str:
    """派出手机 / 浏览器任务时记发起来源：这一轮是用户本人触发的（tools.source_ok：打字、点卡）记 user，其余（定时、主动消息、交回、子任务）记 outside。"""
    from ..tools import source_ok
    from ..base.input_source import USER
    from ..chat.user_input import OUTSIDE

    try:
        return USER if source_ok(ctx) else OUTSIDE
    except Exception:  # noqa: BLE001  判不出来按外部发起算（不连带停，比误停定时任务安全）
        return OUTSIDE


def stop_with_turn(app: "App", sid: str, why: str = "用户停止") -> list[dict]:
    """用户点停止：这个会话里用户本人触发的手机任务、浏览器任务一起停；定时 / 主动消息发起的、别的种类不动。
    当场记下「谁停的」（手机 Run / 浏览器 BrowserTask 的 stopped_by），任务条和停止汇报立刻不再把它们算「在做」；真正的停法排到事件循环里。
    返回 [{kind, key, title}]（停止汇报逐件写）。"""
    rows = [r for r in items(app, sid) if r["kind"] in ("phone", "browser") and _started_by_user(app, r["kind"], r["key"])]
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    out: list[dict] = []
    for r in rows:
        src = _sources.get(r["kind"])
        if src is not None:
            src.mark_stopped(app, r["key"], "user")
        else:
            app._browser_manager.entries[r["key"]].task.stopped_by = "user"
        out.append({"kind": r["kind"], "key": r["key"], "title": r["title"]})
        if loop is not None:
            t = loop.create_task(stop(app, r["kind"], r["key"], why))
            _BG.add(t)
            t.add_done_callback(_BG.discard)
    return out


async def stop(app: "App", kind: str, key: str, why: str = "用户停止") -> dict:
    """停一件派出去的事（不分会话，运行中心那一行同样走这里）；返回 {status}。没有这件抛 KeyError。"""
    if kind == "command":
        r = app.procs.stop(key)
        if failed(r):
            raise KeyError(key)
        return {"status": r["status"]}
    if kind == "subagent":
        row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (key,))
        if not row:
            raise KeyError(key)
        if row["status"] == "running":
            e = _browser_of(app, key)
            if e is not None:  # 浏览器任务的那一行：按浏览器任务停（窗口收回、卡片写已停止）
                await app._browser_manager.stop(e.task.task_id)
            else:
                app.subagents._cancel(row, why)
        return {"status": "cancelled"}
    if kind == "browser":
        mgr = getattr(app, "_browser_manager", None)
        if mgr is None or key not in mgr.entries:
            raise KeyError(key)
        await mgr.stop(key)
        return {"status": "cancelled"}
    if kind == "workflow":
        r = app.workflows.stop(key, why)
        return {"status": r.get("status") or "cancelled"}
    src = _sources.get(kind)
    if src is not None:
        return await src.stop(app, key, why)
    raise ValueError(kind)


def _browser_of(app: "App", aid: str):
    mgr = getattr(app, "_browser_manager", None)
    return next((e for e in (mgr.entries.values() if mgr else ()) if e.agent_id == aid), None)


def stop_all(app: "App", sid: str, why: str = "用户停止", phone: bool = True) -> int:
    """这个会话派出去的全部停掉（删除 / 归档对话、定时任务「停止这一次」）；异步的停法排到事件循环里，返回件数。
    phone=False：手机任务由调用方按自己的说法停（stop_and_wait 接着调 phone_use.user_stopped）。"""
    rows = items(app, sid, phone)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    for r in rows:
        if r["kind"] in ("command", "workflow") or (r["kind"] == "subagent"):
            try:
                if r["kind"] == "command":
                    app.procs.stop(r["key"])
                elif r["kind"] == "workflow":
                    app.workflows.stop(r["key"], why)
                else:
                    row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (r["key"],))
                    if row and row["status"] == "running":
                        app.subagents._cancel(row, why)
            except Exception:
                log.exception("delegated.stop_all %s %s", r["kind"], r["key"])
        elif loop is not None:
            t = loop.create_task(stop(app, r["kind"], r["key"], why))
            _BG.add(t)
            t.add_done_callback(_BG.discard)
    return len(rows)


_BG: set[asyncio.Task] = set()
