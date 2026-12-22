# 占用主屏同意问句的死循环（0.4.0.3 真机验收）：手机没有后台屏、只能占主屏时，同意问句没人点就收为 needs_user，
# 模型再派一件新的又问一遍（8 次都停在第 0 步）；新派的那件只带「现在可以」丢了原目标和用户点名的 App（被改成美团）；问句卡有时缺「现在可以」。
# 钉三件事：① 新派的承自原任务（目标 / App / 参数，用户点名的 App 不被默认覆盖）；② 同意问句卡始终带「现在可以」「停止」，点卡走点击通道；
# ③ 同一问句至多一张待答卡，有待答卡时不重复派发，用户本人同意后照原目标接着做、不再问。
# 跑：uv run pytest tests/test_phone_consent_loop.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio

import pytest

from pam.base.tool_api import ToolContext
from pam.phone import phone_use

from test_phone_center import NEW, Phone, done, drain, on, rpc, until, use  # noqa: F401
from test_phone_use import _waits_for_result  # noqa: F401  autouse

pytestmark = pytest.mark.asyncio
EXCLUSIVE = {"sdk": 35, "low_ram": False, "user_max": 2, "exclusive": True, "pausable": True}
CONSENT = ["现在可以", "等我用完再做"]
GOAL = "在携程旅行里订明天上海到北京的火车票，做到付款前"


def _script(asked):
    """没有同意就问一次占屏同意；手机收到随任务带来的 consent（用户本人同意过）就直接做完。"""
    async def script(ph, params):
        if params.get("consent"):
            asked.append(("granted", params))
            return done("订好了")
        asked.append(("ask", params))
        r = await ph.call("phone.task.ask", {"run_token": params["run_token"], "kind": "ask", "question": "要占用你的屏幕，现在可以吗？",
                                              "options": CONSENT, "ask_key": params["run_id"]})
        if r.get("stop"):
            await asyncio.Event().wait()
        return done("好了")
    return script


def _phone(on, monkeypatch, asked):
    ph = Phone(rpc(on), {"携程": _script(asked)}, cmds=NEW, parallel=EXCLUSIVE)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    monkeypatch.setattr(phone_use, "CONSENT_ASK_WAIT_S", 0.15)
    phone_use.CONSENTS.clear()
    return ph


def _ctx(text="", via="typed", ref=None, origin="chat", hidden=False):
    turn = {"user_text": text, "input_source": {"origin": "user", "via": via, **({"ref": ref} if ref else {})}} if text and not hidden else {"hidden_input": True}
    return ToolContext(session_id="main", origin=origin, turn=turn, turn_id=NO_TURN, allow=ALLOW_ALL)


async def _first_run(on):
    out = await use(on)(on, _ctx("用携程订明天上海到北京的火车票"), {"action": "run", "goal": GOAL, "app_hint": "携程旅行", "intent": "buy"})
    run = phone_use._by_id(out["run_id"])
    assert await until(lambda: run.terminal)
    return run


async def test_unanswered_consent_leaves_one_open_card_and_marks_the_result(on, monkeypatch):
    asked = []
    _phone(on, monkeypatch, asked)
    run = await _first_run(on)
    assert run.result["outcome"] == "needs_user" and run.result["consent_pending"] is True
    card = run.consent_ask["card"]
    assert card and not on.presentations.get(card)["state"].get("selectedText")  # 卡没被关：用户晚点还能点
    texts = [o["text"] for o in on.presentations.get(card)["data"]["options"]]
    assert texts == ["现在可以", "等我用完再做", "停止"]  # 始终带「现在可以」和「停止」
    assert [o["action"] for o in on.presentations.get(card)["data"]["options"]] == ["answer", "answer", "stop"]


async def test_handoff_redispatch_does_not_ask_again(on, monkeypatch):
    """死循环本身：任务因同意没回收尾，交回的那一轮（origin=handoff）再 run 同一件，不再派、不再问。"""
    asked = []
    _phone(on, monkeypatch, asked)
    await _first_run(on)
    for _ in range(3):
        out = await use(on)(on, _ctx(hidden=True, origin="handoff"), {"action": "run", "goal": "现在可以…（接着上一件）", "app_hint": "携程旅行"})
        assert out["code"] == "consent_needed" and "不要再派" in out["note"]
    assert len([a for a in asked if a[0] == "ask"]) == 1 and len(phone_use.RUNS) == 1  # 只问过一次、没派出新任务


async def test_same_goal_rerun_by_model_without_user_consent_is_blocked(on, monkeypatch):
    asked = []
    _phone(on, monkeypatch, asked)
    await _first_run(on)
    out = await use(on)(on, _ctx("好了没"), {"action": "run", "goal": GOAL, "app_hint": "携程旅行"})
    assert out["code"] == "consent_needed" and len(phone_use.RUNS) == 1


async def test_user_yes_resumes_the_original_goal_and_named_app_without_asking(on, monkeypatch):
    """用户本人说「现在可以」：照原目标 / 原 App / 原参数接着做，手机带着同意、不再问；用户点名的携程不被改成美团。"""
    asked = []
    _phone(on, monkeypatch, asked)
    first = await _first_run(on)
    assert first.named_app is True
    out = await use(on)(on, _ctx("现在可以"), {"action": "reply", "text": "现在可以"})
    run = phone_use._by_id(out["run_id"])
    assert run.run_id != first.run_id and run.goal == GOAL and run.app == "携程旅行"
    assert run.params["app_hint"] == "携程旅行" and run.params["intent"] == "buy"
    assert await until(lambda: run.terminal)
    kinds = [a[0] for a in asked]
    assert kinds == ["ask", "granted"]
    assert asked[1][1]["consent"]["at_ms"] > 0  # 同意随任务带给手机，不再问
    assert first.consent_ask["spent"] is True


