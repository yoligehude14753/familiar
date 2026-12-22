# PAM_TEST_PHONE_SYNC（W2）：评测沙箱的双开关。
# 评测核要同步拿 phone.use 的结果（屏幕 / 反馈），派出去就结束的话拿不到——只有 PAM_TEST_MODE=1 **且** PAM_TEST_PHONE_SYNC=1 时
# phone_use.detached() 才回 False；缺一个都走原逻辑，生产（都没设）默认 0 变化。
# 跑：core/.venv/bin/python -m pytest core/tests/test_phone_sync_eval_flag.py -q
from __future__ import annotations

import pytest

from pam.phone import phone_use


def _sessions(app) -> tuple[str, str]:
    """一对会话：看得见的（side）和没有续跑的定时任务那种（task，没有 job_id / loop_run）。
    原语义：前者派出去这一轮就结束（True），后者等结果（False）。"""
    return app.session_store.new_session("side"), app.session_store.new_session("task")


def test_unset_keeps_the_original_semantics(app, monkeypatch):
    """都没设：生产语义一字不差——看得见的对话 True，没有续跑的 False。"""
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    monkeypatch.delenv("PAM_TEST_PHONE_SYNC", raising=False)
    side, task = _sessions(app)
    assert phone_use.detached(app, side) is True
    assert phone_use.detached(app, task) is False


@pytest.mark.parametrize("env", [{"PAM_TEST_MODE": "1"}, {"PAM_TEST_PHONE_SYNC": "1"}, {"PAM_TEST_MODE": "0", "PAM_TEST_PHONE_SYNC": "1"}])
def test_one_switch_alone_changes_nothing(app, monkeypatch, env):
    """只设一个（或 PAM_TEST_MODE 不是 1）：照原样，一个环境变量改不了线上的行为。"""
    for k in ("PAM_TEST_MODE", "PAM_TEST_PHONE_SYNC"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    side, task = _sessions(app)
    assert phone_use.detached(app, side) is True
    assert phone_use.detached(app, task) is False


def test_both_switches_make_it_wait_for_the_result(app, monkeypatch):
    """两个都设：连看得见的对话也等结果（评测核同步拿 phone.use 的返回）。改回来的那一步证明没有留下全局痕迹。"""
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_PHONE_SYNC", "1")
    side, task = _sessions(app)
    assert phone_use.detached(app, side) is False
    assert phone_use.detached(app, task) is False

    monkeypatch.delenv("PAM_TEST_PHONE_SYNC")  # 生产路径不受影响：把开关撤掉，原语义立刻回来
    assert phone_use.detached(app, side) is True
    assert phone_use.detached(app, task) is False
