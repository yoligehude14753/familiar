# 人机验证走哪条路：只由无限制模式开关决定（pam.conf.edition，policies/edition.toml 的 unrestricted）。
# 默认（正式版行为）一律交给用户本人（browser.human_verification）；无限制模式（原日常版）由过验证专家 browser.bot_challenge 自己过。
# policies/tools.toml 的 browser.human_verification_only 显式写 true 时，即使开了无限制模式也交给用户（只能加严）。每次现取，可热改。
from __future__ import annotations

from ..base import design
from ..conf import edition as edition_switch


def human_verification_only() -> bool:
    """true = 人机验证只交给用户（默认）；false = 无限制模式下由过验证专家自动处理。"""
    if design.policy("tools").get("browser.human_verification_only", False):
        return True
    return not edition_switch.unrestricted()
