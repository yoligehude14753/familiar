# M62：手机点击的风险只来自模型报的 risk 字段，按钮文字词表（Core 的 _RISK_WORDS / classify、opens_entry 的「发布」正则）已删。
# 安全性不靠词表，靠三条设计：
#   1. 模型没报 / 取值不合法 → Core 不带 risk，手机端一律送审（保守默认，没有任何豁免，也不看按钮上写的字）；
#   2. 模型报 money / outbound / destructive → 原样带给手机，手机送审（付款还要过 phone_pay 的页面事实判断）；
#   3. 系统授权框的保护不依赖 risk：模型把「允许」标成 none 也照样交给用户亲手点。
# 全部用模拟的模型输出，不跑真实模型。手机端「缺字段 / 非法 → 送审」见 android PhoneGuardRiskTest。
# 跑：uv run pytest tests/test_phone_risk_fields.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN
from pam.phone.phone_knowledge import NO_CONSTRAINTS

import json

import pytest

from pam.phone import phone_risk, phone_use, phone_vision
from pam.base.tool_api import ToolContext

# 不可逆动作（付款、发送、删除）的按钮名 × 模型的各种报法 → Core 交给手机的 risk：只有合法取值才带，其余不带（= 手机送审）
BUTTONS = ["立即支付", "提交订单", "发送", "发布", "回复", "删除", "清空", "确认转账", "Place order", "Delete", "待收货"]
REPORTS = [("money", "money"), ("outbound", "outbound"), ("destructive", "destructive"), ("none", "none"),
           (" Money ", "money"), ("payment", None), ("", None), ("unknown", None), (None, None), (3, None), (["money"], None)]


def _vision_reply(label, risk) -> str:
    o = {"thought": "t", "action": "tap", "x": 500, "y": 500, "label": label}
    if risk is not None:
        o["risk"] = risk
    return json.dumps(o, ensure_ascii=False)


@pytest.mark.parametrize("label", BUTTONS)
@pytest.mark.parametrize("said,kept", REPORTS)
def test_vision_risk_is_exactly_what_the_model_reported(label, said, kept):
    a = phone_vision.parse_action(_vision_reply(label, said))
    g = phone_vision.guard(a, "com.example.shop", "")
    assert g.get("risk") == kept
    assert ("risk" in g) is (kept is not None)  # 缺 / 不合法：不带 risk 这个键，手机端按缺字段送审
    assert g["label"] == label and g["action"] == "tap"  # 其余原样


def _run(package="com.example.shop"):
    run = phone_use.Run(token="t", run_id="r", node_id="n", goal="g", message_id=None, ctx=ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), params={})
    run.kn = phone_use.phone_knowledge.Use.start("g", None, constraints=NO_CONSTRAINTS)
    run.kn.package = package
    run.kn.screens.append('@e1 Button "搜索" (100,100)')
    return run


@pytest.mark.parametrize("label", BUTTONS)
@pytest.mark.parametrize("said,kept", REPORTS)
def test_node_tree_risk_is_exactly_what_the_model_reported(label, said, kept):
    reply = json.dumps({"action": "tap", "ref": "@e1", "label": label, **({"risk": said} if said is not None else {})}, ensure_ascii=False)
    out = json.loads(phone_risk.gate_reply(_run(), reply))
    assert out.get("risk") == kept
    assert out["label"] == label


def test_no_word_list_is_left_in_core():
    assert [n for n in ("_RISK_WORDS", "classify", "stricter") if hasattr(phone_vision, n)] == []
    assert [n for n in ("PUBLISH", "_tab_bar") if hasattr(phone_risk, n)] == []


@pytest.mark.parametrize("risk", ["none", None, "money"])
def test_system_permission_allow_goes_to_the_user_whatever_the_model_reported(risk):
    """模型把系统权限框上的「允许」标成 none（或没标）也照样交给用户亲手点：这条保护不看 risk。"""
    screen = '@e1 TextView "要允许 某App 访问您的位置信息吗？" (500,450)\n@e2 Button "仅在使用中允许" (500,560)\n@e3 Button "不允许" (500,680)'
    for pkg in ("com.android.permissioncontroller", "com.example.app"):
        a = {"action": "tap", "ref": "@e2", "label": "仅在使用中允许", **({"risk": risk} if risk else {})}
        got = phone_vision.guard(a, pkg, screen)
        assert got["action"] == "hand_to_user" and "Familiar 不替你点" in got["reason"]
        run = _run(pkg)
        run.kn.screens[:] = [screen]
        out = json.loads(phone_risk.gate_reply(run, json.dumps({**a, "ref": "@e2"}, ensure_ascii=False)))
        assert out["action"] == "hand_to_user"
