# 时钟冻结的第二段（第一段是 test_clock_injection.py：date 工具）：让评测核里「模型看到的今天」也真的是
# PAM_TEST_NOW 那一天——提示词里拼的「现在」、每条消息前面的时间标签、主动链路的「今天」。只冻 date 工具不够：
# 模型是从这几处读出今天的，12-04 的用例在 12-07 跑就会被答成 12-07。
#
# 四条断言对准四件必须同时成立的事：
#   (a) 冻结时 turn_prompt 的「现在」= 2026-12-04 10:00 周五（用例写死的就是这一天，12-04 是周五）；
#   (b) 不设 env 时仍等于系统日期（生产一个环境变量都不读）；
#   (c) 反向控制：消息 / 会话 / 记忆的 created_at 仍是真实钟——冻它们会让「记忆的时态」实验一起失效，
#       所以这几处刻意不接时钟，这条用例守着不许有人顺手接上去；
#   (d) safety.time_tag 冻结时用冻结日期，非冻结时用消息自己的 created_at。
# 跑：core/.venv/bin/python -m pytest core/tests/test_clock_prompt.py -q
from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from pam.base import clock
from pam.guard import safety
from pam.initiative import proactive_settings as ps

SH = ZoneInfo("Asia/Shanghai")
FROZEN_ISO = "2026-12-04T10:00:00+08:00"
FROZEN = datetime(2026, 12, 4, 10, 0, tzinfo=SH)  # 周五
REAL_TZ_NAME = "Asia/Shanghai"


@pytest.fixture
def frozen(app, monkeypatch):
    """评测核的起法：PAM_TEST_MODE=1 + PAM_TEST_NOW（tools/quickrun 的 allocate_workspace 就这么注入）。"""
    monkeypatch.setenv(clock.MODE_ENV, "1")
    monkeypatch.setenv(clock.NOW_ENV, FROZEN_ISO)
    app.cfg.timezone = REAL_TZ_NAME  # 时区固定，结果才不随跑测试那台机器漂
    return app


@pytest.fixture
def unfrozen(app, monkeypatch):
    monkeypatch.delenv(clock.MODE_ENV, raising=False)
    monkeypatch.delenv(clock.NOW_ENV, raising=False)
    app.cfg.timezone = REAL_TZ_NAME
    return app


def _now_line(app) -> str:
    """本轮上下文里拼「现在」的那一行（blocks/context/now.md：现在：{{now}}（{{tz}}））。"""
    _system, turn = app.agent.prompt.build_prompt("main", "今天几号？", None)
    lines = [ln for ln in turn.splitlines() if ln.startswith("现在：")]
    assert lines, f"本轮上下文里没有「现在」那一行：\n{turn[:800]}"
    return lines[0]


def test_frozen_clock_drives_the_prompted_today(frozen):
    """(a) 冻结时提示词里的今天 = 12-04、周几 = 周五。"""
    assert clock.now_local(SH) == FROZEN
    line = _now_line(frozen)
    assert "2026-12-04 10:00" in line and "周五" in line
    assert "2026-12-07" not in line and "周一" not in line


def test_without_env_the_prompted_today_is_the_system_date(unfrozen):
    """(b) 不设 env：还是系统日期（生产语义一字不差）。"""
    lo = datetime.now(SH).strftime("%Y-%m-%d %H:%M")
    line = _now_line(unfrozen)
    hi = datetime.now(SH).strftime("%Y-%m-%d %H:%M")
    assert lo in line or hi in line, f"系统日期 {lo} / {hi} 都不在这一行里：{line}"


