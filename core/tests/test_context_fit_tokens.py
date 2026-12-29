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
    assert 700 <= context_fit.size([chinese_row]) < 1500  # 中日韩字按接近真实分词器的比例估算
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
    kept, dropped, over = context_fit.fit(rows, 1400, pinned={"u"})
    assert [r["message_id"] for r in kept] == ["u"] and [r["message_id"] for r in dropped] == ["old"] and over == 0
    assert context_fit.fit(rows, 4000, pinned={"u"}) == (rows, [], 0)
    _kept, _dropped, over = context_fit.fit(rows, 1600, fixed=1000, pinned={"u"})  # fixed 也是 token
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
    assert over == context_fit.size(kept) - 1000 and over > 1500


def _reference_fit(rows, limit, *, fixed=0, pinned=None, measure=None, tools_only=False):
    """改动前的 fit 算法，作为默认 measure 的逐项结果参考。"""
    count = measure or (lambda kept, dropped: context_fit.size(kept) + fixed)
    total = count(rows, [])
    if total <= limit:
        return rows, [], 0
    pinned = pinned or set()
    groups = context_fit._groups(rows)
    drop = set()
    for g in groups[:-1]:
        if total <= limit:
            break
        if tools_only and not any(rows[i].get("tool_calls") for i in g):
            continue
        if any(rows[i].get("message_id") in pinned for i in g):
            continue
        drop.update(g)
        total = count([r for i, r in enumerate(rows) if i not in drop], [r for i, r in enumerate(rows) if i in drop])
    dropped = [r for i, r in enumerate(rows) if i in drop]
    kept = [r for i, r in enumerate(rows) if i not in drop]
    return kept, dropped, max(total - limit, 0)


def _assert_fit_matches_reference_and_estimates_rows_once(monkeypatch, rows, limit, **kwargs):
    expected = _reference_fit(rows, limit, **kwargs)
    real_row_tokens = context_fit._row_tokens
    estimated = []

    def counted(row):
        estimated.append(row)
        return real_row_tokens(row)

    monkeypatch.setattr(context_fit, "_row_tokens", counted)
    actual = context_fit.fit(rows, limit, **kwargs)
    assert actual == expected
    assert [id(row) for row in estimated] == [id(row) for row in rows]
    return actual


def test_fit_long_tool_group_and_out_of_order_results_linear_and_matches_reference(monkeypatch):
    calls = [_call(f"c{i}") for i in range(8)]
    rows = [_row("old", "user", "旧" * 400), _row("a1", "assistant", "", calls)]
    for i in range(7, -1, -1):  # 工具回包乱序到达，仍归在同一个原子组
        rows.append(_row(f"t{i}", "tool", f"结果{i}" * 500, tool_call_id=f"c{i}"))
    rows.extend([_row("mid", "assistant", "中间" * 300), _row("u", "user", "本轮"),
                 _row("last", "assistant", "尾")])
    limit = context_fit.size([rows[-2], rows[-1]]) + 20
    kept, dropped, over = _assert_fit_matches_reference_and_estimates_rows_once(
        monkeypatch, rows, limit, pinned={"u"})
    dropped_ids = [r["message_id"] for r in dropped]
    assert [r["message_id"] for r in kept] == ["u", "last"] and over == 0
    assert dropped_ids == ["old", "a1"] + [f"t{i}" for i in range(7, -1, -1)] + ["mid"]


def test_fit_pinned_rows_and_fixed_cost_linear_and_matches_reference(monkeypatch):
    rows = [_row("keep", "user", "保留" * 300), _row("a", "assistant", "删掉" * 400),
            _row("u", "user", "本轮"), _row("last", "assistant", "尾")]
    fixed = 321
    limit = context_fit.size([rows[0], rows[2], rows[3]]) + fixed + 10
    kept, dropped, over = _assert_fit_matches_reference_and_estimates_rows_once(
        monkeypatch, rows, limit, fixed=fixed, pinned={"keep", "u"})
    assert [r["message_id"] for r in kept] == ["keep", "u", "last"]
    assert [r["message_id"] for r in dropped] == ["a"] and over == 0


def test_fit_zero_budget_drops_all_deletable_groups_and_matches_reference(monkeypatch):
    rows = [_row("old", "user", "旧" * 100),
            _row("a", "assistant", "", [_call("c1"), _call("c2")]),
            _row("t2", "tool", "二" * 50, tool_call_id="c2"),
            _row("t1", "tool", "一" * 50, tool_call_id="c1"),
            _row("u", "user", "本轮"), _row("last", "assistant", "尾")]
    kept, dropped, over = _assert_fit_matches_reference_and_estimates_rows_once(
        monkeypatch, rows, 0, pinned={"u"})
    assert [r["message_id"] for r in kept] == ["u", "last"]
    assert [r["message_id"] for r in dropped] == ["old", "a", "t2", "t1"]
    assert over == context_fit.size(kept) and over > 0


def test_fit_all_rows_fit_returns_original_object_and_matches_reference(monkeypatch):
    rows = [_row("u", "user", "本轮" * 100), _row("a", "assistant", "好" * 100)]
    fixed = 40
    limit = context_fit.size(rows) + fixed
    kept, dropped, over = _assert_fit_matches_reference_and_estimates_rows_once(
        monkeypatch, rows, limit, fixed=fixed, pinned={"u"})
    assert kept is rows and dropped == [] and over == 0


def test_fit_tools_only_matches_reference_and_last_group_kept(monkeypatch):
    rows = [_row("old", "user", "旧" * 400),
            _row("a", "assistant", "", [_call("c1")]),
            _row("t", "tool", "结果" * 400, tool_call_id="c1"),
            _row("last", "assistant", "尾" * 200)]
    limit = context_fit.size([rows[0], rows[-1]]) + 20
    kept, dropped, over = _assert_fit_matches_reference_and_estimates_rows_once(
        monkeypatch, rows, limit, tools_only=True)
    assert [r["message_id"] for r in kept] == ["old", "last"]  # 非工具组不删，最后一组不删
    assert [r["message_id"] for r in dropped] == ["a", "t"] and over == 0


def test_custom_measure_call_sequence_unchanged():
    rows = [_row("old", "user", "旧" * 200),
            _row("a", "assistant", "", [_call("c1")]),
            _row("t", "tool", "结果" * 200, tool_call_id="c1"),
            _row("u", "user", "本轮"), _row("last", "assistant", "尾")]
    fixed = 7
    limit = context_fit.size([rows[-2], rows[-1]]) + fixed + 10

    def make_measure(log):
        def measure(kept, dropped):
            log.append(([r["message_id"] for r in kept], [r["message_id"] for r in dropped]))
            return context_fit.size(kept) + fixed

        return measure

    reference_log = []
    expected = _reference_fit(rows, limit, fixed=fixed, pinned={"u"},
                              measure=make_measure(reference_log))
    actual_log = []
    actual = context_fit.fit(rows, limit, fixed=fixed, pinned={"u"},
                             measure=make_measure(actual_log))
    assert actual == expected
    assert actual_log == reference_log
    assert actual_log[0] == ([r["message_id"] for r in rows], []) and len(actual_log) == 3
