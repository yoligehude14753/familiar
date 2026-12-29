# pam.inline_calls：正文里内嵌的工具调用按流式状态机解析。每个用例都按整段、逐字、几种固定长度和随机切片喂，结果必须一样
# （真实流式分片会把 <tool_call>、</tool_call> 切在任意位置）。
import random

import httpx
import pytest

from pam.model.inline_calls import InlineCalls, parse_body, parse_pseudo_calls
from pam.model.llm import LLMClient
from pam.turn.turn_tools import convert_pseudo_calls
from test_llm_events import ch, sse
from test_llm_stream_edge_cases import cfg  # noqa: F401


def _splits(text: str):
    yield [text]
    yield list(text)
    for n in (2, 3, 5, 8, 13):
        yield [text[i:i + n] for i in range(0, len(text), n)]
    rnd = random.Random(len(text))
    for _ in range(20):
        cuts = sorted(rnd.sample(range(1, len(text)), min(len(text) - 1, rnd.randint(1, 12)))) if len(text) > 1 else []
        yield [text[a:b] for a, b in zip([0] + cuts, cuts + [len(text)])]


def run(text: str):
    """-> (推给端的正文, calls, head, tail)，并检查所有切法结果一致。"""
    first = None
    for chunks in _splits(text):
        p = InlineCalls()
        shown = "".join(p.feed(c) for c in chunks) + p.finish()
        got = (shown, p.calls, p.head, p.tail)
        if first is None:
            first = got
        assert got == first, f"切片 {chunks!r} 得到 {got!r}，整段是 {first!r}"
    return first


HERMES = '<tool_call>\n{"name": "web_search", "arguments": {"query": "上海天气"}}\n</tool_call>'
QWEN = "<tool_call>\n<function=web_search>\n<parameter=query>\n上海天气\n</parameter>\n</function>\n</tool_call>"
MARKS = ("<tool_call", "</tool_call", "<function", "</function", "<parameter", "</parameter")
ATEM = ('<atem:function_calls>\n<atem:invoke name="get_weather">\n'
        '<atem:parameter name="city">上海</atem:parameter>\n</atem:invoke>\n</atem:function_calls>')
F9 = (" to=self17+25 等于几？只回答数字。\n\nWe need respond only number. 42.\n\n"
      'Probably Chinese? Just answer number: 42\n\nNo extra punctuation? "只回答数字" Just 42assistant to=user42')


@pytest.mark.parametrize(("text", "expected"), [
    (F9, "42"),
    ("<|start|>assistant to=self<|message|>思考<|eom|><|start|>assistant to=user<|message|>42<|eot|>", "42"),
    (" to=self<|message|>内部<|eom|> to=user<|message|>答案<|eot|>", "答案"),
    (" to=self只思考，没有答案assistant to=us", ""),
    ("to=self没有正文", ""),
    ("assistant to=user42", "42"),
    ("42", "42"),
    ("示例中的 to=self 和 assistant to=user 保持原样", "示例中的 to=self 和 assistant to=user 保持原样"),
])
def test_atem_visible_channel_only(text, expected):
    assert run(text) == (expected, [], expected, "")
    assert InlineCalls.parse(text).raw == text


@pytest.mark.parametrize("text,expected,calls", [
    (F9, "42", []),
    (" to=self We need answer now.\n秘密内容。assistant to=user42", "42", []),
    (" to=self<|message|>We need answer now.\n秘密内容。<|eom|><|start|>assistant to=user<|message|>42<|eot|>", "42", []),
    ("<|start|>assistant to=self<|message|>We need answer now.\n秘密内容。<|eom|> to=user<|message|>42<|eot|>", "42", []),
    (" to=user<|message|>We can help you.\n可以。<|eot|>", "We can help you.\n可以。", []),
    (" to=self We need a tool.\n秘密内容。assistant to=get_weather" + ATEM, "", [("get_weather", {"city": "上海"})]),
], ids=["f9", "bare", "framed", "start", "user", "tool"])
async def test_atem_chat_stream_preserves_channels(cfg, text, expected, calls):
    """走真实聊天过滤顺序。MetaFilter 必须把完整通道交给 InlineCalls。"""
    cfg.models["chat"] = "muse-glimmer"

    async def events():
        for chunk in chunks:
            yield sse(ch({"content": chunk}))
        yield sse(ch({}, "stop"), "[DONE]")

    def reply(req):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=events())

    client = LLMClient(cfg, transport=httpx.MockTransport(reply))
    try:
        for chunks in _splits(text):
            inline = InlineCalls()
            shown = []

            def on_text(chunk):
                shown.append(inline.feed(chunk))

            res = await client.chat([{"role": "user", "content": "17+25 等于几？只回答数字。"}], role="chat", on_text=on_text)
            shown.append(inline.finish())
            assert inline.raw == res.text == text
            convert_pseudo_calls(res, {"get_weather"}, inline)
            assert "".join(shown) == res.text == expected
            assert [(tc.name, tc.args()) for tc in res.tool_calls] == calls
    finally:
        await client.aclose()


