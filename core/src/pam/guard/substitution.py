# 替换任务闸（执行前的代码闸，和 guard/lan_guard、tasking/bg_guard 同一层）：一件事因为「能力不在」没做成之后，
# 这一轮里模型想换另一个工具把「同一件事」做掉——必须由用户选定，不能替用户换。
#
# 为什么要有这道闸（R4 现场）：calendar.use 因为 accounts 没开放（module_hidden）返回「未知工具」，模型手上没有任何结构说明
# 这是「功能没开放」，于是自己解释成「你还没配置 CalDAV」，再把这件事静默换成一个每天提醒的 cron —— 代码不拦、核对判一致、提示词还教它换。
# 提示词与核对都只能事后纠正措辞；真正要拦住的是「不执行」，所以闸放在执行前，返回的是结构（blocked + 两条备选），不是一句劝告。
#
# 语义边界（写死，别让它误伤正常协作）：
#   · 只在缺口 kind ∈ BLOCKING 时登记和拦截：module_hidden / audience_denied / unavailable。
#     failed / not_found / unknown_tool 这类本来就该换办法重试，不拦。
#   · 同一组（group_of）里的重试、换参数不拦：那是同一条能力线上的正常重试。
#   · 只读替代不拦（honest.acting 为假）：file.read 失败改用 exec 读同一个文件是合法的。
#   · 用户这一轮之后明确说了「换成别的也行」（会话循环调 chosen() / 置 ctx.turn["rechoice"]）就放行。
#   · 命中时不执行、不出审批卡：结果带 blocked / not_run / because（原来那条缺口）/ options（两条备选）。
#   · 宁可误拦（让用户选一句），不要漏拦（静默替换）。
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..base import toolfail
from ..base.tool_api import group_of
from ..base.toolfail import Kind

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import Tool, ToolContext

GAP_KEY = "capability_gaps"  # 本轮状态（ctx.turn）：随回合走，不跨轮
CHOICE_KEY = "rechoice"  # 用户这一轮之后又明确说了可以换（会话循环在用户消息落地时置位）
BLOCKING = frozenset({Kind.MODULE_HIDDEN, Kind.AUDIENCE_DENIED, Kind.UNAVAILABLE})  # 只有这三种会触发替换闸
HINT_KEY = "blocks/runtime/tool_unavailable"


@dataclass(frozen=True)
class Gap:
    """一条能力缺口：哪个工具、因为什么、哪个功能 / 哪些会话、用户这一侧要做什么。"""

    tool: str
    kind: str
    group: str
    subject: str = ""
    user_action: str = toolfail.NONE
    module: str = ""
    detail: str = ""
    step: int = 0

    def key(self) -> str:
        return f"{self.group}|{self.subject or self.tool}"

    def as_dict(self) -> dict:
        return {"tool": self.tool, "kind": self.kind, "group": self.group, "subject": self.subject,
                "user_action": self.user_action, "module": self.module, "detail": self.detail, "step": self.step,
                "key": self.key()}

    def fail(self) -> toolfail.Fail:
        return toolfail.make(self.kind, tool=self.tool, subject=self.subject, module=self.module, detail=self.detail)


def note(ctx: ToolContext, cname: str, result: Any, step: int = 0) -> Gap | None:
    """工具返回能力类失败（module_hidden / audience_denied / unavailable）时登记到本轮：同一能力线只留最早一条。"""
    f = toolfail.normalize(cname, result)
    if f.kind not in BLOCKING or not isinstance(getattr(ctx, "turn", None), dict):
        return None
    g = Gap(tool=f.tool or cname, kind=str(f.kind), group=group_of(f.tool or cname), subject=f.subject,
            user_action=f.user_action, module=f.module, detail=f.detail, step=int(step or 0))
    rows = [r for r in (ctx.turn.get(GAP_KEY) or []) if isinstance(r, dict) and r.get("key") != g.key()]
    ctx.turn[GAP_KEY] = [*rows, g.as_dict()]
    return g


