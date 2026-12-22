# 主动推送修复的回归：followup 类别在设置里可见且不算紧急、主聊天只发一张卡不补步、主动投递的「备好了」说法交给 chat.vet 判而不是正则。
# 跑：cd core && uv run pytest tests/test_proactive_fix.py（app / fake_llm 夹具来自 conftest；两个 autouse 夹具借自 test_proactive_pipeline）。
from __future__ import annotations

from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401  autouse 夹具，靠导入名生效

from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时


def test_followup_in_settings_categories(app):
    from pam.initiative import proactive_settings as ps

    assert ps.categories().get("followup") is True and "followup" in ps.CATEGORY_LABELS
    assert "followup" not in ps.urgent_sources()


LETTER = ("widget.letter", {"title": "本周跑步", "points": ["跑了 3 次", "配速 6:10", "周日长距离没跑"]})


async def test_main_chat_card_only_reply_unchanged(app, fake_llm):
    """主聊天只发一张卡照旧，不补步。"""
    from conftest import tool_call

    fake_llm.push(tool_call(*LETTER[:1], **LETTER[1]), "")
    res = await app.agent.run_turn("把本周跑步做成简报", session_id="main")
    assert res["status"] == "done" and [p["kind"] for p in res["presentations"]] == ["letter"]
    assert not app.db.one("SELECT 1 FROM messages WHERE meta LIKE '%card_no_text%'")


def test_prepared_claim_is_vetted_by_model_not_regex(app):
    # 真模型验收：主动消息说"我备了一份通用练习包"，没挂卡、正文也没有那份东西。R5 起不再用 prepared_patterns 找这句：
    # 主动投递回合一律交给 chat.vet（事实表写明一张卡都没挂），由模型判备好了的说法是不是空话
    from pam.turn import vet

    facts = vet.build_facts([], [], acting=lambda n: True, origin="proactive")
    assert vet.needed(facts)
    assert not vet.needed(vet.build_facts([], [], acting=lambda n: True, origin="chat"))  # 纯聊天回合没有东西可核
