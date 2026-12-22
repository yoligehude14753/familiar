# 回归：heartbeat-relationships 的 verify_pages 因 qwen 把 failing 交成字符串数组（"类型应为 object，实际 str"）整步失败。
from conftest import finish

from pam.jobs.pipeline import NO_CHANGE, Workflow, coerce_shape, obj, S, validate
from pam.mem.relationships import VERDICT

SCHEMA = obj({"verdicts": {"type": "array", "items": VERDICT}})


def test_string_items_become_objects_and_validate():
    data = {"verdicts": [{"reading": "evidence_grounded", "verdict": "fail", "failing": ["zhang-san", "li-si"]},
                         {"reading": "preservation", "verdict": "pass", "failing": []}]}
    assert validate(data, SCHEMA)  # 先红：原样不合格
    out = coerce_shape(data, SCHEMA)
    assert validate(out, SCHEMA) == []
    assert out["verdicts"][0]["failing"] == [{"slug": "zhang-san", "reason": ""}, {"slug": "li-si", "reason": ""}]


def test_well_formed_and_other_shapes_untouched():
    ok = {"verdicts": [{"reading": "preservation", "verdict": "fail", "failing": [{"slug": "a", "reason": "丢了日期"}]}]}
    assert coerce_shape(ok, SCHEMA) == ok
    bad = {"verdicts": "nope"}
    assert validate(coerce_shape(bad, SCHEMA), SCHEMA)  # 仍然报错，不乱补
    mixed = obj({"n": {"type": "integer"}, "s": S})
    assert coerce_shape("x", mixed) == "x"  # 必填里有非字符串字段：不猜


# ---------- _check 的返回形状：(归一后的结果, 校验错误) ----------
# 以前 _check 只回错误列表，把 coerce_shape 归一出来的对象丢掉：校验是在归一后的值上过的，交回下游的却还是那个原始字符串，
# pipeline._model 里 data.get("outcome") 就炸 AttributeError: 'str' object has no attribute 'get'——
# 真正的校验结果被这层 Python 异常盖掉，日志里只剩异常。
STEP_SCHEMA = obj({"verdict": {"type": "string", "enum": ["pass", "fail"]}})


def _check(data, schema, allow_no_change=False, kind="writer"):
    """._check 不看 self（纯函数）：单测直接给 None，不用起一个真 Workflow。"""
    return Workflow._check(None, data, schema, allow_no_change, kind)


def test_check_hands_back_the_coerced_object():
    coerced, errs = _check("pass", STEP_SCHEMA)  # 模型把要对象的步骤交成一个字符串
    assert errs == []
    assert coerced == {"verdict": "pass"}  # 下游拿到的是对象
    assert coerced.get("verdict") == "pass"  # 下游就是这么取值 / 做属性访问的：不再是 str


def test_check_failure_keeps_the_reason_in_errs():
    coerced, errs = _check({"verdict": "maybe"}, STEP_SCHEMA)
    assert isinstance(errs, list) and errs  # 原因是 errs 里的一项，不是一个字符串当返回值
    assert isinstance(coerced, dict) and coerced["verdict"] == "maybe"  # 归一后的形状照样交回去


def test_check_keeps_the_pair_shape_for_no_change_and_no_result():
    data, errs = _check({"outcome": NO_CHANGE, "reason": "查过，没变化"}, STEP_SCHEMA, allow_no_change=True)
    assert errs == [] and data["outcome"] == NO_CHANGE  # no_change 信不信封都算交对了，别按 schema 归一
    data, errs = _check(None, STEP_SCHEMA)
    assert data is None and errs  # 没交结果：原因在 errs


async def test_model_step_returns_the_coerced_object(app, fake_llm):
    """走一遍模型步骤：模型交裸值（wrap_bare_list 认的 _value 信封）→ _check 归一 → 交回调用方的必须是对象。
    以前这一步在下游 data.get("outcome") 上炸 AttributeError（归一出来的对象被丢掉）。"""
    fake_llm.push(finish(_value="pass"))
    wf = Workflow(app, "t")
    assert await wf.model("judge", role="chat", task="t", schema=STEP_SCHEMA) == {"verdict": "pass"}
