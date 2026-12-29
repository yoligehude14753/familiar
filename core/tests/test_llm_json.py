# 从模型文字里取 JSON 与解析失败重问（pam.llm_json，W4「收成一套」）：只做确定性的，不调模型。
# 两块：
#   1. 取 JSON：旧的 5 套（llm.extract_json、pipeline.parse_result、phone_vision.first_object / parse_action、phone_knowledge._first_object）的现有用例逐条钉在新实现上，再加边界；
#   2. 重问：Policy / Retrier / parse_with_retry 的次数、带不带错误、换不换模型、退避、call 抛错；以及 KindCfg.retry 新增的 feedback / switch_model 字段。
# 跑：测试只在 daheng 上跑（ops/release/tools/remote_test.sh core，DT_PYTEST="tests/test_llm_json.py"）。
from __future__ import annotations

import json

import pytest

from faithful import faithful
from pam.model import llm_json, llm_kinds as lk
from pam.phone import phone_knowledge, phone_vision
from pam.model.llm import LLMClient, LLMError
from pam.model.llm_json import Outcome, Policy, Retrier, Try, extract, loads, parse_with_retry, policy
from pam.jobs.pipeline import parse_result

SC = {"type": "object", "properties": {"opportunities": {"type": "array", "items": {"type": "string"}}}, "required": ["opportunities"]}
SCORE = {"type": "object", "properties": {"score": {"type": "integer"}}, "required": ["score"]}


# ---------- 1a. 旧 llm.extract_json 的用例（已删的旧入口），样例原样搬到 llm_json.extract ----------
def test_extract_legacy_cases():
    assert extract('{"key": "value"}') == {"key": "value"}
    assert extract("```json\n{\"a\": 1}\n```") == {"a": 1}
    assert extract('Sure! {"x": 99}') == {"x": 99}
    assert extract('{"a": "x\\"}y"}') == {"a": 'x"}y'}
    assert extract("[1, 2]") == [1, 2]  # 整段数组：旧实现认
    assert extract('结果 {"o": ["含}括号"]} 尾巴 {"z": 1}') == {"o": ["含}括号"]}  # 第一个配对完整的
    assert extract("[注] {\"a\": 1}") == {"a": 1}  # 前面配不上的 [ 跳过
    assert extract('{"a": 1} 后面还有 }') == {"a": 1}


@pytest.mark.parametrize("bad", ["", "   ", "not json at all", "没有括号"])
def test_extract_unparsable_returns_none(bad):
    assert extract(bad) is None  # 旧入口取不到抛 ValueError；llm_json.extract 返回 None，chat_json 的 _reply_json 再按旧语义抛错


def test_extract_scalar_whole_text():
    assert extract("42") is None and extract('"hi"') is None and extract("null") is None  # extract 只取对象 / 数组；整段标量由 chat_json 的 _reply_json 按旧语义返回


# ---------- 1b. pipeline.parse_result（test_pipelines 里的用例；抠 JSON 那一步换成 extract，其余整理不变） ----------
def test_legacy_parse_result_cases():
    assert parse_result('["a", "b"]', SC) == {"opportunities": ["a", "b"]}  # 裸列表
    assert parse_result('好的，结果如下：\n```json\n{"opportunities": ["x"]}\n```\n以上。', SC) == {"opportunities": ["x"]}
    assert parse_result('结果 {"opportunities": ["含}括号"]} 尾巴 {"z": 1}', SC) == {"opportunities": ["含}括号"]}
    assert parse_result("我没什么想说的。", SC) is None
    assert parse_result("", SC) is None
    # 伪 finish_step 调用 / 信封
    assert parse_result('{"name": "finish_step", "arguments": "{\\"opportunities\\": [\\"s\\"]}"}', SC) == {"opportunities": ["s"]}
    assert parse_result('<tool_call>{"name": "pam.finish_step", "arguments": {"opportunities": ["h"]}}</tool_call>', SC) == {"opportunities": ["h"]}


def test_parse_result_now_tolerates_single_quotes_and_trailing_comma():
    assert parse_result("{'opportunities': ['x',],}", SC) == {"opportunities": ["x"]}


