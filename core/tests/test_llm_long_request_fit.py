# 验证长请求裁剪保留完整工具组，计量与逐次重算整包一致。
# 在 core/ 运行 uv run pytest tests/test_llm_long_request_fit.py。
# 使用本地 pytest 夹具和 httpx.MockTransport，不连接真实模型。
import json

import httpx

from pam.model import context_fit
from pam.model import llm as llm_mod
from pam.model.llm import LLMClient
from pam.model.tokens import estimate_budget, make_request_budget_counter
from test_single_limit import cfg, fixed_budget, response  # noqa: F401

MIXED = "中文内容、日本語のテキスト、한국어, \"引号\", back\\slash, \n换行\t制表\x01, emoji 😀🎌🚀 "
TOOL_NAMES = ["file", "search", "memory"]
TAIL = "TAIL_MARKER_064 最后一组完整尾标记"


def _long_request():
    messages = [
        {"role": "system", "content": "系统提示：" + MIXED * 4},
        {"role": "user", "content": "问题：" + MIXED * 2},
    ]
    for i in range(24):
        name = TOOL_NAMES[i % len(TOOL_NAMES)]
        call_id = f"call_{i:02d}"
        content = f"第{i:02d}组：" + MIXED * 6 + (TAIL if i == 23 else "")
        messages.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps({"q": f"查询{i}"}, ensure_ascii=False)},
            }],
        })
        messages.append({"role": "tool", "tool_call_id": call_id, "content": content})
    tools = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": "工具定义：" + MIXED * 3,
                "parameters": {
                    "type": "object",
                    "properties": {"q": {"type": "string", "description": MIXED * 2}},
                    "required": ["q"],
                },
            },
        }
        for name in TOOL_NAMES
    ]
    return messages, tools


async def test_long_request_fit_matches_full_measure_and_bounds_restamps(cfg, monkeypatch):
    messages, tools = _long_request()
    assert len(messages) == 50  # system + user + 24 组工具往来
    last_tool_content = messages[-1]["content"]
    assert TAIL in last_tool_content

    # 留够最后一组 + 固定部分 + 动态提示的余量，但远小于整包，确保删掉多组。
    fields_guess = {"model": cfg.model_for("chat"), "stream": True, "tool_choice": "auto"}
    minimal = [messages[0], messages[1], *messages[-2:]]
    window = estimate_budget(minimal, tools, request_fields=fields_guess) + 900
    reserve = 100
    fixed_budget(monkeypatch, window, reserve)

    restamped_rows = []

    def wrapped(messages_arg, tools_arg=None, *, request_fields=None):
        if request_fields is not None:
            restamped_rows.append(len(messages_arg))
        return estimate_budget(messages_arg, tools_arg, request_fields=request_fields)

    monkeypatch.setattr(llm_mod, "estimate_budget", wrapped)
    seen = []
    llm = LLMClient(cfg, transport=httpx.MockTransport(lambda req: seen.append(json.loads(req.content)) or response()))
    try:
        await llm.chat(messages, tools=tools)
    finally:
        await llm.aclose()

    assert len(seen) == 1
    body = seen[0]
    fields = {k: v for k, v in body.items() if k not in ("messages", "tools")}

    def with_note(kept, dropped):
        if not dropped:
            return kept
        note = {"role": "user", "content": context_fit.dropped_note(dropped, cfg.language)}
        at = next((i for i, m in enumerate(kept) if m.get("role") != "system"), len(kept))
        return kept[:at] + [note] + kept[at:]

    def original_measure(kept, dropped):
        return estimate_budget(with_note(kept, dropped), body.get("tools"), request_fields=fields)

    expected_kept, expected_dropped, expected_over = context_fit.fit(
        messages, window - reserve, measure=original_measure, tools_only=True)
    assert expected_over == 0
    assert len(expected_dropped) >= 4  # 至少删掉多组工具往来
    assert len([m for m in expected_dropped if m.get("role") == "tool"]) >= 2
    expected_messages = with_note(expected_kept, expected_dropped)
    assert body["messages"] == expected_messages

    tail = [m for m in body["messages"] if m.get("role") == "tool" and m.get("tool_call_id") == "call_23"]
    assert len(tail) == 1 and tail[0]["content"] == last_tool_content
    assert messages[-1]["content"] == last_tool_content

    # 所有 request_fields is not None 的整包估算合计消息行数（含首次）不得超过输入的 2 倍。
    assert restamped_rows and sum(restamped_rows) <= 2 * len(messages)


