# 消息窗口不截断本轮输入或工具组；图片窗口辅助函数只改请求副本。
# 最终请求预算与图片编码验收见 test_single_limit.py。
# 用法：cd core && uv run pytest tests/test_context_fit_turn.py
from __future__ import annotations

import json

from pam.model import context_fit
from pam.turn.context_window import OMITTED_NOTE, keep_newest_images


def _r(mid, role, content="", name=None, meta=None):
    return {"message_id": mid, "role": role, "content": content, "tool_calls": None, "tool_call_id": None, "name": name,
            "meta": json.dumps(meta) if meta else None}


def test_dropped_note_names_tools():
    note = context_fit.dropped_note([_r("a", "assistant"), _r("t", "tool", "x", name="web_search"), _r("t2", "tool", "y", name="file.read")])
    assert "工具结果 2 条：web_search、file.read" in note and "重新调用" in note


def test_current_input_kept_beyond_recent_window(app):
    sid = "main"
    uid = app.session_store.add_message(sid, "user", "本轮的问题")
    for i in range(450):  # 这一轮的工具调用很多：最近 80 条里已经没有本轮输入
        app.session_store.add_message(sid, "tool", f"r{i}", tool_call_id=f"c{i}", name="exec.poll")
    rows = app.agent.prompt.step_rows(sid, uid)
    assert rows[0]["message_id"] == uid and len(rows) == 451


def test_window_takes_recent_80_without_starting_inside_tool_exchange(app):
    sid = "main"
    store = app.session_store
    store.add_message(sid, "user", "很早的问题")
    for i in range(50):  # 100 条工具往来：最近 80 条的起点会落在它们中间
        store.add_message(sid, "assistant", "", tool_calls=[{"id": f"a{i}", "type": "function", "function": {"name": "exec.poll", "arguments": "{}"}}])
        store.add_message(sid, "tool", f"r{i}", tool_call_id=f"a{i}", name="exec.poll")
    middle = store.add_message(sid, "user", "中间的问题")
    for i in range(10):
        store.add_message(sid, "assistant", "", tool_calls=[{"id": f"b{i}", "type": "function", "function": {"name": "exec.poll", "arguments": "{}"}}])
        store.add_message(sid, "tool", f"s{i}", tool_call_id=f"b{i}", name="exec.poll")
    uid = store.add_message(sid, "user", "本轮的问题")
    rows = app.agent.prompt.step_rows(sid, uid)
    assert rows[0]["message_id"] == middle  # 起点往后推到下一条用户消息
    assert rows[-1]["message_id"] == uid and len(rows) == 1 + 20 + 1
    assert len(rows) <= 80


def test_window_short_history_is_untouched(app):
    sid = "main"
    store = app.session_store
    store.add_message(sid, "assistant", "", tool_calls=[{"id": "a0", "type": "function", "function": {"name": "exec.poll", "arguments": "{}"}}])
    store.add_message(sid, "tool", "r0", tool_call_id="a0", name="exec.poll")
    uid = store.add_message(sid, "user", "本轮")
    rows = app.agent.prompt.step_rows(sid, uid)
    assert [r["role"] for r in rows][-3:] == ["assistant", "tool", "user"]  # 没截断时不动


def _image_row(mid):
    return _r(mid, "user", f"图{mid}", meta={"attachments": [{"kind": "image", "upload_id": mid}, {"kind": "file", "upload_id": f"f{mid}"}]})


def test_keep_newest_images_only_newest_four():
    rows = [_image_row(f"i{n}") for n in range(6)] + [_r("t", "user", "没图")]
    originals = json.dumps(rows, ensure_ascii=False)
    out = keep_newest_images(rows, 4)
    assert json.dumps(rows, ensure_ascii=False) == originals  # 只改副本
    for row in out[:2]:
        attachments = json.loads(row["meta"])["attachments"]
        assert attachments[0]["image_omitted"] is True and "image_omitted" not in attachments[1]
        assert row["content"].endswith(OMITTED_NOTE["zh"])
    for row in out[2:6]:
        assert row is rows[out.index(row)] and "image_omitted" not in row["meta"]
    assert out[-1]["content"] == "没图"


def test_keep_newest_images_multipart_content_and_english():
    parts = [{"type": "text", "text": "截图"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    rows = [_r("old", "user", json.dumps(parts)), _r("new", "user", json.dumps(parts))]
    out = keep_newest_images(rows, 1, "en")
    old_parts = json.loads(out[0]["content"])
    assert not any(p["type"] == "image_url" for p in old_parts) and old_parts[-1]["text"] == OMITTED_NOTE["en"]
    assert out[1] is rows[1]
    assert keep_newest_images(rows, 0) == rows