# ---------- 1c. 旧 phone_vision.first_object / phone_knowledge._first_object 的用例，样例搬到 extract(want="object") ----------
def test_first_object_cases():
    def fo(text, repair=False):
        return extract(text, want="object", repair=repair)

    assert fo('{"action": "tap", "x": 1}') == {"action": "tap", "x": 1}
    assert fo('好，我来点：\n```json\n{"action": "back"}\n```') == {"action": "back"}  # 代码块 + 前后有话
    assert fo('{"action": "done", "answer": "第一行\n第二行"}') == {"action": "done", "answer": "第一行\n第二行"}  # 字符串里直接换行
    assert fo('{"action": "tap", "x": 1,}') == {"action": "tap", "x": 1}  # 尾逗号
    assert fo('{"a": 1,\n}') == {"a": 1}
    assert fo('[1,2] {"action": "home"}') == {"action": "home"}  # 数组不是对象，接着往后找
    assert fo('{坏的} {"action": "wait", "ms": 300}') == {"action": "wait", "ms": 300}  # 第一个配平但解析不了，换下一个
    assert fo('{"a": "}"} {"b": 2}') == {"a": "}"}  # 字符串里的括号不算
    assert fo("没有 JSON") is None and fo("") is None
    assert fo('{"action": "tap", "x"') is None  # 截断：不 repair 就是没有
    assert fo('{"action": "type", "text": "你好', repair=True) == {"action": "type", "text": "你好"}  # repair：补引号和括号
    assert fo('{"action": "tap", "x": 5, "y"', repair=True) == {"action": "tap", "x": 5}  # 断在半个成员上，退回最后一个逗号
    assert fo('{"a": [1, 2', repair=True) == {"a": [1, 2]}  # 数组也补
    assert fo('{"a": 1} {"b": 2', repair=True) == {"a": 1}  # 有完整的就不 repair


def test_extract_object_empty_inputs():
    assert extract("", want="object") is None
    assert extract('前言 {"action": "back"}', want="object") == {"action": "back"}


def test_parse_action_still_works_on_top_of_extract():
    pa = phone_vision.parse_action
    assert pa('{"action":"open_link","uri":"xhsdiscover://user/me"}', 720, 1600)["uri"] == "xhsdiscover://user/me"
    assert pa('<think>想一想 {不是 JSON}</think>{"action": "back"}')["action"] == "back"
    a = pa('{"action": "tap", "x": 500, "y": 300, "thought": "点它"}', 1000, 1000)
    assert a and a["action"] == "tap" and a["thought"] == "点它"
    assert pa("click(x=500, y=300)", 1000, 1000)["action"] == "tap"  # 没有 JSON 认函数写法
    assert pa("{'action': 'back',}")["action"] == "back"  # 单引号 + 尾逗号（新）
    assert pa('{"action": "type", "text": "你好', 0, 0)["action"] == "type"  # 断在半截的 type 补全后接受
    assert pa('{"action": "done", "answer": "做完了') is None  # 断在半截的 done 内容不全，重问
    assert pa("") is None and pa("我不知道") is None
    assert pa('{"name": "mobile_use", "arguments": "{\\"action\\": \\"back\\"}"}')["action"] == "back"  # arguments 是字符串


# ---------- 1d. 新的边界 ----------
def test_extract_basic_shapes():
    assert extract('{"a": 1}') == {"a": 1}
    assert extract('[{"a": 1}, {"b": 2}]') == [{"a": 1}, {"b": 2}]
    assert extract('[{"a": 1}, {"b": 2}]', want="object") == {"a": 1}  # 只要对象：从数组里取第一个对象
    assert extract("[1, 2, 3]", want="object") is None
    assert extract('{"a": {"b": [1, {"c": 2}]}}') == {"a": {"b": [1, {"c": 2}]}}


def test_extract_never_raises_and_rejects_non_text():
    for bad in (None, 0, 3.5, b'{"a": 1}', ["x"], {"a": 1}, "", " \n ", "{", "}", "[", "]{", "{{{{", "}{", '"'):
        assert extract(bad) is None or isinstance(extract(bad), (dict, list))
    assert extract(None) is None and extract({"a": 1}) is None and extract("") is None
    assert extract("{") is None and extract("}{") is None and extract("[}") is None


def test_extract_scalars_are_not_objects():
    assert extract("42") is None and extract('"x"') is None and extract("null") is None and extract("true") is None


