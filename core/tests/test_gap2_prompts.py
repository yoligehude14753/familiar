# 第 1 组提示词收尾：_today 星期按实例语言、card_ready/letter_ready 中英两版、tools 指向 identifiers、follow_through 不重复、ideas 引用 brevity。
# 跑法：uv run pytest tests/test_gap2_prompts.py
from datetime import datetime
from zoneinfo import ZoneInfo

from pam import prompts
from pam.base.design import PROMPTS_DIR
from pam.initiative import proactive_settings as ps


def _read(rel: str) -> str:
    return (PROMPTS_DIR / rel).read_text(encoding="utf-8")


def test_today_weekday_follows_language(app, monkeypatch):
    fri = datetime(2026, 10, 30, 14, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app=None: fri)
    assert ps.today(app) == "2026-10-30 14:05 周五"
    app.cfg.language = "en"
    assert ps.today(app) == "2026-10-30 14:05 Fri"


def test_dedup_and_brevity_reference():
    tools = _read("blocks/shared/tools.md")
    # 0.3.9.5 提示词瘦身后 identifiers 并入 shared/tools 与 date_time_detached，follow_through、taking_ownership 删除：逐字抄的规则只在 tools 写一次
    assert "不要编造链接" not in tools and tools.count("逐字抄") == 1 and "名字、网址、订单号、价格、日期照原文逐字抄" in tools
    assert "逐字抄" not in _read("blocks/shared/date_time.md") and "逐字抄" in _read("blocks/shared/date_time_detached.md")
    for gone in ("shared/identifiers", "user_chat/follow_through", "user_chat/taking_ownership"):
        assert not (PROMPTS_DIR / f"blocks/{gone}.md").exists() and all(gone not in bs for bs in prompts.LAYOUTS.values())
    style, write = _read("steps/ideas_card_style.md"), _read("steps/ideas_write.md")
    assert "先给答案" in style and "短是少讲几件事" in style and "不是把话压成碎片" in style
    assert "先给答案" not in write and "照文案规则读一遍" in write  # 这条只在文案规则里说一遍，写卡那步引用它（提示词治理：一条规则说一遍）


def test_ideas_today_same_weekday_table_as_proactive(app):
    # ideas 的 {{today}} 和 proactive._today、时间标签用同一张星期表（中文“周五”，英文“Fri”）
    app.cfg.language = "en"
    wd = ps.today(app).split()[-1]
    assert app.ideas.today().split()[2] == wd and len(wd) == 3
    app.cfg.language = "zh"
    assert app.ideas.today().split()[2].split("（")[0] == ps.today(app).split()[-1]


def test_tools_keeps_price_rule():
    tools = _read("blocks/shared/tools.md")  # 0.3.9.5 提示词瘦身后的写法
    assert "事实只来自工具结果、文件和他的话" in tools and "价格、日期照原文逐字抄，不估计、不编" in tools
