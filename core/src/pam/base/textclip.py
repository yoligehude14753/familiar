# 思考显示和工具参数预览的截短；工具结果正文不在这里裁剪。
# 读取分页和执行器共用 tools policy 上限。
# 用法：clip_middle(text, head, tail, lang) / preview_args_clipped(args) / tool_result_limits()
from __future__ import annotations

from typing import Any

from . import design

PREVIEW_CHARS = 400  # 工具事件里单个字符串参数最多这么长
PREVIEW_ITEMS = 20  # 工具事件里一个列表参数最多这么多项
DEFAULT_RESULT_MAX_LINES = 2000  # 出处：pi-coding-agent tools/truncate.js DEFAULT_MAX_LINES（MIT）；policy 读不到时的默认值
DEFAULT_RESULT_MAX_BYTES = 51200  # 出处：同上 DEFAULT_MAX_BYTES = 50KB


def tool_result_limits() -> dict[str, int]:
    """单条工具结果的上限（policies/tools.toml 顶层 result_max_lines / result_max_bytes）；行数用于读取分页，字节数用于最终工具正文。"""
    policy = design.policy("tools")
    return {"max_lines": max(1, int(policy.get("result_max_lines", DEFAULT_RESULT_MAX_LINES))),
            "max_bytes": max(1, int(policy.get("result_max_bytes", DEFAULT_RESULT_MAX_BYTES)))}


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def utf8_head(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节取开头最多 max_bytes，不切断多字节字符（切口落在字符中间就整个字符不要）。"""
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", "ignore")


# 出处：nanoMuse nanomuse/schema.py `ToolResult.for_model`（GPL-3.0-or-later，commit f86708a）
def clip_middle(text: str, head: int, tail: int, lang: str = "zh") -> str:
    """超过 head+tail 时只留开头 head 字和结尾 tail 字，中间写省略了多少：命令的退出码、报错和 JSON 的收尾都在尾部。"""
    if len(text) <= head + tail:
        return text
    cut = len(text) - head - tail
    mark = f"\n…[omitted {cut} chars]…\n" if lang == "en" else f"\n…[省略 {cut} 字]…\n"
    return text[:head] + mark + text[-tail:] if tail > 0 else text[:head] + mark


# 出处：nanoMuse nanomuse/server/webui.py `_preview_args`（GPL-3.0-or-later，commit f86708a）；改为保留嵌套结构、列表也截
def preview_args_clipped(v: Any, limit: int = PREVIEW_CHARS, items: int = PREVIEW_ITEMS) -> Any:
    """端上显示用的参数：长字符串截到 limit 并标 [+N chars]，长列表留前 items 项；数字、布尔、None 原样。完整参数仍在消息的 tool_calls 里。"""
    if isinstance(v, str):
        return v if len(v) <= limit else v[:limit] + f"… [+{len(v) - limit} chars]"
    if isinstance(v, dict):
        return {k: preview_args_clipped(x, limit, items) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        out = [preview_args_clipped(x, limit, items) for x in v[:items]]
        if len(v) > items:
            out.append(f"… [+{len(v) - items} items]")
        return out
    return v