def test_extract_fences():
    assert extract("```\n{\"a\": 1}\n```") == {"a": 1}
    assert extract("```JSON\n{\"a\": 1}\n```") == {"a": 1}
    assert extract("```json5\n{\"a\": 1}\n```") == {"a": 1}
    assert extract("第一块：\n```\n不是 json\n```\n第二块：\n```json\n{\"b\": 2}\n```") == {"b": 2}  # 第一块解析不了，看后面的
    assert extract("```json\n{\"a\": 1,\n```") is None or extract("```json\n{\"a\": 1,\n```") == {"a": 1}  # 围栏里是半截：不抛错
    assert extract('```json\n{"a": 1}') == {"a": 1}  # 围栏没关
    assert extract('说明 ```{"a": 1}``` 完') == {"a": 1}  # 围栏里直接就是对象，没换行


def test_extract_think_blocks():
    assert extract('<think>先想想 {"x": 1}</think>\n{"a": 2}') == {"a": 2}  # 想的过程里的括号不算
    assert extract('<think>{"x": 1}</think>') is None  # 只有思考块，不能把里面的 JSON 当成最终结果
    assert extract("<think>\n多行\n{不是}\n</think>[1]") == [1]
    assert extract('<think>没写完 {"a": 1}') == {"a": 1}  # think 没关：不去掉，照常找


def test_extract_python_and_single_quote_styles():
    assert extract("{'a': 'x', 'b': [1, 2]}") == {"a": "x", "b": [1, 2]}
    assert extract("{'a': True, 'b': None, 'c': False}") == {"a": True, "b": None, "c": False}
    assert extract("{'say': 'it\\'s fine'}") == {"say": "it's fine"}
    assert extract("{'say': 'he said \"hi\"'}") == {"say": 'he said "hi"'}
    assert extract('{"a": "it\'s", "b": \'x\'}') == {"a": "it's", "b": "x"}  # 双引号字符串里的撇号不动
    assert extract('{"a": [1, 2,], "b": {"c": 3,},}') == {"a": [1, 2], "b": {"c": 3}}
    assert extract('{"a": "有逗号 , } 的字符串",}') == {"a": "有逗号 , } 的字符串"}  # 字符串里的 ,} 不被当成尾逗号
    assert extract('{"a": "True", "b": "None"}') == {"a": "True", "b": "None"}  # 字符串里的 True 不改


def test_extract_numbers_and_literals_untouched():
    assert extract('{"n": 1e5, "m": -2.5E-3, "t": true, "z": null}') == {"n": 1e5, "m": -2.5e-3, "t": True, "z": None}
    assert extract("{'n': 1e5, 'e5': 3}") == {"n": 1e5, "e5": 3}


def test_extract_strings_with_newlines_and_escapes():
    assert extract('{"a": "x\ny"}') == {"a": "x\ny"}
    assert extract('{"a": "tab\there"}') == {"a": "tab\there"}
    assert extract('{"a": "\\u4f60\\u597d"}') == {"a": "你好"}
    assert extract('{"a": "back\\\\slash"}') == {"a": "back\\slash"}
    assert extract('前 {"a": "引号\\" 和 } 括号"} 后') == {"a": '引号" 和 } 括号'}


def test_extract_skips_unparseable_candidates():
    assert extract('{不是} {"a": 1}') == {"a": 1}
    assert extract('{"a": } {"b": 2}') == {"b": 2}
    assert extract("f(x) = {n} 然后 [1, 2]") == [1, 2]
    assert extract("[注] 见 [1] {\"a\": 1}") == [1]  # 想要任意 JSON：第一个能解析的就是 [1]（旧 extract_json 同）
    assert extract("[注] 见 [1] {\"a\": 1}", want="object") == {"a": 1}
    assert extract('{"outer": {oops} }') is None  # 里面是坏的，外面也解析不了
    assert extract('{"outer": 1, {"inner": 2}') == {"inner": 2}  # 外层没配平，内层完整


def test_extract_first_bracket_to_last_bracket_fallback():
    # 字符串里有单引号包着的双引号，配平扫描会错位；最后「第一个括号到最后一个括号」整段兜住
    assert extract("""{'a': 'x"y', 'b': 1}""") == {"a": 'x"y', "b": 1}
    assert extract("说：{'a': 'x\"{', 'b': 1} 完") == {"a": 'x"{', "b": 1}