def test_atem_tool_channel_and_unframed_call_are_stream_safe():
    call = [("get_weather", {"city": "上海"})]
    assert run("我查一下。\n" + ATEM + "\n多余预测") == ("我查一下。", call, "我查一下。", "多余预测")
    for text in (" to=self隐藏" + ATEM + "assistant to=get_weather" + ATEM,
                 " to=self<|message|>想一想<|eom|><|start|>assistant to=get_weather<|message|>" + ATEM + "<|eot|>",
                 " to=get_weather<|message|>" + ATEM + "<|eom|>"):
        assert run(text) == ("", call, "", "")
        assert parse_pseudo_calls(text) == call

    assert run(" to=self想一想assistant to=commentary我来查。assistant to=get_weather\n" + ATEM) == (
        "我来查。", call, "我来查。", "")


def test_atem_framed_reasoning_cannot_open_a_channel_by_quoting_a_header():
    for thought in ("think about assistant to=user and SECRET", "example assistant to=get_weather" + ATEM):
        text = " to=self<|message|>" + thought + "<|eom|><|start|>assistant to=user<|message|>42<|eot|>"
        assert run(text) == ("42", [], "42", "")
    assert parse_pseudo_calls('to=user{"name":"write","arguments":{"path":"foo"}}') == []
    assert run(" to=get_weather<|message|>" + ATEM.replace("get_weather", "write")) == ("", [], "", "")


@pytest.mark.parametrize("name", ["user_lookup", "user.find", "self_test", "commentary_edit", "users"])
def test_atem_tool_names_are_not_reserved_channel_prefixes(name):
    call = ATEM.replace("get_weather", name)
    assert run(f" to={name}<|message|>" + call) == ("", [(name, {"city": "上海"})], "", "")


def test_atem_keeps_typed_arguments_multiple_invokes_and_string_whitespace():
    text = ('<atem:function_calls><atem:invoke name="files.find">'
            '<atem:parameter name="q"> A & B\n </atem:parameter>'
            '<atem:parameter name="n">2</atem:parameter>'
            '<atem:parameter name="filter">{"keys":[true,null]}</atem:parameter>'
            '</atem:invoke><atem:invoke name="now"></atem:invoke></atem:function_calls>')
    assert run(text) == ("", [("files.find", {"q": " A & B\n ", "n": 2, "filter": {"keys": [True, None]}}),
                              ("now", {})], "", "")


async def test_atem_turn_stream_and_stored_reply_match(app, fake_llm, stream_frames):
    from conftest import streamed_text

    call = ATEM.replace("get_weather", "memory__search").replace('name="city">上海', 'name="queries">["跑步"]')
    fake_llm.push(" to=self内部推理assistant to=memory__search" + call,
                  " to=self内部推理assistant to=user没有找到记录。")
    result = await app.agent.run_turn("我跑过步吗", session_id="main")
    assert [c["name"] for c in result["tool_calls"]] == ["memory.search"]
    assert result["text"] == "没有找到记录。"
    assert streamed_text([f for f in stream_frames if f["session_id"] == "main"]) == result["text"]
    stored = [m["content"] for m in app.db.all("SELECT content FROM messages WHERE session_id='main' AND role='assistant'")]
    assert [s for s in stored if s] == [result["text"]]


def test_atem_does_not_dispatch_examples_thoughts_or_truncated_calls():
    for text in (" to=self" + ATEM, " to=user示例" + ATEM, " to=self" + HERMES,
                 ' to=self{"name":"write","arguments":{"path":"x"}}', ATEM.split("</atem:invoke>")[0],
                 ATEM.replace("</atem:parameter>", ""), "完成。</atem:invoke></atem:function_calls>", "完成。<atem:inv"):
        shown, calls, head, tail = run(text)
        assert not calls and not parse_pseudo_calls(text)
        assert shown == head and not tail and "<atem:" not in shown and "</atem:" not in shown
    for text in ("示例：\n```xml\n" + ATEM + "\n```", "`" + ATEM.replace("\n", "") + "`"):
        assert run(text) == (text, [], text, "")


