# 时钟注入（pam/base/clock.py）：沙箱要能冻「今天」，但线上一个环境变量也不许改钟。
#
# 三个断言对准三件出过成因的事：
#   (a) 没有 env：等于系统时钟（误差 <2s）——注入代码不能把生产的时钟带偏；
#   (b) PAM_TEST_MODE=1 + PAM_TEST_NOW：按注入的时刻走（MM08/MM09 那类写死日期的用例靠它不再腐烂）；
#   (c) 只设 PAM_TEST_NOW 不设 MODE：不生效——半套配置（比如有人 .env 里留了一个旧值）不能改钟。
# 跑：core/.venv/bin/python -m pytest core/tests/test_clock_injection.py -q
from __future__ import annotations

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from pam.base import clock

SH = ZoneInfo("Asia/Shanghai")
NY = ZoneInfo("America/New_York")


def _clear(monkeypatch) -> None:
    monkeypatch.delenv(clock.MODE_ENV, raising=False)
    monkeypatch.delenv(clock.NOW_ENV, raising=False)


def test_without_env_follows_system_clock(monkeypatch):
    _clear(monkeypatch)
    got = clock.now_local(SH)
    assert got.tzinfo is not None
    assert abs((got - datetime.now(SH)).total_seconds()) < 2
    assert clock.frozen_now(SH) is None


def test_test_mode_freezes_the_clock(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv(clock.MODE_ENV, "1")
    monkeypatch.setenv(clock.NOW_ENV, "2026-12-04T10:00:00+08:00")
    assert clock.now_local(SH) == datetime(2026, 12, 4, 10, 0, tzinfo=SH)
    # 冻结 = 连着调也不往前走
    assert clock.now_local(SH) == clock.now_local(SH)
    # 换时区看的是同一瞬间（不是把 10:00 当本地钟点照搬）
    assert clock.now_local(NY) == datetime(2026, 12, 3, 21, 0, tzinfo=NY)


def test_now_without_mode_is_ignored(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv(clock.NOW_ENV, "2026-12-04T10:00:00+08:00")
    assert clock.frozen_now(SH) is None
    assert abs((clock.now_local(SH) - datetime.now(SH)).total_seconds()) < 2


def test_mode_off_values_are_not_a_switch(monkeypatch):
    _clear(monkeypatch)
    for value in ("0", "", "true", "yes", "2"):
        monkeypatch.setenv(clock.MODE_ENV, value)
        monkeypatch.setenv(clock.NOW_ENV, "2026-12-04T10:00:00+08:00")
        assert clock.frozen_now(SH) is None, f"{value!r} 不该被当成开"


def test_naive_and_zulu_and_garbage(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv(clock.MODE_ENV, "1")
    # 裸本地时间：按调用方 tz 补偏移
    monkeypatch.setenv(clock.NOW_ENV, "2026-12-04T10:00:00")
    assert clock.now_local(SH) == datetime(2026, 12, 4, 10, 0, tzinfo=SH)
    # Z 结尾
    monkeypatch.setenv(clock.NOW_ENV, "2026-12-04T02:00:00Z")
    assert clock.now_local(SH) == datetime(2026, 12, 4, 10, 0, tzinfo=SH)
    # 拼错：按没注入处理，不抛
    monkeypatch.setenv(clock.NOW_ENV, "不是时间")
    assert clock.frozen_now(SH) is None
    assert abs((clock.now_local(SH) - datetime.now(SH)).total_seconds()) < 2


def test_date_tool_reads_the_injected_clock(monkeypatch):
    """date.now_local(app) 走的就是这一份时钟（产品侧唯一调用点）。"""
    from pam.tools.date import now_local as date_now_local

    class _Tasks:
        tz = SH

    class _App:
        tasks = _Tasks()

    _clear(monkeypatch)
    monkeypatch.setenv(clock.MODE_ENV, "1")
    monkeypatch.setenv(clock.NOW_ENV, "2026-12-04T10:00:00+08:00")
    assert date_now_local(_App()) == datetime(2026, 12, 4, 10, 0, tzinfo=SH)
    # 不注入时仍然是「现在」（差 <2s）
    _clear(monkeypatch)
    assert abs((date_now_local(_App()) - datetime.now(SH)).total_seconds()) < 2


def test_env_present_in_this_process_is_reported(monkeypatch):
    """跑测试的进程自己带着 PAM_TEST_* 时，明确暴露出来（免得以为是产品在漂）。"""
    _clear(monkeypatch)
    monkeypatch.setenv(clock.MODE_ENV, "1")
    monkeypatch.setenv(clock.NOW_ENV, "2026-12-04T10:00:00+08:00")
    assert os.environ[clock.MODE_ENV] == "1"
    assert clock.frozen_now() == datetime(2026, 12, 4, 10, 0, tzinfo=SH)
    assert clock.now_local(None) == datetime(2026, 12, 4, 10, 0, tzinfo=SH)
    assert clock.now_local(None) + timedelta(days=5) == datetime(2026, 12, 9, 10, 0, tzinfo=SH)
