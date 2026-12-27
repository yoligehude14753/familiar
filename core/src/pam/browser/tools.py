# 主 agent 侧的浏览器工具（逆向 §3.1–3.2）：一个 browser 工具四个动作——browse 派任务（异步回流，主 agent 不能直接操纵 live browser）、
# windows 列窗口和档案、close 关窗口或其中一个 tab、profiles 管命名档案（删除要审批）；target=phone 时窗口开在用户的 Android 手机上。
# observe / act / files 等只在浏览器 agent 的循环里（agent.py PLANNER_TOOLS），不进全局注册表——普通子 agent 也拿不到。
# 工具描述在 prompts/browser/tool_descs.md 的「## browser」一节。用法：register_browser(reg)（tool_assembly.install 调用）
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..jobs import task_steer
from ..base.tool_api import ToolContext
from ..tools import ToolRegistry
from ._reg import Act, alias, register_action
from .manager import DEFAULT_PROFILE, TARGETS, BrowserSteerTarget, get_manager

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.browser.tools")
STR = {"type": "string"}
PROFILE = {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,31}$",
           "description": "档案名（小写字母、数字、- 和 _）。browse：只对 task_id=new 有效，用哪个档案开窗口，省略 = 默认档案 default；profiles：要建或删的档案"}
TASK_ID = {"type": "string", "description": "browse：new = 新窗口，或已有窗口的 task_id（browser-task:<uuid>）接着做；close：要关的窗口"}
TAB = {"type": "string", "description": "browse：只配合已有窗口，在哪个 tab 里做；close：只关这个 tab，省略 = 关整个窗口"}
BROWSE = {
    "task": {"type": "string", "minLength": 1, "description": "新窗口：一个自足的任务（浏览器 agent 看不到这段对话）——要做到什么、已知选择、约束、做到哪一步为止、怎样算成功。"
                                                           "已有窗口：只写变化或下一步。回答它的问题时：写答案。"},
    "task_id": TASK_ID,
    "title": {"type": "string", "description": "新窗口的短标题（卡片上显示）"},
    "tab": TAB,
    "url": {"type": "string", "pattern": "^https?://", "description": "只用用户给的、工具返回的或确知的知名网站地址；不要按商家名拼地址"},
    "files": {"type": "array", "items": {"type": "object", "properties": {"file": {"type": "string", "description": "工作区相对路径"},
                                                                          "purpose": STR}, "required": ["file", "purpose"]}},
    "account_hint": {"type": "string", "description": "要登录的账号（用户说的、或记忆里的邮箱/手机号）。不要写密码"},
    "answer_to": {"type": "string", "pattern": "^question_[0-9a-f]{16}$", "description": "只在回答该窗口的问题时：问题的 question_id"},
    "profile": PROFILE,
    "target": {"type": "string", "enum": list(TARGETS), "description": "只对 task_id=new 有效：cloud = 云浏览器（默认）；phone = 用户 Android 手机上的浏览器"
                                                                       "（不支持上传、下载、存 PDF、拖拽、长按，用户不能远程操作）"},
    "device_id": {"type": "string", "description": "target=phone 时用哪台手机（device.list 的 node_id）；省略 = 最近活跃的在线手机（用户没点名就省略）"},
    "source_message_id": {"type": "string", "description": "已有窗口：这句话来自本轮哪条用户消息（chat 历史里的用户消息 id）。本轮并入多条用户消息、要指明回执记在哪一条时填；只有一条可省略"},
}
CLOSE = {"task_id": TASK_ID, "tab": TAB}
STOP = {"task_id": {"type": "string", "description": "stop：要停下的窗口（browser-task:<uuid>），只能停本会话开的"},
        "source_message_id": {"type": "string", "description": "stop：这句话来自本轮哪条用户消息（chat 历史里的用户消息 id）；只有一条可省略"}}
GIVE_FILES = {"task_id": {"type": "string", "description": "在等文件的窗口（windows 里带 file_chooser 的那个）"},
              "files": {"type": "array", "description": "要交给网页的文件；空数组 = 不传。用户点了选文件卡上的选项时以那次点击带的为准，这里写什么都不算",
                        "items": {"type": "object", "properties": {"kind": {"type": "string", "enum": ["upload", "artifact"]}, "file_id": STR, "artifact_id": STR},
                                  "required": ["kind"]}}}
PROFILES = {"op": {"type": "string", "enum": ["list", "create", "delete"], "description": "list 列出；create 新建空档案；delete 删除（要用户批准）"},
            "profile": PROFILE}


