"""主对话里 Qwen 把工具调用写进正文：不向端泄露标记，并转成真工具调用。"""
from types import SimpleNamespace

from pam.turn.turn_tools import convert_pseudo_calls
from pam.model.llm import ToolCall

from conftest import streamed_text, tool_call


def test_convert_hermes_style():
    res = SimpleNamespace(text='我查一下。\n<tool_call>{"name": "pam.memory_search", "arguments": {"queries": ["跑步"]}}</tool_call>', tool_calls=[])
    convert_pseudo_calls(res, {"pam.memory_search"})
    assert res.text == "我查一下。"
    assert len(res.tool_calls) == 1 and res.tool_calls[0].name == "pam.memory_search"
    assert res.tool_calls[0].args() == {"queries": ["跑步"]}


def test_convert_display_name_to_action_tool():
    res = SimpleNamespace(text="<tool_call>\n<function=file.read>\n<parameter=path>\nuploads/a.md\n</parameter>\n</function>\n</tool_call>",
                          tool_calls=[])
    convert_pseudo_calls(res, {"file", "artifact.create_file"})
    assert res.text == ""
    assert len(res.tool_calls) == 1 and res.tool_calls[0].name == "file"
    assert res.tool_calls[0].args() == {"path": "uploads/a.md", "action": "read"}


def test_unknown_tool_only_stripped():
    res = SimpleNamespace(text="完成了。</function>\n</tool_call>", tool_calls=[])
    convert_pseudo_calls(res, {"pam.memory_search"})
    assert res.text == "完成了。"
    assert res.tool_calls == []


def test_leftover_closer_next_to_native_calls_is_stripped():
    # C3：上游已把调用解析进 tool_calls，content 里还剩 </tool_call>；之前有原生调用时整段不处理，标签进了库和气泡
    native = [ToolCall(id="c1", name="web_search", arguments='{"query": "天气"}')]
    res = SimpleNamespace(text="我查一下。\n</tool_call>", tool_calls=list(native))
    convert_pseudo_calls(res, {"web_search"})
    assert res.text == "我查一下。" and res.tool_calls == native


def test_text_call_left_by_upstream_joins_native_calls_without_duplicates():
    native = [ToolCall(id="c1", name="web_search", arguments='{"query":"天气"}')]
    text = ('<tool_call>\n{"name": "web_search", "arguments": {"query": "天气"}}\n</tool_call>\n'
            '<tool_call>\n{"name": "time_now", "arguments": {}}\n</tool_call>')
    res = SimpleNamespace(text=text, tool_calls=list(native))
    convert_pseudo_calls(res, {"web_search", "time_now"})
    assert [t.name for t in res.tool_calls] == ["web_search", "time_now"] and res.text == ""


def test_code_block_about_the_format_is_kept_whole():
    text = "Qwen 的格式是这样：\n```\n<tool_call>\n{\"name\": \"x\", \"arguments\": {}}\n</tool_call>\n```\n用 `</tool_call>` 结束。"
    res = SimpleNamespace(text=text, tool_calls=[])
    convert_pseudo_calls(res, {"x"})
    assert res.text == text and res.tool_calls == []


def _streamed(frames, sid):
    return streamed_text([f for f in frames if f["session_id"] == sid])


async def test_turn_with_inline_call_streams_no_markup_and_runs_the_tool(app, fake_llm, stream_frames):
    # FakeLLM 按 8 字一片推流：<tool_call>、</tool_call> 都会被切开
    fake_llm.push('我查一下记忆。\n\n<tool_call>\n{"name": "memory__search", "arguments": {"queries": ["跑步"]}}\n</tool_call>\n查到了。',
                  "记忆里没有跑步的内容。")
    r = await app.agent.run_turn("我跑过步吗", session_id="main")
    assert [c["name"] for c in r["tool_calls"]] == ["memory.search"]
    shown = _streamed(stream_frames, "main")
    assert "tool_call" not in shown and "查到了" not in shown and "我查一下记忆。" in shown
    stored = [m["content"] for m in app.db.all("SELECT content FROM messages WHERE session_id='main' AND role='assistant'")]
    assert all("tool_call" not in (c or "") for c in stored)


async def test_turn_with_native_call_and_leftover_closer(app, fake_llm, stream_frames):
    fake_llm.push({"text": "好的，我查一下。</tool_call>", "tool_calls": [("memory__search", {"queries": ["咖啡"]})]}, "没查到。")
    await app.agent.run_turn("我喜欢咖啡吗", session_id="main")
    shown = _streamed(stream_frames, "main")
    stored = [m["content"] for m in app.db.all("SELECT content FROM messages WHERE session_id='main' AND role='assistant'")]
    assert "tool_call" not in shown and all("tool_call" not in (c or "") for c in stored)
    assert "好的，我查一下。" in stored


async def test_reply_discussing_the_tags_in_code_is_not_cut(app, fake_llm, stream_frames):
    text = "格式如下：\n```\n<tool_call>\n{\"name\": \"f\", \"arguments\": {}}\n</tool_call>\n```\n其中 `</tool_call>` 是结束标签，后面不要再写别的。"
    fake_llm.push(text)
    r = await app.agent.run_turn("讲讲 tool_call 格式", session_id="main")
    assert r["tool_calls"] == [] and r["text"] == text
    assert _streamed(stream_frames, "main") == text


async def test_plain_tool_call_turn_unchanged(app, fake_llm):
    fake_llm.push(tool_call("memory__search", queries=["上海"]), "你住在上海。")
    r = await app.agent.run_turn("我住哪", session_id="main")
    assert r["text"] == "你住在上海。" and [c["name"] for c in r["tool_calls"]] == ["memory.search"]
