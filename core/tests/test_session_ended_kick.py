# agents.session_ended（agent_ingest 在别的 agent 会话结束时发的进程内事件）有订阅者：
# 主动触发放到 proactive_triggers，收到就按 event_debounce_seconds 排一次判断，不再等下一次扫描 / 整点。
# 用例写成 async：kick 要拿到正在跑的事件循环，同步用例里会静默退化成「留给整点补扫」。
# 只提前节拍：事实（观察批）仍由自己的去重键建触发，不会一条会话记两条；零观察不排（没新材料）。
from __future__ import annotations

import pytest

from pam.store.db import now
from pam.store.events import AGENTS_SESSION_ENDED


@pytest.fixture
def no_kick(app):
    yield app
    if app.proactive._kick_task is not None:
        app.proactive._kick_task.cancel()


async def test_session_ended_schedules_a_pass(app, no_kick):
    assert app.proactive._kick_task is None
    app.bus.emit(AGENTS_SESSION_ENDED, {"agent": "codex", "session_id": "s1", "event": "SessionEnd", "observations": 3})
    task = app.proactive._kick_task
    assert task is not None and not task.done()
    assert app.proactive._kick_due is not None and app.proactive._kick_due - now() <= 16  # event_debounce_seconds 的节拍，不是 120 秒的常规去抖


async def test_session_ended_without_observations_does_not_schedule(app, no_kick):
    """hook 说结束了，但这次没写进新观察（会话没变）：没有新材料，不排判断、不白跑一次模型。"""
    app.bus.emit(AGENTS_SESSION_ENDED, {"agent": "codex", "session_id": "s1", "event": "SessionEnd", "observations": 0})
    assert app.proactive._kick_task is None


async def test_session_ended_respects_the_master_switch(app, no_kick, monkeypatch):
    """主动消息总开关关着：事件照样有人收，但不排判断（kick 自己不绕闸）。"""
    monkeypatch.setattr(app.proactive, "enabled", lambda: False)
    app.bus.emit(AGENTS_SESSION_ENDED, {"agent": "codex", "session_id": "s1", "event": "SessionEnd", "observations": 3})
    assert app.proactive._kick_task is None


def test_event_name_is_defined_once():
    """事件名只在 store/events.py 定义一次（agent_ingest 从那里取）：各处各写一份字符串，就是这次「发了没人收」的成因。"""
    from pam import agent_ingest

    assert agent_ingest.SESSION_ENDED == AGENTS_SESSION_ENDED
    from pam.store.events import INTERNAL

    assert AGENTS_SESSION_ENDED in INTERNAL  # 只在进程内传，端上不处理