def _insert_note(messages, note):
    if note is None:
        return messages
    at = next((i for i, m in enumerate(messages) if m.get("role") != "system"), len(messages))
    return messages[:at] + [note] + messages[at:]


def _expected_request_budget(messages, note, tools, request_fields):
    return estimate_budget(_insert_note(messages, note), tools, request_fields=request_fields)


def _subsequences(items):
    for mask in range(1 << len(items)):
        yield [items[i] for i in range(len(items)) if mask & (1 << i)]


def _precision_messages():
    shared = {
        "role": "user",
        "content": [
            {"type": "text", "text": "多段文本一：中文与日本語、\n\"引号\"\\反斜杠\x01"},
            {"type": "text", "text": "多段文本二：emoji 😀🎌🚀 与 가나다"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "QUJD" * 2048}},
        ],
    }
    return [
        {"role": "system", "content": "系统提示：中文、日本語、\x01\t\"\\ and 😀"},
        shared,
        {
            "role": "assistant",
            "content": "先查一下。",
            "tool_calls": [{
                "id": "call_a",
                "type": "function",
                "function": {"name": "file", "arguments": json.dumps({"q": "中文\\\n😀"}, ensure_ascii=False)},
            }],
        },
        {
            "role": "tool",
            "tool_call_id": "call_a",
            "name": "file",
            "content": "工具结果：" + "中文日本語😀\x01\\\"" * 3,
        },
        shared,
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
                {"type": "text", "text": "只带图与第二段 aaaa 打印"},
            ],
        },
    ]


def _dynamic_notes(messages):
    notes = [None]
    for dropped in ([messages[2], messages[3]], [messages[0], messages[1], messages[5]]):
        for lang in ("zh", "en"):
            notes.append({"role": "user", "content": context_fit.dropped_note(dropped, lang)})
    notes.append({
        "role": "user",
        "content": [
            {"type": "text", "text": "带图动态提示：中文😀"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
    })
    return notes


def test_request_budget_counter_matches_estimate_for_all_subsequences_and_notes():
    messages = _precision_messages()
    notes = _dynamic_notes(messages)
    assert len({json.dumps(note, ensure_ascii=False, sort_keys=True) for note in notes}) == len(notes)
    tools_cases = [
        None,
        [],
        [{
            "type": "function",
            "function": {
                "name": "file",
                "description": "工具定义：中文日本語😀\x01\\",
                "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
            },
        }],
    ]
    fields_cases = [{"model": "m", "stream": True, "tool_choice": "auto"}, None]
    for tools in tools_cases:
        for request_fields in fields_cases:
            counter = make_request_budget_counter(messages, tools, request_fields=request_fields)
            for kept in _subsequences(messages):  # 含首个空列表、同一消息对象重复的子序列
                for note in notes:
                    expected = _expected_request_budget(kept, note, tools, request_fields)
                    assert counter(kept, note) == expected


def test_request_budget_counter_empty_messages_and_dynamic_notes():
    tools_cases = [None, [{"type": "function", "function": {"name": "t", "description": "说明：中文😀"}}]]
    notes = [None, {"role": "user", "content": "动态提示：中文😀"}, {"role": "user", "content": "dynamic en note"}]
    for tools in tools_cases:
        for request_fields in ({"model": "m", "stream": True}, None):
            counter = make_request_budget_counter([], tools, request_fields=request_fields)
            for note in notes:
                assert counter([], note) == _expected_request_budget([], note, tools, request_fields)


def test_request_budget_counter_rounding_boundaries():
    tools = [{"type": "function", "function": {"name": "t", "description": "边界"}}]
    request_fields = {"model": "m", "stream": True}
    for ascii_count in range(9):
        for cjk_count in range(6):
            messages = [{"role": "user", "content": "a" * ascii_count + "中" * cjk_count}]
            counter = make_request_budget_counter(messages, tools, request_fields=request_fields)
            for note in (None, {"role": "user", "content": "b" * ascii_count + "日" * cjk_count}):
                assert counter(messages, note) == _expected_request_budget(messages, note, tools, request_fields)