def clean(s: str) -> bool:
    return not any(m in s for m in MARKS)


@pytest.mark.parametrize("call", [HERMES, QWEN])
def test_full_call_after_prose_is_extracted_and_not_streamed(call):
    shown, calls, head, tail = run("我查一下。\n\n" + call)
    assert calls == [("web_search", {"query": "上海天气"})]
    assert shown == head == "我查一下。" and tail == ""


def test_text_after_a_call_is_kept_aside_not_streamed():
    shown, calls, head, tail = run("先查。\n" + HERMES + "\n查到了：上海晴，20 度。")
    assert calls and shown == head == "先查。" and tail == "查到了：上海晴，20 度。"


def test_lone_closing_tag_is_dropped_and_the_text_around_it_kept():
    # Strata 已把调用解析进 tool_calls、content 里剩一个 </tool_call>（C3 实测）
    assert run("完成了。</tool_call>\n后面还有话")[0] == "完成了。\n后面还有话"
    assert run("</tool_call>\n\n好的，已经设好提醒。")[0] == "好的，已经设好提醒。"
    assert run("好的。\n</function>\n</tool_call>")[0] == "好的。"
    assert run("a </tool_call> b")[0] == "a b"


@pytest.mark.parametrize("tag", ["< /tool_call >", "</tool_call >", "</ tool_call>", "</TOOL_CALL>", "</function >", "</parameter>"])
def test_closing_tags_with_spaces_are_dropped(tag):
    shown, calls, _, _ = run(f"好的{tag}\n继续")
    assert shown == "好的\n继续" and calls == []


def test_opening_tag_with_spaces_still_opens_a_call():
    shown, calls, _, _ = run('看一下 <tool_call >\n{"name": "time_now", "arguments": {}}\n< /tool_call>')
    assert calls == [("time_now", {})] and shown == "看一下"


def test_unclosed_call_with_complete_json_is_a_call():
    shown, calls, _, _ = run('先说<tool_call>\n{"name": "a", "arguments": {"x": 1}}')
    assert calls == [("a", {"x": 1})] and shown == "先说"


def test_broken_or_unfinished_json_is_neither_a_call_nor_visible():
    shown, calls, _, _ = run('<tool_call>\n{"name": "write", "arguments": {"path": \n</tool_call>后话')
    assert calls == [] and shown == "后话"
    shown, calls, _, _ = run('好的\n<tool_call>\n{"name": "write", "argu')
    assert calls == [] and shown == "好的"


def test_stream_ending_on_half_a_tag_leaves_no_residue():
    assert run("回答完了<tool_c")[0] == "回答完了"
    assert run("回答完了</tool")[0] == "回答完了"
    assert run("x <b")[0] == "x <b"  # 不像这几种标签的就是正文


def test_lone_opening_tag_in_prose_is_dropped():
    assert run("讲讲 <tool_call> 标签")[0] == "讲讲 标签"
    assert run("Call it as <function=write> with a path.")[0] == "Call it as with a path."
    assert run("结尾<tool_call>")[0] == "结尾"


def test_ordinary_angle_brackets_are_text():
    for s in ("a < b 且 c<d", "<b>粗体</b>", "x<=3, y>=2", "<functional>", "<tool_calls>"):
        assert run(s)[0] == s


def test_tags_inside_code_are_user_content():
    fenced = '示例：\n```xml\n<tool_call>\n{"name": "x", "arguments": {}}\n</tool_call>\n```\n就这样'
    assert run(fenced) == (fenced, [], fenced, "")
    tilde = "格式：\n~~~\n<function=write>\n<parameter=path>\na.md\n</parameter>\n</function>\n~~~"
    assert run(tilde)[0] == tilde and run(tilde)[1] == []
    inline = "用 `<tool_call>` 包住，再用 `</tool_call>` 结束；``<function=x>`` 也一样。"
    assert run(inline)[0] == inline


