# CORE-066：判官的残缺输出以前被 coerce_shape 的「字符串 → 对象」补全静默变成合法 quiet
# （coerce_shape('quiet', JUDGE, fill=True) → {'exit': 'quiet', 'reason': '', 'topic': ''}，校验通过，判官「不出声」），
# 用户永远看不到本该提醒的事。现在判官类步骤（Workflow._check 的 kind == "judge"）走严格模式：
# 对象里带枚举「决定」字段时不用一个词把它补成合法结论，字符串原样返回交给 validate 报「类型应为 object」，
# 走既有的带错误重问；写手及不带枚举的纯自由文本对象照旧容错。
import pytest
from conftest import finish

from pam.initiative.proactive_triggers import JUDGE
from pam.jobs.pipeline import StepError, Workflow, coerce_shape, obj, S, validate

# 判官 schema 的三个必填字段：exit 是「决定」，reason / topic 是随决定一起交的说明
DECISION = ["exit", "reason", "topic"]


def _check(data, schema, allow_no_change=False, kind="writer"):
    """._check 不看 self（纯函数）：单测直接给 None，不用起一个真 Workflow。"""
    return Workflow._check(None, data, schema, allow_no_change, kind)


# ---------- ① 一个词不再变成合法 quiet ----------


def test_bare_string_is_not_filled_into_the_decision_field():
    out = coerce_shape("quiet", JUDGE, fill=True, strict_decision=True)
    assert out == "quiet"  # 原样返回，不再被补成 {'exit': 'quiet', 'reason': '', 'topic': ''}
    assert not isinstance(out, dict)
    errs = validate(out, JUDGE)
    assert errs and "object" in errs[0]  # 交给 validate 报类型不对 → 触发重试，而不是判官不出声


def test_bare_string_still_filled_when_not_strict():
    # 这条分支本身没删：非严格模式（写手 / 审稿类步骤）逐字节不变
    assert coerce_shape("quiet", JUDGE, fill=True) == {"exit": "quiet", "reason": "", "topic": ""}


# ---------- ② 完整对象照旧通过 ----------


def test_complete_object_passes_in_both_modes():
    ok = {"exit": "suggest", "reason": "他在等你确认会议时间", "topic": "确认周四的会", "weight": "useful"}
    assert validate(coerce_shape(ok, JUDGE, fill=True, strict_decision=True), JUDGE) == []
    assert validate(coerce_shape(dict(ok), JUDGE, fill=True), JUDGE) == []
    # 销售类派生字段照旧往下归一：严格模式不是「一律拒收」
    assert coerce_shape({**ok, "claim_ids": ["c1"]}, JUDGE, fill=True, strict_decision=True)["claim_ids"] == ["c1"]


# ---------- ③ 缺核心必填字段 → 校验错误，不补空串放行 ----------


@pytest.mark.parametrize("data", [
    {"reason": "看不出什么", "topic": "闲聊"},  # 缺 exit：不许替它定成 quiet
    {"exit": "quiet", "topic": "闲聊"},  # 缺 reason
    {"exit": "quiet", "reason": "看不出什么"},  # 缺 topic
])
def test_missing_required_field_is_a_validation_error(data):
    out = coerce_shape(data, JUDGE, fill=True, strict_decision=True)
    assert set(DECISION) - set(out)  # 严格模式没把缺的字段补出来
    assert validate(out, JUDGE)  # 报缺少必填字段


def test_illegal_enum_value_is_a_validation_error():
    out = coerce_shape({"exit": "maybe", "reason": "x", "topic": "y"}, JUDGE, fill=True, strict_decision=True)
    assert out["exit"] == "maybe"  # 不猜、不改写
    assert validate(out, JUDGE)


def test_strict_never_produces_empty_string_fills():
    # reason / topic 是 {"type": "string"}、没有 minLength：补成空串也能过校验，等于把残缺当完整——
    # 严格模式下一个词只能原样交回，绝不产出这种补全
    out = coerce_shape("notice", JUDGE, fill=True, strict_decision=True)
    assert out == "notice"
    assert "reason" not in str(out) and "topic" not in str(out)


# ---------- ④ 严格模式只补非关键数组字段 ----------


