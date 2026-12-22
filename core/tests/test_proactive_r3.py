# 主动性审查第三轮（proactive-design r3）：提示词里的工具名是实名、一条消息一个主题（后台结果才合并）、答应过的提醒不受设置约束、
# 承诺账本与小分享受类别开关管、👎 停的是设置页类别且看得见能恢复、设置返回今天实际额度、英文渠道的投递材料与错误文字不夹中文和内部键名、旧默认巡检清单迁移。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_proactive_r3.py
from __future__ import annotations

import re
from datetime import datetime

from test_proactive_pipeline import _companion_defaults, _restore_design_state, at, goal, is_delivery, log, policy, responder, send_all, stage  # noqa: F401

from pam.initiative import proactive_settings as ps
from pam.base.design import PROMPTS_DIR
from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时

# 0.3.9.5 提示词瘦身后 follow_through 删除；建提醒的细则在 recurring_work
BLOCKS = ["blocks/user_chat/proactivity.md", "blocks/user_chat/recurring_work.md", "blocks/proactive_delivery/intro.md", "blocks/proactive_delivery/handoff.md",
          "blocks/proactive_delivery/present.md"]
CJK = re.compile(r"[㐀-鿿！-～　-〿]")


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


def test_prompt_tool_names_are_registered(app):
    """提示词里写的工具名（含点号的标识符，去掉文件名）必须是注册过的实名（r3-1、r3-3）。"""
    names = set(app.tools.display_names())
    for rel in BLOCKS:
        text = (PROMPTS_DIR / rel).read_text(encoding="utf-8")
        for tok in set(re.findall(r"\b[a-z_]+\.[a-z_]+(?:\.[a-z_]+)?\b", text)):
            if tok.split(".")[-1] in ("md", "toml", "json"):
                continue
            if tok == "web_fetch.open" and "web_fetch" not in app.tools.names():
                continue  # 由 S2 注册的目标工具在独立分支
            assert tok in names, f"{rel} 写了不存在的工具 {tok}"
    main, cron = ((PROMPTS_DIR / b).read_text(encoding="utf-8") for b in BLOCKS[:2])
    # r3-2：答应提醒必须有东西兜底（建定时任务 / HEARTBEAT 加一行 / 直说盯不了）；建好后说做什么、什么时候第一次运行。「连着拒绝两次问一句」瘦身时删了
    assert "这一轮里必须已经有东西兜底" in main and "建定时任务" in main and "开目标" in main and "HEARTBEAT.md" not in main and "没法自动盯" in main
    assert "cron.add" in cron and "不要只是答应记着" in cron and "大约什么时候第一次运行" in cron


def test_present_restores_muse_rules(app):
    text = (PROMPTS_DIR / "blocks/proactive_delivery/present.md").read_text(encoding="utf-8")
    for must in ("确实刚收到才说", "拿不准当地是几点", "半句话接上", "一条消息一个主题", "已经办了，删掉", "我已经处理了", "用文字问"):
        assert must in text, must
    assert "[[soul" not in text and "多件事就合成一条" not in text  # r3-4、r3-17


def test_settings_have_no_daily_count_cap(app):
    """不按「每天几条」：设置里没有每天几条 / 今天几条这类固定上限，量走滚动 24 小时的软预算（少 / 正常 / 多，用户 Q12）；旧端还发 daily_cap 也不报错、不写。"""
    stage(app, "new")
    s = ps.settings(app)
    assert not {"daily_cap", "daily_cap_presets", "today_cap", "today_cap_reason", "urgent_daily_max", "quiet_down_until"} & set(s)
    assert "主动消息量：正常" in ps.summary(app) and "不限条数" not in ps.summary(app) and "每天最多" not in ps.summary(app) and s["budget"]["level"] == "normal"
    ps.update(app, {"daily_cap": 2, "enabled": True})
    assert "daily_cap" not in ps.settings(app) and "daily_cap" not in (ps.override_path().read_text() if ps.override_path().exists() else "")