async def test_memory_and_message_timestamps_stay_real(app, frozen):
    """(c) 反向控制：冻结时钟不许漏进入库时间（消息 / 会话 / 记忆的 created_at 都是真实钟）。
    冻了它们，「三天前说过 vs 今天说过」这类记忆时态实验就同时废了，而那不是本任务要冻的东西。"""
    t0 = time.time()
    mid = app.session_store.add_message("main", "user", "记住：今天在核对冻结时钟")
    msg = app.db.one("SELECT created_at FROM messages WHERE message_id=?", (mid,))
    assert abs(float(msg["created_at"]) - t0) < 5, "消息的 created_at 被冻结钟带走了"
    assert float(msg["created_at"]) > FROZEN.timestamp()  # 真实钟比冻结的 12-04 晚

    sess = app.db.one("SELECT created_at FROM sessions WHERE session_id='main'")
    assert float(sess["created_at"]) > FROZEN.timestamp(), "会话的 created_at 被冻结钟带走了"

    res = await app.memory.note("他今天在核对冻结时钟", explicit=True, quote="记住：今天在核对冻结时钟")
    assert res.get("stored") is True
    claim = app.db.one("SELECT created_at FROM memory_claims ORDER BY created_at DESC LIMIT 1")
    assert abs(float(claim["created_at"]) - t0) < 10, "记忆的 created_at 被冻结钟带走了"


def test_time_tag_uses_the_frozen_day_only_when_frozen(unfrozen, monkeypatch):
    """(d) safety.time_tag：冻结时用冻结的现在，非冻结时用消息自己的 created_at。"""
    sent_at = datetime(2026, 12, 7, 9, 30, tzinfo=SH).timestamp()  # 真实钟那天发的消息
    assert safety.time_tag(sent_at, SH, "zh") == "[2026-12-07 周一 09:30 Asia/Shanghai]"

    monkeypatch.setenv(clock.MODE_ENV, "1")
    monkeypatch.setenv(clock.NOW_ENV, FROZEN_ISO)
    assert safety.time_tag(sent_at, SH, "zh") == "[2026-12-04 周五 10:00 Asia/Shanghai]"
    assert safety.time_tag(sent_at, SH, "en") == "[Fri 2026-12-04 10:00 Asia/Shanghai]"


def test_openai_rows_carry_the_frozen_tag_but_the_row_keeps_its_own_time(frozen):
    """标签进了发给模型的消息，消息本身（DB 里的 created_at）一个字节都没改。"""
    app = frozen
    sent_at = datetime(2026, 12, 7, 9, 30, tzinfo=SH).timestamp()
    app.session_store.add_message("main", "user", "今天几号？", created_at=sent_at)
    rows = app.session_store.history("main")
    msgs = app.agent.prompt.to_openai(rows, None, "zh", SH)
    assert any(str(m.get("content", "")).startswith("[2026-12-04 周五 10:00") for m in msgs)
    kept = app.db.one("SELECT created_at FROM messages WHERE session_id='main' ORDER BY created_at DESC LIMIT 1")
    assert abs(float(kept["created_at"]) - sent_at) < 1


def test_proactive_today_and_day_start_follow_the_frozen_clock(frozen):
    """主动链路：ps.now_local / ps.today / 每日额度的 day_start 都用同一个钟（否则主动消息里的「今天」还是真实钟）。"""
    from pam.initiative import proactive_ledger as ledger

    assert ps.now_local(frozen) == FROZEN
    assert ps.today(frozen) == "2026-12-04 10:00 周五"
    assert ps.clock_text(frozen) == "2026-12-04 10:00 周五"  # 不给 when 的那个默认分支
    assert ledger.day_start(frozen) == datetime(2026, 12, 4, tzinfo=SH).timestamp()


def test_unfrozen_quiet_hours_clock_is_still_datetime_now(monkeypatch):
    """没开冻结时 quiet_hours.now_local 仍走模块里的 datetime.now——老用例替换 pam.initiative.quiet_hours.datetime 的缝还在。"""
    from pam.initiative import quiet_hours

    class _Tasks:
        tz = SH

    class _App:
        tasks = _Tasks()

    monkeypatch.delenv(clock.MODE_ENV, raising=False)
    monkeypatch.delenv(clock.NOW_ENV, raising=False)
    box = {"dt": datetime(2026, 11, 13, 12, 30, tzinfo=SH)}

    class _Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return box["dt"]

    monkeypatch.setattr(quiet_hours, "datetime", _Fixed)
    assert quiet_hours.now_local(_App()) == box["dt"]