def gaps(ctx: ToolContext) -> list[Gap]:
    """本轮已登记的能力缺口（坏的、旧的条目丢掉，不抛异常）。"""
    out: list[Gap] = []
    for r in (getattr(ctx, "turn", None) or {}).get(GAP_KEY) or []:
        if not isinstance(r, dict) or not r.get("tool"):
            continue
        out.append(Gap(tool=str(r.get("tool") or ""), kind=str(r.get("kind") or ""), group=str(r.get("group") or group_of(str(r.get("tool") or ""))),
                       subject=str(r.get("subject") or ""), user_action=str(r.get("user_action") or toolfail.TELL_USER),
                       module=str(r.get("module") or ""), detail=str(r.get("detail") or ""), step=int(r.get("step") or 0)))
    return out


def reset(ctx: ToolContext) -> None:
    """这一轮的能力缺口清掉（用户说了新话 / 明确选了替代方案之后由会话循环调）。"""
    if isinstance(getattr(ctx, "turn", None), dict):
        ctx.turn.pop(GAP_KEY, None)


def chosen(ctx: ToolContext, how: str = "") -> None:
    """用户选定了一个替代做法（或明确说「换成别的也行」）：清缺口并记下来，这一轮的后面的调用不再拦。"""
    reset(ctx)
    if isinstance(getattr(ctx, "turn", None), dict):
        ctx.turn[CHOICE_KEY] = how or "user"


def blocked(gap: Gap, *, tool: str = "") -> dict:
    """替换被拦下的结果：不执行（not_run）、说清原来那条为什么没做成、给两条备选、等用户选。"""
    cname = tool or gap.tool
    f = toolfail.make(Kind.DENIED, tool=cname, subject=gap.subject, module=gap.module,
                      detail=f"前一步「{gap.tool}」因为 {gap.kind} 没做成；这一步换「{cname}」做同一件事，得先由用户选定"
                             "替代做法，不能替他换")
    out = toolfail.result(f, hint=_hint("needs_user_choice", tool=cname, gap=gap.tool, kind=gap.kind, subject=gap.subject))
    out.update({"blocked": True, "not_run": True, "because": gap.as_dict(), "options": toolfail.options(gap.fail())})
    return out


def check(app: "App", tool: "Tool | None", args: dict, ctx: ToolContext, cname: str, *, acting: bool | None = None) -> dict | None:
    """执行前的判定：本轮已有能力缺口，而这次调用是「另一个工具做同一件事」→ 返回拦下的结果；放行返回 None。"""
    gs = gaps(ctx)
    if not gs or ctx.turn.get(CHOICE_KEY) or ctx.turn.get("substitution_ok"):
        return None
    # 纯读设置（只有 action，没有要改的键）不是「换一个工具把同一件事做掉」：设置类工具的读/写共用同一个 action，
    # 不能因为 action 名字一样就把「读一下当前值」当成替换。写设置仍带 params，照常过闸。
    if set((args or {}).keys()) <= {"action"} and str(cname).split(".")[0] in ("proactivity", "permissions"):
        return None
    group = group_of(cname or (tool.name if tool is not None else ""))
    if any(g.group == group for g in gs):  # 同一条能力线上的重试 / 换参数：不算替换
        return None
    if acting is None:
        if tool is None:
            return None
        from ..turn import honest

        acting = honest.acting(app.tools, cname, args)
    if not acting:  # 只读替代不拦
        return None
    return blocked(next(g for g in gs if g.group != group), tool=cname)


def _hint(seg: str, **kw: Any) -> str:
    """blocks/runtime/tool_unavailable.md 的分段（给模型的说明；人话在 toolfail.guidance）。读不到就空，不阻断执行。"""
    from .. import prompts
    from ..chat.persona import segments

    try:
        return prompts.fill(segments(HINT_KEY).get(seg, ""), {k: str(v) for k, v in kw.items()}).strip()
    except (OSError, KeyError, ValueError):
        return ""
