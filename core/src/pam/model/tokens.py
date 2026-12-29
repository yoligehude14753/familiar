# 没有上游 usage 时的 token 估算：只依赖标准库（U05 模型层的最底部，llm 与朋友分享转发共用）。
from __future__ import annotations

import json
import re
from collections.abc import Callable

_ESTIMATE_CJK_RUN_RE = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af]+")
_BUDGET_CJK_RUN_RE = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af\u3040-\u30ff]+")


def estimate(text: str) -> int:
    """没有上游 usage 时的估算：中日韩字符约 0.6 token / 字（Qwen 类分词器实测一次聊天请求约 0.5），其余每 4 字符 1 token。
    按 1 字 1 token 算会把一次普通聊天（系统提示 + 工具定义约 2.8 万汉字）估成 3 万多，3 万的分享第一句就被拒（S12）。"""
    cjk = len(text) - len(_ESTIMATE_CJK_RUN_RE.sub("", text))
    return (cjk * 3 + 4) // 5 + (len(text) - cjk + 3) // 4


BUDGET_BYTES_PER_TOKEN = 4
# 中日韩字符按接近真实分词器的比例估算（Qwen / DeepSeek 实测约 0.5～0.8 token/字），
# 原来 1.5 会把普通中文对话高估一倍多，导致窗口还没用多少就反复触发压缩。
BUDGET_CJK_TOKENS_PER_CHAR = 0.75
BUDGET_IMAGE_TOKENS = 4096


def _is_cjk(character: str) -> bool:
    return "⺀" <= character <= "鿿" or "가" <= character <= "힯" or "\u3040" <= character <= "\u30ff"


def _count_images(messages: list[dict]) -> int:
    image_count = 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            image_count += sum(1 for part in content if isinstance(part, dict) and part.get("type") == "image_url")
    return image_count


def _strip_images(messages: list[dict]) -> list[dict]:
    """图片按固定值另算：序列化前把 data URL 去掉，不然 base64 会按字节计成几十万 token。"""
    stripped = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            content = [part for part in content if not (isinstance(part, dict) and part.get("type") == "image_url")]
            message = {**message, "content": content}
        stripped.append(message)
    return stripped


def _text_budget_stats(text: str) -> tuple[int, int]:
    """原始统计：(UTF-8 非中日韩字节数, 中日韩字符数)，不取整。"""
    cjk_count = len(text) - len(_BUDGET_CJK_RUN_RE.sub("", text))
    non_cjk_bytes = len(text.encode("utf-8")) - 3 * cjk_count
    return non_cjk_bytes, cjk_count


def _text_budget_tokens(non_cjk_bytes: int, cjk_count: int) -> int:
    """estimate_text_budget 的最终取整（原有公式与常量）。"""
    return (max(non_cjk_bytes, 0) + BUDGET_BYTES_PER_TOKEN - 1) // BUDGET_BYTES_PER_TOKEN + int(cjk_count * BUDGET_CJK_TOKENS_PER_CHAR + 0.5)


def estimate_text_budget(text: str) -> int:
    """上下文预算用的文字估算（宁高勿低）：UTF-8 每 4 字节 1 token，中日韩字符每字 1.5 token。"""
    if not text:
        return 0
    non_cjk_bytes, cjk_count = _text_budget_stats(text)
    return _text_budget_tokens(non_cjk_bytes, cjk_count)


def _budget_payload(messages: list[dict], tools: list[dict] | None, request_fields: dict | None) -> list | dict:
    if request_fields is None:
        return [_strip_images(messages), tools or []]
    return {**request_fields, "messages": _strip_images(messages), **({"tools": tools} if tools is not None else {})}


def make_request_budget_counter(messages: list[dict], tools: list[dict] | None, *, request_fields: dict | None) -> Callable[[list[dict], dict | None], int]:
    """只用于本次裁剪。kept 必须是原消息对象的子序列，裁剪期间对象不变。
    固定字段和每条消息只序列化一次，合并动态提示的统计后统一取整。"""
    shell = _budget_payload([], tools, request_fields)
    shell_non_cjk, shell_cjk = _text_budget_stats(json.dumps(shell, ensure_ascii=False))
    stripped_messages = _strip_images(messages)
    stats_by_id: dict[int, tuple[int, int, int]] = {}
    for original, stripped in zip(messages, stripped_messages):
        key = id(original)
        if key in stats_by_id:
            continue
        non_cjk, cjk = _text_budget_stats(json.dumps(stripped, ensure_ascii=False))
        stats_by_id[key] = (non_cjk, cjk, _count_images([original]))

    def counter(kept: list[dict], note: dict | None) -> int:
        non_cjk, cjk, images = shell_non_cjk, shell_cjk, 0
        count = len(kept)
        for message in kept:
            message_non_cjk, message_cjk, message_images = stats_by_id[id(message)]
            non_cjk += message_non_cjk
            cjk += message_cjk
            images += message_images
        if note is not None:
            note_non_cjk, note_cjk = _text_budget_stats(json.dumps(_strip_images([note])[0], ensure_ascii=False))
            non_cjk += note_non_cjk
            cjk += note_cjk
            images += _count_images([note])
            count += 1
        non_cjk += 2 * max(0, count - 1)  # 外壳已含 []，json.dumps 默认用逗号和空格分隔元素。
        return _text_budget_tokens(non_cjk, cjk) + BUDGET_IMAGE_TOKENS * images

    return counter


# 出处：nanoMuse nanomuse/llm/budget.py estimate_tokens（GPL-3.0-or-later，commit f86708a）；改为接收 OpenAI 消息字典、韩文与假名也按中日韩算
def estimate_budget(messages: list[dict], tools: list[dict] | None = None, *, request_fields: dict | None = None) -> int:
    """上下文预算用的估算（docs/design/context-budget.md §5.1）：整个请求（消息 + 工具定义）序列化成 JSON 后按字节和中日韩字符算，
    结构开销一并计入；图片每张 4096。故意估高：估高只会让压缩早一点，估低会撞超限。
    和 estimate / estimate_prompt 目的相反（那两个给朋友分享准入，宁低勿高），不要混用。"""
    payload = _budget_payload(messages, tools, request_fields)
    serialized = json.dumps(payload, ensure_ascii=False)
    return estimate_text_budget(serialized) + BUDGET_IMAGE_TOKENS * _count_images(messages)


def estimate_rows_budget(rows: list[dict]) -> int:
    """库行（role / content / tool_calls 字符串）的预算估算：content 为 JSON 多段内容时按消息格式算。"""
    messages = []
    for row in rows:
        content = row.get("content")
        if isinstance(content, str) and content.startswith("[{"):
            try:
                content = json.loads(content)
            except ValueError:
                pass
        messages.append({"role": row.get("role"), "content": content, "tool_calls": row.get("tool_calls")})
    return estimate_budget(messages)


def estimate_prompt(messages: list[dict], tools: list[dict] | None = None) -> int:
    """没有上游 usage 时（被撤下的那次）估输入 token：只算文字，图片按每张 1000 token。"""
    n, texts = 0, []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            for p in c:
                if p.get("type") == "image_url":
                    n += 1000
                elif p.get("type") == "text":
                    texts.append(str(p.get("text") or ""))
        elif c:
            texts.append(str(c))
        if m.get("tool_calls"):
            texts.append(json.dumps(m["tool_calls"], ensure_ascii=False))
    texts.append(json.dumps(tools or [], ensure_ascii=False))
    return n + estimate("\n".join(texts))
