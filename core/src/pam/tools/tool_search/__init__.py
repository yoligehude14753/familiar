# tool_search 工具：加载按需下发的工具组。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...base.tool_api import Action, action_tool
from .. import ToolRegistry
from .._schema import STR, STRS

if TYPE_CHECKING:
    pass


async def _tool_search_load(app, ctx, a):
    """加载懒加载组（D5）：校验组存在、对本会话可用，记进 kv，下一步起随 schema 下发。旧命名空间（user_goal、pam…）换成新组。"""
    from ..aliases import LEGACY_NS

    raw = a.get("groups") or ([a["group"]] if a.get("group") else [])
    if isinstance(raw, str):
        raw = [raw]
    reg = app.tools
    # 核心层工具（每步只带短说明的，tools.briefs）：要的是它的完整用法，放在这次结果里返回，不改工具定义（前缀缓存不断）
    guides: dict[str, str] = {}
    pol = reg.loading_policy(ctx.audience)
    if ctx.audience in pol["brief_audiences"] | pol["howto_audiences"]:
        from .. import briefs, howtos

        # 只带短说明的受众按 briefs 认；带完整说明的受众（投递回合）只认常驻而且有「聊天里怎么用」的，系统提示指到这里时拿得到
        names = set(briefs()) if ctx.audience in pol["brief_audiences"] else set(howtos())
        core = {t.name: t for t in reg._usable(ctx.audience, ctx.depth, app, ctx) if t.name in names and (t.name in briefs() or reg.is_resident(t, pol))}
        for g in list(raw):
            t = core.get(str(g).strip().replace("__", "."))
            if t is not None:
                guides[t.name] = reg.guide(t, ctx.audience, ctx.depth, app, ctx)
                raw = [x for x in raw if x != g]
        if guides and not raw:
            return {"guide": guides, "note": "这是完整用法，照着用；这些工具一直能直接调，不用再加载。"}
    want: list[str] = []
    for g in raw:
        g = str(g).strip().lower()
        for x in LEGACY_NS.get(g, (g,)):
            if x and x not in want:
                want.append(x)
    if not want:
        return {"error": "缺少参数 groups（要加载的组名，见本工具说明里的列表）"}
    usable = {x["group"] for x in reg.deferred_index(ctx.audience, ctx.depth, app, ctx)}
    available = reg._usable(ctx.audience, ctx.depth, app, ctx)
    usable_groups = {t.group for t in available}
    have = reg.loaded(app, ctx.session_id)
    resident = {t.group for t in available if reg.is_resident(t, pol)}
    known = set(reg.groups())
    ok, already, bad = [], [], {}
    for g in want:
        if g in usable:
            ok.append(g)
        elif g in usable_groups and (g in have or g in resident):
            already.append(g)
        else:
            bad[g] = "这个会话里用不了（受众或模块开关）" if g in known else "没有这个组"
    if not ok and not already:
        return {"error": "；".join(f"{g}：{why}" for g, why in bad.items()), **({"guide": guides} if guides else {})}
    reg.load_groups(app, ctx.session_id, ok)

    def acts(g: str) -> list[str]:
        out = []
        for t in available:
            if t.group != g:
                continue
            out += [f"{t.name}.{n}" for n in reg.actions_for(t, ctx.audience, ctx.depth, app, ctx)] if t.actions else [t.name]
        return out[:30]

    return {"loaded": {g: acts(g) for g in ok}, **({"guide": guides} if guides else {}), **({"already_available": already} if already else {}), **({"failed": bad} if bad else {}),
            "note": "这些工具从下一步起可用，本会话之后一直带着。" if ok else "要的组已经能用了，直接调。"}


def register(reg: ToolRegistry) -> None:
    T = reg.register
    # T3 tool_search
    T(action_tool("tool_search", "有的工具组没随每步下发，只在下面列了组名和一句话。要用时先 load 整组（groups 给组名），加载后本会话一直可用。", {
        "load": Action(_tool_search_load, {"groups": STRS, "group": STR}, [], "加载一个或几个组（groups 数组，或 group 一个），返回每组的动作"),
    }, resident=True, no_consequence=True, approval="never"))
