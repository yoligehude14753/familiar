# 回复相关工具：选项卡、保持沉默、待办、任务理解。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...base import design, locale as i18n
from ...turn.option_shape import shape as shape_options
from ...base.tool_api import Action, Tool, action_tool
from .. import ToolRegistry
from .._schema import STR, S

if TYPE_CHECKING:
    pass


TODO_STATUS = ("pending", "in_progress", "blocked", "completed", "cancelled")


OPEN_TODO = ("pending", "in_progress")  # 能推进的项；blocked 不算（全都卡住时允许没有 in_progress）

# ctx.turn 上的通用标记：这一轮已经把成品（卡片 / 网页 / 文件卡）交出去了。
# 键名的唯一口径在 `tools/annual_report.DELIVERABLE_DELIVERED`（那里打标记），这里**只对字符串值、不 import**：
# 出选项是回复层的事，不该为了读一个标记就把年报模块拉进 import 期，也不该留一条「年报专用 if」——
# 判据是「交没交成品」，别的产物类工具打同一个键就自动生效。
DELIVERABLE_DELIVERED = "deliverable_delivered"


async def create_options(app, ctx, a):
    """一键选项卡（policies/tools.toml [options]）：只管个数 / 长度 / 去重，和选项补全（option_agent.clean）是同一份（option_shape.shape）；
    违规返回 error 让模型改了重试。选项文字全是模型写的：不认「不用 / 算了」这类词，也没有「只收起」的标记——点了哪个就是他说了哪句。

    唯一的前置拒绝：这一轮**已经把成品（卡片 / 网页）交给他了**（ctx.turn 上的 `deliverable_delivered`）。成品本身就是答案，
    不再摆一排「换成杂志视角 / 导出 Word / 先不用」（用户 12-17）。拒绝是不建卡——库里不会有 option 记录，端上也就画不出那一排。"""
    if ctx.turn.get(DELIVERABLE_DELIVERED):
        return {"error": "这一轮已经把成品（卡片 / 网页）交给他了：不再出选项，直接收尾——结果就是那张卡。"}
    pol = design.policy("tools")
    delivery = ctx.audience == "delivery"  # 主动投递：至少两项（只有一项等于没得选）
    lo = int(pol.get("options.min_options_delivery" if delivery else "options.min_options_chat", 2 if delivery else 1))
    hi = int(pol.get("options.max_options", 4))
    en = i18n.effective(app) == "en"  # 英文渠道单独一个上限：20 个字符只够三四个词
    cap = int(pol.get("options.max_option_chars_en", 40) if en else pol.get("options.max_option_chars", 20))
    opts, err = shape_options(a.get("options") or [], cap=cap, hi=hi, lo=lo, strict=True, unit="字符" if en else "字")
    if err or not opts:
        return {"error": err or f"需要 {max(1, lo)}–{hi} 个选项"}
    # 同一轮第二组只报错、不删卡（cards-widgets W02）：有 t0 按库查本轮；没有 t0 的路径（回合外直接调工具）按本 ctx 记的查
    t0 = ctx.turn.get("t0")
    if ctx.turn.get("option_made") or (t0 is not None and app.db.one(
            "SELECT 1 AS x FROM presentations WHERE session_id=? AND kind='option' AND created_at>=? LIMIT 1", (ctx.session_id, t0))):
        return {"error": "这一轮已经有一组选项了，一条回复只放一组"}
    r = app.presentations.create("option", {"prompt": a.get("prompt", ""), "options": opts}, ctx.session_id)
    ctx.turn["option_made"] = r["presentation_id"]
    return r


def _may_stay_silent(app, ctx) -> bool:
    """手动「立即运行」和一次性（runonce）任务的 worker 回合不能静默：用户刚点了按钮 / 只约了这一次，要看到结果
    （冒烟 444565：首次手动运行记了 nothing_to_do；安卓冒烟 450226：「两分钟后提醒我」到点记了 nothing_to_do，提醒没发出来）。"""
    if ctx.audience != "worker":
        return True
    c = app.session_store.session(ctx.session_id).get("context") or {}
    return c.get("trigger") != "manual" and not c.get("once")


