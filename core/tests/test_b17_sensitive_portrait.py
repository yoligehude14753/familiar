# B17：sensitive 类不进画像（D-TST-05 按最保守落地）：财务持仓、订单账单、体检化验、工资收入、住址照常存、能检索，但画像和「关于你」不写。
from __future__ import annotations

import pytest

from pam.mem.about_you import unsafe
from pam.mem.memory import sensitivity_of

SENSITIVE = ["他的证券账户里持仓三只科技股", "上周的订单号 A123 是一台咖啡机", "这个月信用卡账单还没还", "体检报告里血脂偏高",
             "化验结果下周出", "他月薪两万", "他家住在幸福路 8 号", "home address is 1 Example St"]
NORMAL = ["他喜欢喝美式", "周末常去爬山", "在学日语"]


@pytest.mark.parametrize("text", SENSITIVE)
def test_sensitive_categories_are_tagged_sensitive(text):
    assert sensitivity_of(text, None) == "sensitive"
    assert unsafe(text)  # 「关于你」的 AI 段整句不要


@pytest.mark.parametrize("text", NORMAL)
def test_everyday_facts_stay_normal(text):
    assert sensitivity_of(text, None) == "normal"


def test_sensitive_lines_do_not_reach_the_portrait_but_stay_in_memory(app):
    md = "# MEMORY\n\n## 长期事实\n" + "".join(f"- {x}\n" for x in SENSITIVE + NORMAL)
    app.ws.write("MEMORY.md", md)
    src = app.portrait.source("MEMORY.md")
    for x in NORMAL:
        assert x in src
    for x in SENSITIVE:
        assert x not in src, x
    kept = app.ws.read("MEMORY.md")
    assert all(x in kept for x in SENSITIVE)  # 不删用户的记忆，只是不进画像