def test_extract_repair_truncated():
    assert extract('{"a": 1, "b": "te') is None
    assert extract('{"a": 1, "b": "te', repair=True) == {"a": 1, "b": "te"}
    assert extract('{"a": 1, "b"', repair=True) == {"a": 1}
    assert extract('{"a": 1, "b":', repair=True) == {"a": 1}
    assert extract('{"a": 1,', repair=True) == {"a": 1}
    assert extract('{"a": {"b": "c', repair=True) == {"a": {"b": "c"}}
    assert extract('{"a": [1, 2, {"b": 3', repair=True) == {"a": [1, 2, {"b": 3}]}
    assert extract('```json\n{"a": 1, "b": [1,', repair=True) == {"a": 1, "b": [1]}
    assert extract('{"a": tr', repair=True) is None  # 补不出来就是没有
    assert extract('{"a": 1} {"b": 2', repair=True) == {"a": 1}
    assert extract("[1, 2, ", repair=True) == [1, 2]
    assert extract("[1, 2, ", repair=True, want="object") is None


def test_extract_many_open_braces_is_bounded():
    text = "{" * 20000 + "没有结尾"
    assert extract(text) is None  # 不会卡死（起始括号最多试 MAX_STARTS 个）
    assert extract("{" * 3000 + '{"a": 1}') == {"a": 1} or extract("{" * 3000 + '{"a": 1}') is None


def test_extract_large_valid_document():
    big = {"items": [{"i": i, "t": "文" * 20} for i in range(3000)]}
    assert extract("结果：" + json.dumps(big, ensure_ascii=False) + " 完") == big


def test_extract_same_input_same_output_as_parse_result():
    text = "好的：\n```json\n{'action': 'tap', 'x': 3,}\n```"
    want = {"action": "tap", "x": 3}
    assert extract(text) == want == extract(text, want="object")
    assert parse_result(text, {"type": "object"}) == want


def test_loads_lenient():
    assert loads('{"a": 1,}') == {"a": 1} and loads("[1, 2,]") == [1, 2] and loads("{'a': 1}") == {"a": 1} and loads('"s"') == "s"
    assert loads('{"a": "x\ny"}') == {"a": "x\ny"}
    with pytest.raises(ValueError):
        loads("{不是}")
    with pytest.raises(json.JSONDecodeError):
        loads("")


# ---------- 2a. Policy / policy() ----------
def test_policy_defaults_and_merge():
    d = Policy(max=1, feedback=True)
    assert policy(None, d) is d and policy(lk.Retry(), d) == d  # 没配置 = 调用点现状
    assert policy(lk.Retry(max=0), d).max == 0 and policy(lk.Retry(max=3), d).max == 3
    assert policy(lk.Retry(feedback=False), d).feedback is False and policy(lk.Retry(switch_model=True), d).switch_model is True
    assert policy(lk.Retry(backoff_s=2.0), d) == Policy(max=1, backoff_s=2.0, feedback=True)


def test_kind_retry_new_fields_parse_and_report(tmp_path):
    from pam.base import design

    saved = (dict(lk._defaults), dict(lk._notes), lk._version, set(lk._warned), dict(design._state))
    try:
        design.configure(tmp_path / "design")
        c = lk.register("demo.jsonretry", {"retry": {"max": 2, "feedback": False, "switch_model": True}})
        assert (c.retry.max, c.retry.feedback, c.retry.switch_model) == (2, False, True)
        assert c.to_dict()["retry"] == {"max": 2, "backoff_s": None, "feedback": False, "switch_model": True}
        bad = lk.register("demo.jsonbad", {"retry": {"max": 1, "feedback": "yes", "switch_model": 1}})
        assert (bad.retry.max, bad.retry.feedback, bad.retry.switch_model) == (1, None, None)  # 不是 true / false 的忽略
        plain = lk.register("demo.jsonplain", {"retry": {"max": 1}})
        assert plain.to_dict()["retry"] == {"max": 1, "backoff_s": None}  # 没配置的新字段不出现，已有的展示 / 比对不变
        assert not hasattr(lk.Retry(), "on")  # 整次调用重试的 on 归 call_retry，形状重问没有
    finally:
        lk._defaults.clear(); lk._defaults.update(saved[0])
        lk._notes.clear(); lk._notes.update(saved[1])
        lk._version = saved[2] + 1
        lk._warned.clear(); lk._warned.update(saved[3])
        design._state.update(saved[4])
        lk._cache.update(pol=None, version=-1, cfgs={})


