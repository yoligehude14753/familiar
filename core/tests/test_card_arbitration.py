# CORE-EVIDENCE-A7 / V2-P01 提示词侧的卡片仲裁（动作分级 ↔ 卡片和选项）：
#   ① 两份提示词块互指：动作分级指到「卡片和选项」，卡片和选项指到「动作分级」，各一句、写明对方文件；
#   ② 关键词命中：Tier 2 走确认卡（压过「问是 / 否给一键选项」）、Tier 3 静默压过「该出卡」；
#   ③ 两个文件拼进 user_chat 之后，这两条仲裁在最终系统提示里仍然可见（口径不只在源文件里）。
# 这些用例只断言「条款在不在、指向对方没有」：不改文案措辞之外的判据，也不认具体业务词。
# 跑：cd core && .venv/bin/python -m pytest tests/test_card_arbitration.py -q
from __future__ import annotations

import pytest

from pam import prompts

POLICY = "blocks/shared/action_policy"
PRESENT = "blocks/shared/presentations"

# 两份块的人读标题（h1 行首那一段），交叉引用要指到对方的这一节
POLICY_TITLE = "动作分级"
PRESENT_TITLE = "卡片和选项"


@pytest.fixture(scope="module")
def blocks() -> tuple[str, str]:
    return prompts.load(POLICY), prompts.load(PRESENT)


# ---------- ① 互指：各一句、写明对方文件与对方那节标题 ----------
def test_action_policy_points_at_presentations(blocks):
    """动作分级（Tier 2 与 Tier 3 两条仲裁）指到 presentations.md 的「卡片和选项」一节。"""
    pol, _ = blocks
    tier2 = [ln for ln in pol.splitlines() if "这一档优先走确认卡" in ln]
    tier3 = [ln for ln in pol.splitlines() if "静默优先于「该出卡」" in ln]
    assert tier2 and tier3  # 两条仲裁都还在
    for line in (tier2[0], tier3[0]):
        assert "presentations.md" in line  # 指向对方文件，不是只说「卡片和选项」
        assert PRESENT_TITLE in line  # 指向对方那一节的标题


def test_presentations_points_at_action_policy(blocks):
    """卡片和选项的仲裁那一条指到 action_policy.md 的「动作分级」一节。"""
    _, pres = blocks
    arb = [ln for ln in pres.splitlines() if "仲裁" in ln]
    assert len(arb) == 1  # 只有一条仲裁，别写成两份正本
    line = arb[0]
    assert "action_policy.md" in line and POLICY_TITLE in line


# ---------- ② 关键词命中：两条优先关系都写着 ----------
def test_tier2_confirmation_card_wins(blocks):
    """Tier 2：对外发送 / 付款 / 提交属于这一档，一律走确认卡，压过「问是 / 否就给一键选项」。"""
    pol, pres = blocks
    tier2 = pol.split("## Tier 2")[1].split("## Tier 3")[0]
    assert "确认卡" in tier2 and "Tier 2" in pol.split("## Tier 2")[0] + "## Tier 2"
    assert "一律走确认卡" in tier2 and "压过" in tier2
    # 对方文件里同一条也要在：Tier 2 → 确认卡
    assert "Tier 2" in pres and "确认卡" in pres and "一律走确认卡" in pres


def test_tier3_silence_wins(blocks):
    """Tier 3：闲聊 / 已结束 / 免打扰判成静默时，压在「该出卡」之上。"""
    pol, pres = blocks
    tier3 = pol.split("## Tier 3")[1]
    assert "静默" in tier3 and "Tier 3" in pol
    assert "静默优先于「该出卡」" in tier3
    assert "闲聊" in tier3 and "已经结束" in tier3 and "安静时段" in tier3
    assert "Tier 3" in pres and "静默" in pres


def test_arbitration_does_not_use_dash(blocks):
    """我们自己写的提示里不用破折号：这两条仲裁也一样（test_muse_core 全局断言的局部版）。"""
    pol, pres = blocks
    for text in (pol, pres):
        assert "——" not in text and "—" not in text


# ---------- ③ 拼进 user_chat 之后仲裁仍然在 ----------
def test_arbitration_survives_assembly():
    sys = prompts.assemble("user_chat", {"identity_name": "Familiar", "user_call_name": "你", "output_cards": True})
    assert "这一档优先走确认卡" in sys and "静默优先于「该出卡」" in sys
    assert "presentations.md" in sys and "action_policy.md" in sys  # 互指的两句都进得了上下文
    assert "——" not in sys and "—" not in sys
