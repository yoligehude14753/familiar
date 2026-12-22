# 主动性审查第四轮（proactive-design r4）：承诺扫描不受总开关 / 暂停约束、答应过的提醒按点发（不提前）、HEARTBEAT.md 一行算兑现、
# compose 的 hold 早于 useful_until 且可带 revisit_at、临时失败短窗口重试、memory 证据不带内部 id、模型侧暂停时间与设置页同一格式。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_proactive_r4.py
from __future__ import annotations

import time
from datetime import datetime, timedelta

from conftest import finish, tool_call
from test_proactive_pipeline import _companion_defaults, _restore_design_state, at, goal, log, policy, responder, send_all  # noqa: F401

from pam.initiative import proactive_settings as ps
from pam.store.events import DELTA_TURN_DONE
from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


async def test_promise_kept_by_heartbeat_line_or_goal_update(app, fake_llm):
    """"帮我留意着"写进 HEARTBEAT.md 一行，回合照常结束；回复里的承诺句不再由程序检测（F-01），不会多出隐藏指令。"""
    fake_llm.push(tool_call("file.write", path="HEARTBEAT.md", mode="append", content="\n- Qwen 官网有没有发新版本。\n"), "好，Qwen 出新版我提醒你。")
    await app.agent.run_turn("帮我留意 Qwen 官网", session_id="main")
    assert not app.db.all("SELECT 1 FROM messages WHERE meta LIKE '%promise_check%'") and len(fake_llm.calls) == 2


def test_snooze_label_matches_settings_page(app):
    ps.update(app, {"snooze_until": "2099-12-31T00:00+08:00"})
    assert "2099-12-31T" not in ps.summary(app) and "12月31日周四 00:00" in ps.summary(app)
    app.cfg.language = "en"
    assert ps.time_label(app, "2099-12-31T00:00+08:00") == "Thu, Dec 31, 00:00"
