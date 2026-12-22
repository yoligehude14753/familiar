# 占屏同意（「要占用你的屏幕，现在可以吗」）随同一件事带给续做的手机任务；和付款批准无关。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import time

from pam.base.tool_api import ToolContext
from pam.phone import phone_use
from test_phone_use import FakeNodes, on, phone, use  # noqa: F401
from test_phone_use import _waits_for_result  # noqa: F401


def _done(consent_at=None):
    r = {"ok": True, "outcome": "needs_user", "question": "金额读不出", "engine": "mika", "steps": 3}
    if consent_at:
        r["consent_at_ms"] = consent_at
    return {"ok": True, "result": r}


async def _run(on, fake, sid, goal, goal_id=None):
    return await use(on)(on, ToolContext(session_id=sid, goal_id=goal_id, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": goal})


async def test_consent_from_one_run_is_sent_with_the_next_run_of_the_same_goal(on, monkeypatch):
    at = int(time.time() * 1000)
    fake = FakeNodes([phone()], result=_done(at))
    monkeypatch.setattr(on, "nodes", fake)
    phone_use.CONSENTS.clear()
    await _run(on, fake, "s1", "买票第一段", "g1")
    assert "consent" not in fake.calls[0][2]
    await _run(on, fake, "s1", "买票续做", "g1")
    assert fake.calls[1][2]["consent"] == {"at_ms": at, "ttl_ms": 1800 * 1000}


async def test_consent_does_not_cross_goals_sessions_or_phones(on, monkeypatch):
    at = int(time.time() * 1000)
    fake = FakeNodes([phone(), phone("phone-2")], result=_done(at))
    monkeypatch.setattr(on, "nodes", fake)
    phone_use.CONSENTS.clear()
    await _run(on, fake, "s1", "买票", "g1")
    await _run(on, fake, "s1", "订餐", "g2")
    await _run(on, fake, "s2", "查快递", None)
    assert all("consent" not in c[2] for c in fake.calls)


async def test_without_goal_id_the_conversation_is_the_unit(on, monkeypatch):
    at = int(time.time() * 1000)
    fake = FakeNodes([phone()], result=_done(at))
    monkeypatch.setattr(on, "nodes", fake)
    phone_use.CONSENTS.clear()
    await _run(on, fake, "s1", "买票第一段")
    await _run(on, fake, "s1", "买票续做")
    assert fake.calls[1][2]["consent"]["at_ms"] == at


async def test_run_that_was_not_asked_does_not_invent_a_consent(on, monkeypatch):
    fake = FakeNodes([phone()], result=_done(None))
    monkeypatch.setattr(on, "nodes", fake)
    phone_use.CONSENTS.clear()
    await _run(on, fake, "s1", "买票第一段", "g1")
    await _run(on, fake, "s1", "买票续做", "g1")
    assert phone_use.CONSENTS == {} and "consent" not in fake.calls[1][2]


async def test_ttl_comes_from_policy(on, monkeypatch):
    fake = FakeNodes([phone()], result=_done(int(time.time() * 1000)))
    monkeypatch.setattr(on, "nodes", fake)
    monkeypatch.setattr(phone_use, "_policy", lambda k, d: 600 if k == "consent_ttl_s" else d)
    phone_use.CONSENTS.clear()
    await _run(on, fake, "s1", "a", "g1")
    await _run(on, fake, "s1", "b", "g1")
    assert fake.calls[1][2]["consent"]["ttl_ms"] == 600_000


async def test_task_kind_reaches_the_phone_so_it_can_pick_the_screen(on, monkeypatch):
    # 选屏策略在手机上定（付款类没有同意不先占主屏）：任务性质 intent 必须随 phone.task 下发；Core 不替手机选屏、也不下发「用主屏」的指令
    fake = FakeNodes([phone()], result=_done(None))
    monkeypatch.setattr(on, "nodes", fake)
    phone_use.CONSENTS.clear()
    await use(on)(on, ToolContext(session_id="s1", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "买票", "intent": "buy"})
    params = fake.calls[0][2]
    assert params["intent"] == "buy"
    assert not {"screen", "channel", "foreground", "use_main"} & set(params)
