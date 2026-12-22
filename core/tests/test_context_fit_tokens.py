# context_fit 按 token 计量（docs/design/context-budget.md）：limit / fixed / 超出量都是 token；工具正文不缩短、工具组不拆、钉住的不删、图片按 4096 计。
# 跑：cd core && uv run pytest -q tests/test_context_fit_tokens.py
from __future__ import annotations

import json

from pam.model import context_fit
from pam.model.tokens import BUDGET_IMAGE_TOKENS, estimate_text_budget


def _row(message_id, role, content="", tool_calls=None, tool_call_id=None):
    return {"message_id": message_id, "role": role, "content": content,
            "tool_calls": json.dumps(tool_calls) if tool_calls else None, "tool_call_id": tool_call_id}


def _call(call_id: str) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": "web_search", "arguments": "{}"}}


def test_size_counts_tokens_not_chars():
    chinese_row = _row("a", "user", "长" * 1000)
    ascii_row = _row("b", "user", "x" * 1000)
    assert context_fit.size([chinese_row]) >= 1500  # 中日韩字每字 1.5 token
    assert 250 <= context_fit.size([ascii_row]) < 300  # 其余每 4 字节 1 token，外加少量结构开销
    assert context_fit.size([chinese_row, ascii_row]) == context_fit.size([chinese_row]) + context_fit.size([ascii_row])
    assert not hasattr(context_fit, "IMAGE_CHARS")


def test_image_counts_as_4096_tokens_without_base64():
    image_url = "data:image/png;base64," + "A" * 200000
    multipart = [{"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": image_url}}]
    message = {"role": "user", "content": multipart}
    stored_row = _row("img", "user", json.dumps(multipart))
    for row in (message, stored_row):
        tokens = context_fit.size([row])
        assert BUDGET_IMAGE_TOKENS <= tokens < BUDGET_IMAGE_TOKENS + 100, tokens
    two_images = {"role": "user", "content": multipart + multipart[1:]}
    assert context_fit.size([two_images]) >= 2 * BUDGET_IMAGE_TOKENS


def test_fit_limit_is_tokens():
    rows = [_row("old", "user", "旧" * 2000), _row("u", "user", "本轮")]  # 约 3000 + 少量 token；按字数只有 2000 出头
    kept, dropped, over = context_fit.fit(rows, 2500, pinned={"u"})
    assert [r["message_id"] for r in kept] == ["u"] and [r["message_id"] for r in dropped] == ["old"] and over == 0
    assert context_fit.fit(rows, 4000, pinned={"u"}) == (rows, [], 0)
    _kept, _dropped, over = context_fit.fit(rows, 3500, fixed=1000, pinned={"u"})  # fixed 也是 token
    assert [r["message_id"] for r in _dropped] == ["old"] and over == 0


def test_tool_output_is_kept_whole_or_dropped_with_its_call():
    rows = [_row("u", "user", "问"), _row("a", "assistant", "", [_call("c1")]),
            _row("t", "tool", "x" * 40000, tool_call_id="c1")]
    kept, dropped, over = context_fit.fit(rows, 3000, pinned={"u"})
    assert kept == rows and not dropped and over > 0
    rows.append(_row("last", "assistant", "最新回复"))
    kept, dropped, over = context_fit.fit(rows, 3000, pinned={"u"})
    assert [r["message_id"] for r in dropped] == ["a", "t"] and over == 0
    assert dropped[1]["content"] == "x" * 40000


def test_tool_group_not_split_and_pinned_kept():
    rows = [_row("summary", "user", "摘要" * 300), _row("a1", "assistant", "", [_call("c1")]), _row("t1", "tool", "结果" * 300, tool_call_id="c1"),
            _row("old", "assistant", "旧答" * 300), _row("u", "user", "本轮问题"), _row("a2", "assistant", "", [_call("c2")]), _row("t2", "tool", "z" * 40, tool_call_id="c2")]
    limit = context_fit.size([rows[0], rows[4], rows[5], rows[6]]) + 50
    kept, dropped, over = context_fit.fit(rows, limit, pinned={"summary", "u"})
    kept_ids = [r["message_id"] for r in kept]
    assert over == 0 and "summary" in kept_ids and "u" in kept_ids and kept_ids[-2:] == ["a2", "t2"]
    assert {r["message_id"] for r in dropped} == {"a1", "t1", "old"}  # 调用和结果一起删
    kept_a1 = context_fit.fit(rows, context_fit.size(rows) - estimate_text_budget("旧答" * 300) + 10, pinned={"summary", "u"})[0]
    kept_a1_ids = [r["message_id"] for r in kept_a1]
    assert ("a1" in kept_a1_ids) == ("t1" in kept_a1_ids)


def test_pinned_never_dropped_and_overflow_reported_in_tokens():
    rows = [_row("u", "user", "长" * 4000), _row("a", "assistant", "好")]
    kept, dropped, over = context_fit.fit(rows, 1000, pinned={"u"})
    assert [r["message_id"] for r in kept] == ["u", "a"] and dropped == []
    assert over == context_fit.size(kept) - 1000 and over > 5000
