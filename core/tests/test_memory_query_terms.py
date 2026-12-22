"""query_terms 的「数字 + 量词」：中文按字切时「8月」会同时切成裸数字「8」（不到 2 字，丢掉）和裸单字 run「月」（丢掉），
两条都丢，这个说法就整个没了——查询「8月账单」只剩「账单」、「8月」的语义全丢。
现在量词前面带数字时合成一个检索词（8月 / 15号 / 30元 / 3天 / 2小时 / 2026年 / 5分），不带数字的裸单字 run 照旧丢。
反向守卫：单字查询仍然是空口查询（不把 LIKE 档扫成上千行）、单字 run 之外的词照旧按 2 / 3 字滑窗、不重复、上限 40 个。
用法：cd core && .venv/bin/python -m pytest tests/test_memory_query_terms.py -q
"""
from __future__ import annotations

import pam.mem.memory as memory_mod
import pytest


@pytest.mark.parametrize("q, want", [
    ("8月", ["8月"]),
    ("8月 账单", ["8月", "账单"]),
    ("15号 交房租", ["15", "15号", "交房租"]),  # 数字本身 ≥2 字时照旧是一个数字词；「交房租」是三字 run，整段留着
    ("30元", ["30", "30元"]),
    ("3天 出差", ["3天", "出差"]),
    ("2小时 会议", ["2小时", "小时", "会议"]),  # 量词里的「小时」本来就是两字 run，照旧切出来（不重复）
    ("2026年 计划", ["2026", "2026年", "计划"]),
    ("5分 到账", ["5分", "到账"]),
])
def test_number_unit_is_one_term(q, want):
    assert memory_mod.query_terms(q) == want


@pytest.mark.parametrize("q", ["月", "钱", "的", "月 的", "分"])
def test_bare_single_char_still_dropped(q):
    """反向守卫：不带数字的裸单字 run 照旧丢（单字进 LIKE 档就是几千行噪声）。"""
    assert memory_mod.query_terms(q) == []


def test_no_terms_just_because_of_unit():
    """量词不跟着凭空出现：「8 月」中间有空格也算一个说法，「八月」这种汉字数字不在覆盖内（不猜）。"""
    assert memory_mod.query_terms("8 月") == ["8月"]
    assert memory_mod.query_terms("八月") == ["八月"]  # 两字 run，本来就整段留着
    assert memory_mod.query_terms("月") == []


def test_long_run_window_unchanged():
    """反向守卫：长 run 仍然是 3 字 + 2 字滑窗，量词那条不改变切法。"""
    assert memory_mod.query_terms("哈尔滨的冬天") == ["哈尔滨", "尔滨的", "滨的冬", "的冬天", "哈尔", "尔滨", "滨的", "的冬", "冬天"]


def test_dedup_and_cap():
    assert memory_mod.query_terms("8月 8月 8月") == ["8月"]
    many = " ".join(f"{i}月" for i in range(1, 60))
    assert len(memory_mod.query_terms(many)) <= 40