# ---------- 2b. Retrier ----------
async def test_retrier_counts_and_feedback():
    rt = Retrier(Policy(max=2, feedback=True))
    f1 = await rt.again(["缺 score"], "坏输出", lambda e: "改：" + ";".join(e))
    assert f1 == [{"role": "assistant", "content": "坏输出"}, {"role": "user", "content": "改：缺 score"}]
    assert await rt.again(["x"], None, lambda e: "再改") == [{"role": "user", "content": "再改"}]  # 没有上一次的输出就只带提示
    assert await rt.again(["x"], "y", lambda e: "") is None  # 用完了
    assert await Retrier(Policy(max=0)).again(["x"], "y", lambda e: "") is None
    assert await Retrier(Policy(max=1, feedback=False)).again(["x"], "y", lambda e: "不该出现") == []  # 不带错误：原样再问
    long = await Retrier(Policy(max=1)).again(["x"], "字" * 9000, lambda e: "p")
    assert len(long[0]["content"]) == 4000


async def test_retrier_backoff_doubles(monkeypatch):
    waited: list[float] = []

    async def fake_sleep(s):
        waited.append(s)

    monkeypatch.setattr(llm_json.asyncio, "sleep", fake_sleep)
    rt = Retrier(Policy(max=3, backoff_s=1.5))
    for _ in range(3):
        assert await rt.again(["e"], "o", lambda e: "p") is not None
    assert waited == [1.5, 3.0, 6.0]


# ---------- 2c. parse_with_retry ----------
def scripted(*replies):
    """一个按顺序吐回复的 call；记下每次收到的 Try。"""
    q, seen = list(replies), []

    async def call(t: Try):
        seen.append(t)
        r = q.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    return call, seen


async def test_retry_first_try_ok_no_second_call():
    call, seen = scripted('{"score": 7}', "不该被问")
    out = await parse_with_retry(call, SCORE)
    assert out.ok and out.data == {"score": 7} and out.attempts == 1 and len(seen) == 1 and seen[0].fix == [] and seen[0].n == 0


async def test_retry_default_is_one_repair_with_feedback():
    call, seen = scripted("不是 JSON", '{"score": 7}')
    out = await parse_with_retry(call, SCORE)
    assert out.ok and out.data == {"score": 7} and out.attempts == 2
    fix = seen[1].fix
    assert fix[0] == {"role": "assistant", "content": "不是 JSON"} and fix[1]["role"] == "user" and "不符合 schema" in fix[1]["content"] and "没有交出可解析" in fix[1]["content"]
    assert seen[1].n == 1 and seen[1].switch is False and seen[1].prev == "不是 JSON" and seen[1].errs


async def test_retry_schema_errors_are_fed_back_and_exhaust():
    call, seen = scripted('{"score": "七"}', '{"score": "八"}', "不该被问")
    out = await parse_with_retry(call, SCORE)
    assert not out.ok and out.attempts == 2 and len(seen) == 2 and out.data == {"score": "八"} and out.reply == '{"score": "八"}'
    assert "score" in seen[1].fix[1]["content"] and '"score"' in seen[1].fix[1]["content"]  # 错在哪 + 形状（skeleton）


async def test_retry_max_zero_never_asks_twice():
    call, seen = scripted("坏", "不该被问")
    out = await parse_with_retry(call, SCORE, lk.Retry(max=0))
    assert not out.ok and out.attempts == 1 and len(seen) == 1


async def test_retry_max_from_cfg_overrides_default():
    call, seen = scripted("坏", "坏", "坏", '{"score": 1}')
    out = await parse_with_retry(call, SCORE, lk.Retry(max=3), default=Policy(max=1))
    assert out.ok and out.attempts == 4 and [t.n for t in seen] == [0, 1, 2, 3]
    assert [m["content"] for m in seen[3].fix if m["role"] == "assistant"] == ["坏"]  # 每次带的是「上一次」的输出，不累加