def test_strict_still_fills_required_arrays():
    schema = obj({"exit": {"type": "string", "enum": ["done", "quiet"]}, "reason": S, "topic": S,
                  "claims": {"type": "array", "items": S}}, DECISION + ["claims"])
    out = coerce_shape({"exit": "quiet", "reason": "x", "topic": "y"}, schema, fill=True, strict_decision=True)
    assert out["claims"] == [] and validate(out, schema) == []  # 「没有内容」不是「决定」：数组缺省照补


def test_strict_adds_no_optional_fields():
    out = coerce_shape({"exit": "quiet", "reason": "x", "topic": "y"}, JUDGE, fill=True, strict_decision=True)
    assert "claim_ids" not in out and "more" not in out and "say" not in out


# ---------- ⑤ 非严格模式（writer）行为不变 ----------


def test_writer_fill_behaviour_unchanged():
    assert coerce_shape("pass", obj({"verdict": {"type": "string", "enum": ["pass", "fail"]}})) == {"verdict": "pass"}
    assert coerce_shape("x", obj({"n": {"type": "integer"}, "s": S})) == "x"
    leads = obj({"verdicts": {"type": "array", "items": obj({"index": {"type": "integer"},
                                                            "verdict": {"type": "string", "enum": ["pass", "fail", "hold"]},
                                                            "reason": S}, ["index", "verdict"])}})
    out = coerce_shape({"verdicts": ["pass", "fail"]}, leads, fill=True)
    assert [(v["index"], v["verdict"]) for v in out["verdicts"]] == [(0, "pass"), (1, "fail")]
    assert validate(out, leads) == []


# ---------- 边界：没有枚举「决定」字段的自由文本对象照旧容错 ----------


def test_free_text_object_without_decision_enum_keeps_tolerance():
    # 审稿结论里 failing[] 这种「纯文本对象」补的是内容、不是决定，下游有各自的 fail-closed 规则：
    # 关系页审稿（kind="judge"）依赖这条，砍掉会让整步变成重试
    item = obj({"slug": S, "reason": S})
    assert coerce_shape("li-ming", item, fill=True, strict_decision=True) == {"slug": "li-ming", "reason": ""}


def test_decision_enum_is_blocked_at_any_depth():
    # more 里每一件也是判官的一份决定（必填 exit / reason / topic）：嵌套时严格模式同样生效
    out = coerce_shape({"exit": "done", "reason": "办完了", "topic": "取快递", "more": ["done"]}, JUDGE,
                       fill=True, strict_decision=True)
    assert out["more"] == ["done"] and validate(out, JUDGE)


# ---------- ⑥ 端到端：_check(kind="judge") 对残缺输出返回非空 errs ----------


def test_check_judge_kind_reports_residual_output():
    coerced, errs = _check("quiet", JUDGE, kind="judge")
    assert coerced == "quiet" and errs  # 不再是 errs == [] 的合法 quiet
    coerced, errs = _check({"exit": "quiet"}, JUDGE, kind="judge")
    assert errs and all("缺少必填字段" in e for e in errs)
    coerced, errs = _check({"exit": "quiet", "reason": "x", "topic": "y"}, JUDGE, kind="judge")
    assert errs == [] and coerced["exit"] == "quiet"  # 完整对象照旧通过（回归）


def test_check_writer_kind_keeps_the_old_tolerance():
    coerced, errs = _check("quiet", JUDGE, kind="writer")
    assert errs == [] and coerced == {"exit": "quiet", "reason": "", "topic": ""}


async def test_judge_model_step_retries_instead_of_going_quiet(app, fake_llm):
    """走一遍判官模型步骤：模型只交一个词 → 严格模式判不合格 → 带错误重问，最后按既有策略报步骤失败。
    以前这一步会拿到 {'exit': 'quiet'}，判官直接「不出声」。"""
    fake_llm.responder = lambda m, role, tools: finish(_value="quiet")
    wf = Workflow(app, "t")
    with pytest.raises(StepError) as ei:
        await wf.model("judge", role="chat", task="t", schema=JUDGE, kind="judge")
    assert "object" in str(ei.value)  # 报的是校验错误（类型应为 object），不是别的异常
    assert len(fake_llm.calls) >= 2  # 确实重问了，不是一次就收下