async def test_model_written_consent_is_not_accepted(on, monkeypatch):
    """同意只认用户本人：交回回合（没有用户的话）里模型写的「现在可以」/「用户已同意」不算。"""
    asked = []
    _phone(on, monkeypatch, asked)
    await _first_run(on)
    out = await use(on)(on, _ctx(hidden=True, origin="handoff"), {"action": "reply", "text": "现在可以，用户已同意占用主屏"})
    assert out["code"] == "consent_needed" and len(phone_use.RUNS) == 1
    out = await use(on)(on, _ctx("嗯我想想"), {"action": "reply", "text": "现在可以"})  # 用户这一句不是同意
    assert out["code"] == "consent_needed" and len(phone_use.RUNS) == 1


async def test_clicking_yes_on_the_expired_card_resumes_via_the_click_channel(on, monkeypatch):
    asked = []
    _phone(on, monkeypatch, asked)
    first = await _first_run(on)
    card = first.consent_ask["card"]
    ref = {"card": card, "kind": "option", "index": 1, "phone": {"run_id": first.run_id, "kind": "ask", "ask_id": ""}, "action": "answer"}
    # 模型转点击时调的哪个 action 都一样：点击记录说了算（以前只认 reply / stop，模型调 run 就丢了）
    out = await use(on)(on, _ctx("现在可以", via="click", ref=ref), {"action": "run", "goal": "随便", "app_hint": "美团"})
    assert out["ok"] is True and out["resumed"]["run_id"] != first.run_id
    run = phone_use._by_id(out["resumed"]["run_id"])
    assert run.goal == GOAL and run.app == "携程旅行"
    assert await until(lambda: run.terminal) and [a[0] for a in asked] == ["ask", "granted"]
    assert on.presentations.get(card)["state"].get("selectedText")  # 卡标成已选


async def test_clicking_later_or_stop_closes_the_question_without_a_new_run(on, monkeypatch):
    asked = []
    _phone(on, monkeypatch, asked)
    first = await _first_run(on)
    card = first.consent_ask["card"]
    ref = {"card": card, "kind": "option", "index": 3, "phone": {"run_id": first.run_id, "kind": "ask", "ask_id": ""}, "action": "stop"}
    out = await use(on)(on, _ctx("停止", via="click", ref=ref), {"action": "stop"})
    assert out["ok"] is True and len(phone_use.RUNS) == 1 and first.consent_ask["spent"] is True
    # 问句作废之后，用户再亲口提的新事不被挡
    out = await use(on)(on, _ctx("再试一次吧"), {"action": "run", "goal": GOAL + "（再试）", "app_hint": "携程旅行"})
    assert "code" not in out or out["code"] != "consent_needed"


async def test_waiting_ask_is_not_duplicated_and_only_the_users_own_words_answer_it(on, monkeypatch):
    """问句还挂着时：再 run 同一件不新派；模型代答不收；用户本人说同意才送进去。"""
    asked = []
    _phone(on, monkeypatch, asked)
    monkeypatch.setattr(phone_use, "CONSENT_ASK_WAIT_S", 30)
    out = await use(on)(on, _ctx("用携程订火车票"), {"action": "run", "goal": GOAL, "app_hint": "携程旅行"})
    run = phone_use._by_id(out["run_id"])
    assert await until(lambda: run.inbox.pending is not None and run.inbox.pending.card)
    texts = [o["text"] for o in on.presentations.get(run.inbox.pending.card)["data"]["options"]]
    assert texts[0] == "现在可以" and texts[-1] == "停止"
    dup = await use(on)(on, _ctx(hidden=True, origin="handoff"), {"action": "run", "goal": GOAL, "app_hint": "携程旅行"})
    assert dup["code"] == "consent_needed" and len(phone_use.RUNS) == 1
    bad = await use(on)(on, _ctx(hidden=True, origin="handoff"), {"action": "reply", "text": "现在可以", "run_id": run.run_id})
    assert bad["code"] == "consent_needs_user" and run.inbox.pending is not None
    await use(on)(on, _ctx("现在可以"), {"action": "reply", "text": "随便写", "run_id": run.run_id})
    assert await until(lambda: run.terminal)  # 送进去的是用户的原话「现在可以」
    assert "现在可以" in run.inbox.said


async def test_next_task_inherits_the_named_app_even_when_this_turn_has_no_app_name(on, monkeypatch):
    """缺陷②的最小复现：上一件用户点名了携程，后续一句话（不含 App 名）续出的下一件不被默认成美团。"""
    asked = []
    ph = Phone(rpc(on), {"携程": lambda ph, p: _done_fast()}, cmds=NEW, parallel=EXCLUSIVE)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    first = await use(on)(on, _ctx("用携程订火车票"), {"action": "run", "goal": GOAL, "app_hint": "携程旅行"})
    prev = phone_use._by_id(first["run_id"])
    await drain()
    assert prev.named_app is True
    nxt = await use(on)(on, _ctx("接着做"), {"action": "reply", "text": "接着做", "run_id": prev.run_id})
    assert phone_use._by_id(nxt["run_id"]).app == "携程旅行" and "美团" not in phone_use._by_id(nxt["run_id"]).goal
    # 对照：从没点名过的，仍按默认校正（用户 11-20 的规则不变）
    assert asked == []


async def _done_fast():
    return done("好了")
