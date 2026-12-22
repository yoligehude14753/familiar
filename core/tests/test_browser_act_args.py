# 浏览器工具参数纠正（T9 / T3 连跑实测）：本机 Qwen 把 browser.act 的 actions 整段写成一串字符串、后面还粘着 intent，
# 工具回 AttributeError: 'str' object has no attribute 'get'，一步都点不了。
# 跑：uv run pytest tests/test_browser_act_args.py
from pam.browser.agent import ACT, OBSERVE, bad_args, fix_args


def test_stringified_actions_with_trailing_intent_recovered():
    raw = {"actions": '[{"kind": "fill", "ref": "f1e18", "text": "微信账号被封怎么申诉解封"}], "intent": "输入问题"}', "tab": "t4"}
    a = fix_args(ACT, raw)
    assert a == {"tab": "t4", "intent": "输入问题", "actions": [{"kind": "fill", "ref": "f1e18", "text": "微信账号被封怎么申诉解封"}]}
    assert bad_args(ACT, a) is None and isinstance(raw["actions"], str)  # 不改调用方的原参数


def test_clean_stringified_array_single_object_and_flat_action():
    assert fix_args(ACT, {"tab": "t1", "intent": "点", "actions": '[{"kind":"click","ref":"e3"}]'})["actions"] == [{"kind": "click", "ref": "e3"}]
    assert fix_args(ACT, {"tab": "t1", "intent": "点", "actions": {"kind": "click", "ref": "e3"}})["actions"] == [{"kind": "click", "ref": "e3"}]
    assert fix_args(ACT, {"tab": "t1", "intent": "点", "actions": '{"kind":"click","ref":"e3"}'})["actions"] == [{"kind": "click", "ref": "e3"}]
    flat = fix_args(ACT, {"tab": "t1", "kind": "fill", "ref": "e9", "text": "杭州东"})
    assert flat == {"tab": "t1", "actions": [{"kind": "fill", "ref": "e9", "text": "杭州东"}], "intent": "操作页面"}


def test_well_formed_untouched_and_garbage_reported_in_words():
    ok = {"tab": "t1", "intent": "点搜索", "actions": [{"kind": "click", "ref": "e3"}]}
    assert fix_args(ACT, ok) == ok and bad_args(ACT, ok) is None
    bad = fix_args(ACT, {"tab": "t1", "intent": "点", "actions": "点一下搜索按钮"})
    assert "actions 要是数组" in bad_args(ACT, bad)
    assert "actions 要是数组" in bad_args(ACT, {"tab": "t1", "intent": "点", "actions": ["click"]})
    assert fix_args(OBSERVE, {"tab": "t1", "fields": '["text", "href"]'})["fields"] == ["text", "href"]
    assert bad_args(OBSERVE, {"tab": "t1", "fields": ["text"]}) is None