def _desc() -> str:
    """prompts/browser/tool_descs.md 的「## browser」一节；agent.desc 还认不出不带点的标题时用一句兜底，不让注册失败。"""
    from .agent import desc

    try:
        return desc("browser")
    except KeyError:
        log.warning("tool_descs.md 读不到 ## browser，用兜底描述")
        return "在真实浏览器里办事：browse 派浏览器任务，windows 列窗口和档案，close 关窗口或 tab，profiles 管理浏览器档案。"


async def _browse(app: "App", ctx: ToolContext, a: dict):
    if ctx.audience == "delivery":  # 结果交回的隐藏回合：只能让本会话已有的窗口接着做（查到一半步数用完的那种），不能开新窗口
        from .lease import LeaseError

        try:
            e = get_manager(app).entry(a.get("task_id"))
        except (KeyError, ValueError, LeaseError):
            e = None
        if e is None or not _owned(app, ctx, e):
            return {"error": "这一轮只能让本会话已有的浏览器窗口接着做（task_id 用交回结果里的那个）；开新窗口要等他下一次发话，现在把已经查到的和还差的告诉他"}
    return await get_manager(app).browse(ctx, {k: v for k, v in a.items() if k != "action"})


async def _windows(app: "App", ctx: ToolContext, a: dict):
    if a.get("action") == "close":  # 兼容旧 browser.windows(action=close)
        return await _close(app, ctx, a)
    m = get_manager(app)
    out = []
    for s in m.sessions():
        e = m.entries[s["browser_task_id"]]
        tabs: list[dict] = []
        if e.runtime is not None:
            try:
                tabs = await e.runtime.tab_list()
            except Exception as ex:  # noqa: BLE001  读不到 tab（手机掉线等）不影响列表
                log.debug("tab_list %s: %r", e.task.task_id, ex)
        out.append({"task_id": e.task.task_id, "title": e.task.title, "status": s["status"], "display_status": s["display_status"],
                    "target": e.target, "profile": e.profile, **({"device_id": e.device_id} if e.device_id else {}),
                    "active_tab": e.task.active_tab, "tabs": tabs, "control_owner": e.task.control_owner,
                    "running": bool(e.run and not e.run.done()), "session_id": s["session_id"], "updated_at_ms": s["updated_at_ms"],
                    **({"file_chooser": {k: fc[k] for k in ("multiple", "accept", "card")}} if (fc := m.waiting_files(e)) else {})})
    return {"windows": out, "profiles": m.profile_list()}


async def _stop(app: "App", ctx: ToolContext, a: dict):
    """停一件浏览器任务（和 phone.use stop 同形：停了哪件、stopped_by:"model"）；没交出去的话作废。"""
    from .lease import LeaseError

    m = get_manager(app)
    try:
        e = m.entry(a.get("task_id"))
    except (KeyError, ValueError, LeaseError) as ex:
        return {"cancelled": False, "error": str(ex).strip("'\"")}
    if not _owned(app, ctx, e):
        return {"cancelled": False, "code": "not_yours", "error": "这个浏览器窗口是别的会话开的，这里不能停"}
    if not e.task.alive:
        return {"cancelled": False, "task_id": e.task.task_id, "note": f"这件已经结束（{e.task.status}），不用再停"}
    raw_src = str(a.get("source_message_id") or "").strip() or None
    src, src_err = task_steer.resolve_source_message_for_steer(app, ctx, raw_src, what="没有停任何窗口")
    if src_err:
        return {"cancelled": False, **src_err}
    await m.stop(e.task.task_id, by="model")
    task_steer.mark(app, ctx, BrowserSteerTarget(app, e, m), "", task_steer.STOP, task_steer.DELIVERED, source_message_id=src)
    return {"cancelled": True, "task_id": e.task.task_id, "stopped": [e.task.task_id], "stopped_by": "model",
            "note": "已经让这个窗口停下；没交出去的话已作废，结果自动交回"}


async def _close(app: "App", ctx: ToolContext, a: dict):
    from .lease import LeaseError

    m = get_manager(app)
    try:
        e = m.entry(a.get("task_id"))
    except (KeyError, ValueError, LeaseError) as ex:
        return {"error": str(ex).strip("'\"")}
    if not _owned(app, ctx, e):
        return {"error": "这个浏览器窗口是别的会话开的，这里不能关；用户可以在浏览器卡片或云浏览器列表里关掉它"}
    tab = a.get("tab")
    if not tab:
        return await m.end_and_release(e.task.task_id)
    if e.runtime is None:
        return {"error": f"窗口 {e.task.task_id} 当前没有运行中的浏览器，tab 已随窗口关闭；要关整个窗口就不给 tab"}
    from .runtime import ActionRefused

    try:
        r = await e.runtime.tabs_op({"kind": "close", "tab": tab})
    except ActionRefused as ex:
        return {"error": ex.reason, "detail": ex.detail}
    return {"task_id": e.task.task_id, "closed": r.get("closed"), "tabs": r.get("tabs")}