async def test_retry_without_feedback_asks_plain_again():
    call, seen = scripted("坏", '{"score": 2}')
    out = await parse_with_retry(call, SCORE, lk.Retry(feedback=False))
    assert out.ok and seen[1].fix == []


async def test_retry_switch_model_runs_a_fresh_chain():
    call, seen = scripted("坏", "坏", '{"score": 3}')
    out = await parse_with_retry(call, SCORE, default=Policy(max=1, switch_model=True))
    assert out.ok and out.attempts == 3
    assert [(t.n, t.switch, bool(t.fix)) for t in seen] == [(0, False, False), (1, False, True), (2, True, False)]  # 换模型那一次从头来，不带上一次的话
    call, seen = scripted("坏", "坏", "坏", "坏", "不该被问")
    out = await parse_with_retry(call, SCORE, default=Policy(max=1, switch_model=True))
    assert not out.ok and out.attempts == 4 and [t.switch for t in seen] == [False, False, True, True]
    assert seen[3].fix and not seen[2].fix  # 换了模型之后还是带错误修一次
    call, seen = scripted("坏", "不该被问")
    assert not (await parse_with_retry(call, SCORE, default=Policy(max=0, switch_model=True))).ok and len(seen) == 1  # max=0 时不换


async def test_retry_custom_parse_check_shown_prompt():
    call, seen = scripted(("raw1", None), ("raw2", {"score": 5}))

    async def c(t):
        return await call(t)

    out = await parse_with_retry(c, parse=lambda r: r[1], check=lambda d: [] if d else ["空"], shown=lambda r: r[0], prompt=lambda errs: "改：" + errs[0])
    assert out.ok and out.data == {"score": 5} and seen[1].fix == [{"role": "assistant", "content": "raw1"}, {"role": "user", "content": "改：空"}]


async def test_retry_parse_raising_value_error_goes_into_prompt_and_outcome():
    def parse(s):
        v = extract(s)
        if v is None:
            raise ValueError("没取到")
        return v

    call, seen = scripted("没有 JSON", "还是没有")
    out = await parse_with_retry(call, parse=parse)
    assert not out.ok and isinstance(out.exc, ValueError) and "不是合法 JSON" in seen[1].fix[1]["content"]
    call, _ = scripted("没有 JSON", '{"a": 1}')
    assert (await parse_with_retry(call, parse=parse)).data == {"a": 1}


async def test_retry_reply_objects_with_text_attribute():
    class R:
        def __init__(self, text):
            self.text = text

    call, _ = scripted(R("废话"), R('{"score": 9}'))
    out = await parse_with_retry(call, SCORE)
    assert out.ok and out.data == {"score": 9}


async def test_retry_first_reply_already_in_hand():
    call, seen = scripted('{"action": "back"}')
    out = await parse_with_retry(call, first='{"action": "look"}', first_errs=["look nudge"], prompt=lambda e: "用元素表",
                                 parse=lambda s: extract(s, want="object"), check=lambda d: [] if d and d.get("action") else ["无动作"])
    assert out.ok and out.data == {"action": "back"} and len(seen) == 1 and out.attempts == 2
    assert seen[0].fix == [{"role": "assistant", "content": '{"action": "look"}'}, {"role": "user", "content": "用元素表"}]
    call, seen = scripted("不该被问")
    out = await parse_with_retry(call, first='{"action": "look"}', first_errs=["x"], retry=lk.Retry(max=0), prompt=lambda e: "p")
    assert not out.ok and seen == [] and out.reply == '{"action": "look"}'  # 配了不重试：原回复照走，不再问
    call, seen = scripted("不该被问")
    out = await parse_with_retry(call, first='{"a": 1}')  # 给了 first、没说它不合格：合格就不问
    assert out.ok and seen == [] and out.attempts == 1


async def test_call_errors_always_propagate_from_parse_with_retry():
    """调用本身抛错一律往外抛（整次重试归 kind_call.attempts / call_retry）；解析失败才按 retry.max 重问。"""
    for kind in ("upstream", "timeout", "auth"):
        call, seen = scripted(LLMError("boom", status=500, kind=kind), "不该被问")
        with pytest.raises(LLMError):
            await parse_with_retry(call, SCORE, lk.Retry(max=3))
        assert len(seen) == 1
    call, seen = scripted("不是 JSON", '{"score": 4}')
    out = await parse_with_retry(call, SCORE, lk.Retry(max=1))
    assert out.ok and len(seen) == 2


