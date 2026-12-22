# 多 Bot 白名单里的旧命名空间 -> 新工具组（会话协作单元暂缓，原样留着，等它开工时一起收）。
# 旧工具名 -> 新工具名的对照表已删：不兼容旧版本，历史会话里的旧名原样留在库里，只是不再被解析成新名（M56）。
from __future__ import annotations

# 多 Bot 的工具命名空间白名单（bots.tools，web BotsSettings 存的是旧命名空间）-> 新组
LEGACY_NS: dict[str, tuple[str, ...]] = {
    "pam": ("file", "exec", "memory", "skill_search", "connector_search", "context", "nothing_to_do", "tool_search", "todo", "brief", "widget"),
    "user_goal": ("goal", "tracking"),
    "artifact": ("artifact", "widget"),
    "browser": ("browser", "web_search", "web_fetch"),
    "proactive": ("proactivity",),
}


def expand_ns(allow: list[str]) -> set[str]:
    """Bot 白名单里的旧命名空间换成新组（新组名原样保留）。"""
    out: set[str] = set()
    for n in allow:
        out |= set(LEGACY_NS.get(n, (n,)))
    return out