def test_real_call_after_a_code_block_is_still_extracted():
    text = "```\n<tool_call>\n```\n下面查一下。\n" + HERMES
    shown, calls, _, _ = run(text)
    assert calls == [("web_search", {"query": "上海天气"})] and shown == "```\n<tool_call>\n```\n下面查一下。"


def test_stray_backtick_does_not_hide_a_call_on_the_next_line():
    shown, calls, _, _ = run("单个 ` 反引号\n" + HERMES)
    assert calls and shown == "单个 ` 反引号"


def test_bare_function_without_wrapper():
    shown, calls, _, _ = run("好的\n<function=web_search>\n<parameter=query>\n北京\n</parameter>\n</function>\n</tool_call>")
    assert calls == [("web_search", {"query": "北京"})] and shown == "好的"
    shown, calls, _, _ = run("好的<function=device__list></function>")  # 行中间、紧跟 </function>：也是调用
    assert calls == [("device__list", {})] and shown == "好的"


def test_batches_and_drifted_forms():
    two = "<tool_call>\n<function=a>\n<parameter=x>\n1\n</parameter>\n</function>\n<function=b>\n<parameter=y>\n[\"p\", \"q\"]\n</parameter>\n</function>\n</tool_call>"
    assert run(two)[1] == [("a", {"x": 1}), ("b", {"y": ["p", "q"]})]
    seq = HERMES + "\n" + HERMES.replace("上海", "北京")
    assert [c[1]["query"] for c in run(seq)[1]] == ["上海天气", "北京天气"]
    # Strata 语料：调用名写成 <parameter=NAME>
    assert run("<tool_call>\n<parameter=write>\n<parameter=path>\na.md\n</parameter>\n</tool_call>")[1] == [("write", {"path": "a.md"})]
    # 上一个 <tool_call> 没闭合就开了下一个
    assert [c[0] for c in run('<tool_call>{"name": "a", "arguments": {}}\n<tool_call>{"name": "b", "arguments": {}}</tool_call>')[1]] == ["a", "b"]
    # 参数是 JSON 字符串、{"function": {...}} 包装、列表
    assert parse_body('{"name": "a", "arguments": "{\\"x\\": 2}"}') == [("a", {"x": 2})]
    assert parse_body('[{"function": {"name": "a", "arguments": {}}}, {"name": "b", "parameters": {"k": "v"}}]') == [("a", {}), ("b", {"k": "v"})]


def test_parameter_values_keep_inner_markup():
    shown, calls, _, _ = run("<tool_call>\n<function=write>\n<parameter=content>\n<b>hi</b> a<b\n</parameter>\n</function>\n</tool_call>")
    assert calls == [("write", {"content": "<b>hi</b> a<b"})] and shown == ""


def test_plain_reply_is_untouched():
    text = "今天上海多云，9 到 19℃。\n\n- 早晚偏凉\n- 白天回暖\n"
    assert run(text) == (text, [], text, "")  # 结尾的换行也照常推出（推流和入库要一致）
    assert not InlineCalls.parse(text).stripped


def test_real_strata_split_of_a_written_closer():
    # daheng Strata 实测分片：<tool_call> 是一个特殊 token 整块到，模型用普通字写的 </tool_call> 拆成四片。
    # 旧逻辑等整个标记出现才停推，前三片 "</"、"tool"、"_call" 已经推到端上（气泡里留下 "</tool_call"）
    pieces = ["好的，", "我查", "一下", "。", "</", "tool", "_call", ">", "\n\n", "稍等。"]
    p = InlineCalls()
    shown = [p.feed(x) for x in pieces] + [p.finish()]
    assert all(clean(x) and "</" not in x for x in shown) and "".join(shown) == "好的，我查一下。\n\n稍等。"
    code = ["在", "文本", "里", "吐", " `", "<tool_call>", '{"', "name", '":', ' "', "f", '"}}</', "tool", "_call", ">`", " ", "这样的"]
    p = InlineCalls()
    assert "".join(p.feed(x) for x in code) + p.finish() == "".join(code)  # 同一种拆法出现在行内代码里：原样保留


def test_streamed_text_never_contains_markup():
    text = ("我先查时间，再搜天气。\n\n" + QWEN + "\n" + HERMES + "\n</tool_call>")
    for chunks in _splits(text):
        p = InlineCalls()
        pieces = [p.feed(c) for c in chunks] + [p.finish()]
        assert all(clean(x) for x in pieces) and "".join(pieces) == "我先查时间，再搜天气。"