def _owned(app: "App", ctx: ToolContext, e) -> bool:
    """窗口是这个会话（或它派出的子 agent）开的。"""
    from ..chat.sessions import sub_sessions

    return e.parent_session_id == ctx.session_id or e.parent_session_id in sub_sessions(app, ctx.session_id)


async def _give_files(app: "App", ctx: ToolContext, a: dict):
    """把文件交给窗口等着的网页上传框（N11）。点卡和说话是同一条路：点卡那一轮的来源字段带 {browser_task, files}，以它为准，不信模型另填的；
    用户只是说了「用昨天那份报告」就按模型认出的 task_id / files。只认用户本人的输入（外部内容借不到）。"""
    from ..tools import source_ok
    from .lease import LeaseError

    if not source_ok(ctx):
        return {"error": "这一步只能照用户本人的选择做"}
    ref = (ctx.turn.get("input_source") or {}).get("ref") or {}
    clicked = bool(ref.get("browser_task")) and isinstance(ref.get("files"), list)
    tid, files = (ref["browser_task"], ref["files"]) if clicked else (a.get("task_id"), a.get("files") or [])
    m = get_manager(app)
    try:
        e = m.entry(tid)
    except (KeyError, ValueError, LeaseError):
        return {"error": f"没有窗口 {tid}"}
    if not _owned(app, ctx, e):
        return {"error": "这个浏览器窗口是别的会话开的，这里不能操作"}
    try:
        out = await m.deliver_files(tid, files)
    except LeaseError as ex:
        return {"error": ex.code, "detail": str(ex)}
    return {"task_id": tid, "outcome": out.get("outcome"), "count": out.get("count", len(files))}


async def _profiles(app: "App", ctx: ToolContext, a: dict):
    m = get_manager(app)
    op = a.get("op") or "list"
    if op == "list":
        return {"profiles": m.profile_list(), "default": DEFAULT_PROFILE}
    if not a.get("profile"):
        return {"error": f"op={op} 需要 profile（档案名）"}
    return m.profile_create(a["profile"]) if op == "create" else m.profile_delete(a["profile"])


# 主聊天、旁聊、定时任务 worker 能派；普通子 agent 不能（逆向 C3：子 agent 不碰 live browser）。
# 浏览器结果交回时跑的隐藏 handoff 回合是 delivery 受众：能列窗口、关本会话开的窗口（用户常在派任务时就说「看完关掉」）、
# 让本会话已有的窗口接着做（T3 连跑：12306 去程查完步数用完，回程没人接着查，主 agent 说「我再开一趟」却派不了）；不能开新窗口
DISPATCH = frozenset({"chat", "side", "worker"})
ACTIONS = {
    "browse": Act(_browse, BROWSE, ["task_id", "task"],
                  "派一个浏览器任务：task_id=new 开新窗口（可选 profile、target=cloud|phone、device_id），或给已有窗口的 task_id 接着做；结果自动交回。",
                  kw={"audiences": DISPATCH | {"delivery"}}),
    "stop": Act(_stop, STOP, ["task_id"], "停下本会话开的一个浏览器任务（task_id）：任务马上结束，还没交给它的话作废。",
                kw={"audiences": DISPATCH | {"delivery"}}),
    "give_files": Act(_give_files, GIVE_FILES, [], "把文件交给在等文件的窗口的网页上传框（用户点了选文件卡、或说了用哪个文件之后）。",
                      kw={"audiences": DISPATCH}),
    "windows": Act(_windows, {}, [], "列出窗口（task_id、标题、状态、target、档案、当前页、tabs、谁在控制）和浏览器档案。"),
    "close": Act(_close, CLOSE, ["task_id"], "关闭本会话开的窗口（task_id）；给 tab 只关这个 tab。别的会话开的窗口不能关。"),
    "profiles": Act(_profiles, PROFILES, ["op"],
                    "浏览器档案：list / create / delete。命名档案是给同一网站另一个账号用的独立 cookie，只在用户要求时建或删；"
                    "默认档案 default 不能删，正被窗口用的不能删，删除要用户批准。",
                    kw={"approval_fn": lambda app, a: "ask" if a.get("op") == "delete" else "never", "audiences": DISPATCH}),  # S1 的动作级审批
}


def register_browser(reg: ToolRegistry) -> None:
    aud = DISPATCH | {"delivery"}
    register_action(reg, "browser", _desc(), ACTIONS, resident=False, summary="在真实浏览器里办事（派任务、停任务、列窗口、关窗口、管档案）",
                    desc_fn=_desc, audiences=aud)
    alias(reg, "browser.browse", "browser", action="browse")
    # 旧 browser.windows 的 action=list|close 由 _windows 兼容。
    alias(reg, "browser.windows", "browser", action="windows")