# ---------- 2d. 接上的调用点 ----------
def fake_client(replies):
    """不连网的 LLMClient：chat 按顺序吐文字，记下收到的消息。"""
    c = object.__new__(LLMClient)
    seen = []

    async def chat(messages, **kw):
        seen.append(list(messages))
        from pam.model.llm import LLMResult

        return LLMResult(text=replies.pop(0))

    c.chat = faithful(chat, c.chat)
    return c, seen


MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]


async def test_chat_json_fenced_and_chatty_reply_parses_without_retry():
    c, seen = fake_client(['好的，结果如下：\n```json\n{"ok": 7}\n```\n以上。'])
    assert await c.chat_json(list(MSGS), role="feed") == {"ok": 7} and len(seen) == 1


async def test_chat_json_non_json_reask_carries_parse_error():
    c, seen = fake_client(["没有 JSON", '{"ok": 2}'])
    assert await c.chat_json(list(MSGS), role="feed") == {"ok": 2}
    assert len(seen) == 2 and "不是合法 JSON" in seen[1][-1]["content"]


async def test_chat_json_retry_once_with_feedback_then_ok():
    c, seen = fake_client(["不是 JSON", '{"ok": 1}'])
    assert await c.chat_json(list(MSGS), role="feed") == {"ok": 1}
    assert len(seen) == 2 and seen[1][-2] == {"role": "assistant", "content": "不是 JSON"} and "不是合法 JSON" in seen[1][-1]["content"]
    assert seen[0][0]["content"].endswith("不要任何解释或 Markdown 围栏。")


async def test_chat_json_second_failure_raises_value_error():
    c, seen = fake_client(["不是", "还不是", "不该被问"])
    with pytest.raises(ValueError):
        await c.chat_json(list(MSGS), role="feed")
    assert len(seen) == 2


async def test_chat_json_reads_retry_from_kind():
    saved = (dict(lk._defaults), dict(lk._notes), lk._version)
    try:
        lk.register("demo.chatjson0", {"retry": {"max": 0}})
        lk.register("demo.chatjson2", {"retry": {"max": 2}})
        c, seen = fake_client(["不是", "不该被问"])
        with pytest.raises(ValueError):
            await c.chat_json(list(MSGS), role="feed", kind="demo.chatjson0")
        assert len(seen) == 1
        c, seen = fake_client(["不是", "还不是", '{"ok": 3}'])
        assert await c.chat_json(list(MSGS), role="feed", kind="demo.chatjson2") == {"ok": 3} and len(seen) == 3
    finally:
        lk._defaults.clear(); lk._defaults.update(saved[0])
        lk._notes.clear(); lk._notes.update(saved[1])
        lk._version = saved[2] + 1
        lk._cache.update(pol=None, version=-1, cfgs={})


def test_old_json_entries_are_gone():
    # 旧入口全删：src 与 tests 里没有对它们的调用或定义；phone_vision 里没有 _loads
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    names = {"extract_json", "first_object", "_first_object"}
    bad = []
    for base in (root / "src", root / "tests"):
        for f in base.rglob("*.py"):
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names:
                    bad.append(f"{f}:{n.lineno} def {n.name}")
                if isinstance(n, ast.Call):
                    fn = n.func
                    nm = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
                    if nm in names and f.name != "test_ratchet_misc.py":
                        bad.append(f"{f}:{n.lineno} {nm}(")
    assert not bad, bad
    assert not hasattr(phone_vision, "_loads") and not hasattr(phone_vision, "first_object")
    assert isinstance(Outcome().ok, bool)