async def _nothing_to_do(app, ctx, a):
    if ctx.audience == "worker" and not design.policy("goals").get("tasks.worker_can_stay_silent", True):
        return {"error": "这个任务每次都要发结果，把这次查到的情况写给用户"}
    ctx.turn["terminal"] = "nothing_to_do"
    ctx.turn["reason"] = a.get("reason", "")
    return {"ok": True, "note": "本轮不发消息"}


async def _todo_write(app, ctx, a):
    items = []
    for it in a.get("items") or []:
        if isinstance(it, str):
            it = {"text": it}
        st = it.get("status") or "pending"
        if st not in TODO_STATUS:
            return {"error": f"status 必须是 {TODO_STATUS}"}
        if (it.get("text") or "").strip():
            items.append({"text": it["text"].strip(), "status": st})
    cap = design.policy("goals").get("todo.max_items", 25)
    if len(items) > cap:
        return {"error": f"最多 {cap} 项，把相关的小步并成一项再写"}
    open_ = [i for i in items if i["status"] in OPEN_TODO]
    if open_ and sum(1 for i in items if i["status"] == "in_progress") != 1:
        return {"error": "有 pending 或 in_progress 项时恰好一项 in_progress（推进不了的标 blocked）"}
    app.session_store.todos_replace(ctx.session_id, items)
    return {"items": len(items), "open": len(open_), "blocked": sum(1 for i in items if i["status"] == "blocked")}


async def _brief_write(app, ctx, a):
    try:
        b = app.briefs.write(ctx.session_id, a, input_id=ctx.turn.get("input_id"))
    except ValueError as e:
        return {"error": str(e)}
    return {"ok": True, "revision": b["revision"], "status": b["status"],
            "note": "已显示给他；不用等他确认，接着做" if b["status"] == "active" else "已收起"}


def register(reg: ToolRegistry) -> None:
    T = reg.register
    # T4 todo
    T(action_tool("todo", "当前会话的待办清单。", {
        "write": Action(_todo_write, {"items": {"type": "array", "items": S({"text": STR, "status": {"type": "string", "enum": list(TODO_STATUS)}}, ["text", "status"])}}, ["items"],
                        desc_fn=lambda: f"整份替换当前会话的清单（最多 {design.policy('goals').get('todo.max_items', 25)} 项）。有 pending 或 in_progress 项时恰好一项 in_progress；"
                                        "没有新输入或结果就推进不了的标 blocked；回合结束前去掉已完成和已取消的项，全部做完发空清单。"),
    }, resident=True, audiences=frozenset({"chat", "side", "subagent", "delivery"}), no_consequence=True, approval="never"))
    # 任务理解（docs/design/intent.md）
    BLIST = {"type": "array", "items": STR}
    T(action_tool("brief", "这件事你理解成了什么：目的、交付物、怎么算做完、约束、替他定的默认值。会显示在他的输入框上方，可以改。", {
        "write": Action(_brief_write, {"kind": {"type": "string", "enum": ["dev", "research", "create", "ops", "other"]}, "goal": STR,
                                       "deliverables": BLIST, "acceptance": BLIST, "constraints": BLIST,
                                       "assumptions": {"type": "array", "items": S({"item": STR, "default": STR}, ["item", "default"])},
                                       "question": STR, "status": {"type": "string", "enum": ["active", "done"]}}, ["goal"],
                        "整份替换这个会话的任务理解，写完接着干，不等他回。question 最多一个，只在没有合理默认、猜错整份白做时写；交付并核对过验收后 status=done"),
    }, resident=True, audiences=frozenset({"chat", "side"}), approval="never"))
    # T5 nothing_to_do / context
    T(Tool("nothing_to_do", "这次没有要告诉用户的新东西时调用（主动投递回合、定时任务的检查没有变化），写清查了什么、为什么不发。调用后本轮结束，不发消息。",
           S({"reason": STR}), _nothing_to_do, audiences=frozenset({"delivery", "worker"}), terminal=True, resident=True,
           available=_may_stay_silent, no_consequence=True, approval="never"))