# ---------- 2e. 管线 / 工作流 / 手机操作器按 retry 配置重问 ----------
async def test_pipeline_retry_config_controls_repair_and_switch(app, fake_llm):
    from pam.jobs.pipeline import StepError, Workflow, obj

    sc = obj({"n": {"type": "integer"}})
    wf = Workflow(app, "demo")
    fake_llm.push('{"n": "x"}', '{"n": 2}')  # 默认：带错误修 1 次
    assert await wf.model("a", role="ideas_writer", task="t", schema=sc) == {"n": 2} and len(fake_llm.calls) == 2

    fake_llm.calls.clear(); fake_llm.queue.clear()
    fake_llm.push('{"n": "x"}', "不该被问")  # max=0：不修、不换模型，直接失败
    with pytest.raises(StepError):
        await wf.model("b", role="ideas_writer", task="t", schema=sc, retry=lk.Retry(max=0))
    assert len(fake_llm.calls) == 1

    fake_llm.calls.clear(); fake_llm.queue.clear()
    fake_llm.push('{"n": "x"}', '{"n": "y"}', "不该被问")  # switch_model=False：修 1 次后不再换回退模型从头来
    with pytest.raises(StepError):
        await wf.model("c", role="ideas_writer", task="t", schema=sc, retry=lk.Retry(switch_model=False))
    assert len(fake_llm.calls) == 2

    fake_llm.calls.clear(); fake_llm.queue.clear()
    fake_llm.push('{"n": "x"}', '{"n": "y"}', '{"n": "z"}', '{"n": 5}')  # 默认：修 1 次 + 换回退模型（那边也修 1 次）
    assert await wf.model("d", role="ideas_writer", task="t", schema=sc) == {"n": 5} and len(fake_llm.calls) == 4

    fake_llm.calls.clear(); fake_llm.queue.clear()
    fake_llm.push('{"n": "x"}', '{"n": 6}')  # feedback=False：原样再问，不带上一次的输出和错误
    assert await wf.model("e", role="ideas_writer", task="t", schema=sc, retry=lk.Retry(feedback=False)) == {"n": 6}
    assert len(fake_llm.calls[1]["messages"]) == 2  # 只有 system + user（带了错误会是 4 条）


async def test_workflow_structured_uses_the_same_retry_rules(app, fake_llm):
    from pam.workflows import StepFailed

    fake_llm.push("不是 JSON", '{"score": "七"}')
    with pytest.raises(StepFailed) as e:
        await app.workflows._structured("给 A 打分", "A 大约 7 分", SCORE, None, "s1")
    assert "schema" in str(e.value) and len(fake_llm.calls) == 2
    assert fake_llm.calls[1]["messages"][-2] == {"role": "assistant", "content": "不是 JSON"} and "只交这个 JSON 对象" in fake_llm.calls[1]["messages"][-1]["content"]
    fake_llm.calls.clear(); fake_llm.queue.clear()
    fake_llm.push('{"score": 7}')
    assert await app.workflows._structured("给 A 打分", "A 大约 7 分", SCORE, None, "s1") == {"score": 7} and len(fake_llm.calls) == 1


async def test_phone_reask_uses_parse_with_retry(app, fake_llm):
    from types import SimpleNamespace

    g = SimpleNamespace(session_id="s", calls=0)
    fake_llm.push('好的：{"action": "tap", "ref": "@e3"}')
    got = await phone_knowledge._reask(app, g, "系统提示", [{"role": "user", "content": "屏幕"}], '{"action": "look"}', "用元素表", 400, "look nudge")
    assert got == {"text": '好的：{"action": "tap", "ref": "@e3"}', "action": {"action": "tap", "ref": "@e3"}} and g.calls == 1
    sent = fake_llm.calls[0]["messages"]
    assert sent[-2:] == [{"role": "assistant", "content": '{"action": "look"}'}, {"role": "user", "content": "用元素表"}] and sent[0]["role"] == "system"
    fake_llm.push("没有动作", "不该被问")  # 重问还是拿不到动作：None（照原回复走），只退回 1 次
    assert await phone_knowledge._reask(app, g, "s", [], '{"action": "look"}', "p", 400, "x") is None and len(fake_llm.calls) == 2


def test_extract_recovers_qwen_dropped_leading_brace():
    assert extract('"outcome": "no_change"}') == {"outcome": "no_change"}
    assert extract('"proposals": []}\n以上', want="object") == {"proposals": []}
    assert extract('"not valid json') is None
    assert extract('"outcome": "no_change",}') is None  # trailing comma rejected by strict json.loads
    assert extract('"outcome": "no_change"}', want="list") is None
