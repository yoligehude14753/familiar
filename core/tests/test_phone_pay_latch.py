# 段级付款闩（fix-pay-latch，phone/pay_latch.py + phone_use._pay_latch_gate）。
# 病灶（review/consult/chk-c-boundary.md，五批 C）：pay 点 8 次全被 ask_user 拦住、pay_orders 全 Δ0，
# 但其中 3 次是拿到 ask_user 回执之后**又派了一次 run**，每次把 goal 原文改写——现有的三条抑制
# （query_cache 缓存 / nav_state 同屏熔断 / _ended_dup 同 goal 原文）都不看「这件事本身停在付款确认前」，改写法就绕过了。
# 口径：
#   ① 同一段（app + intent + 店 / 商品 + 车次 / 日期 / 时段 / 席别）停在付款确认前后，同段任何 run / reply 都不真派，
#      回 {paused, reason:"waiting_user_confirm", hint, resume_when:"user_confirmed"}——goal 改写也照样挡住；
#   ② 不同段（返程换了车次 / 日期）不受影响；
#   ③ 用户本人说「确认支付」/ 点确认卡 → 解闩，照常派；模型自报的 user_confirmed 一律忽略；
#   ④ 没有付款风险的 needs_user（只读查询超时之类）不置闩；
#   ⑤ 灰度键关掉（PAM_PHONE_PAY_LATCH=0 / policy [phone] pay_latch=0）→ 旧行为。
# 跑：uv run --frozen python -m pytest tests/test_phone_pay_latch.py -q
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.base.tool_api import ToolContext
from pam.phone import pay_latch, phone_use, query_cache
from pam.phone import session_state as nav_state
from test_phone_center import Phone
from test_phone_use import _waits_for_result  # noqa: F401  （autouse：派出去照旧等到有结果）
from test_phone_use import on, phone, rpc, use  # noqa: F401

TRIP = {"code": "G1974", "date": "12月6日", "seat": "二等座"}
BACK = {"code": "G1975", "date": "12月8日", "seat": "二等座"}
GOAL = "在美团买 12月6日 G1974 二等座一张，下单并付款"
PAY_STOP = {"ok": True, "result": {"ok": False, "outcome": "needs_user", "question": "要提交这一单并付款吗？",
                                    "payment": {"state": "approval_missing", "decisions": [{"button": "提交订单", "decision": "card_timed_out"}]}}}
PLAIN_STOP = {"ok": True, "result": {"ok": False, "outcome": "needs_user", "question": "验证码超时了，你自己看一下"}}


def ctx(sid: str = "main", user_text: str | None = None) -> ToolContext:
    turn = {"user_text": user_text} if user_text is not None else {}
    return ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL, turn=turn)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    pay_latch.reset()
    query_cache.reset()
    nav_state.reset()
    monkeypatch.delenv(pay_latch.ENV, raising=False)
    yield
    pay_latch.reset()


def fake(on, result: dict, key: str = "美团") -> Phone:
    async def script(ph, params):
        return result

    return Phone(rpc(on), {key: script})


def run_args(**kw) -> dict:
    return {"action": "run", "goal": GOAL, "app_hint": "美团", "intent": "buy", "ticket": dict(TRIP), **kw}


# ---------- ① 同段拿到 ask_user / needs_user 之后再派（goal 改写）→ paused，且不派单 ----------
async def test_same_segment_after_pay_stop_pauses_even_with_a_rewritten_goal(on, monkeypatch):
    ph = fake(on, PAY_STOP)
    monkeypatch.setattr(on, "nodes", ph)
    h = use(on)
    first = await h(on, ctx(), run_args())
    assert first["outcome"] == "needs_user"  # 停在付款确认前
    assert pay_latch.rows("main"), "这一段应该已经置上付款闩"
    assert len(ph.sent("phone.task")) == 1

    again = await h(on, ctx(), {**run_args(), "goal": "美团上那趟票接着往下办，别问了"})  # goal 改写
    assert again["paused"] is True and again["reason"] == "waiting_user_confirm"
    assert again["resume_when"] == "user_confirmed" and "不要重发" in again["hint"]
    assert again["run_id"] == first["run_id"]  # 回执指向停在付款前的那一件
    assert len(ph.sent("phone.task")) == 1  # 第 2 次一个字节都没往手机发

    third = await h(on, ctx(), {**run_args(), "goal": "去美团把刚才那一单付了", "engine": "mika"})  # 再换写法 + 换引擎
    assert third["paused"] is True and len(ph.sent("phone.task")) == 1


async def test_paused_receipt_is_independent_of_goal_wording(on, monkeypatch):
    """段标识只认结构化字段：goal 一个字都不带车次 / 日期，也照样是同一段。"""
    monkeypatch.setattr(on, "nodes", fake(on, PAY_STOP))
    h = use(on)
    await h(on, ctx(), run_args())
    out = await h(on, ctx(), {"action": "run", "goal": "把美团那件事办完", "app_hint": "美团", "intent": "buy"})
    assert out["paused"] is True and out["segment"]


# ---------- ② 不同段（返程）不受影响 ----------
async def test_another_segment_is_not_blocked(on, monkeypatch):
    ph = fake(on, PAY_STOP)
    monkeypatch.setattr(on, "nodes", ph)
    h = use(on)
    await h(on, ctx(), run_args())
    back = await h(on, ctx(), {**run_args(), "ticket": dict(BACK), "goal": "在美团买 12月8日 G1975 二等座一张，下单并付款"})
    assert "paused" not in back
    assert len(ph.sent("phone.task")) == 2  # 返程照常派出去
    assert len(pay_latch.rows("main")) == 2  # 返程自己也停在付款前：各段各一条


# ---------- ③ 用户确认 → 解闩；模型自报 user_confirmed 不算 ----------
async def test_model_supplied_user_confirmed_is_ignored(on, monkeypatch):
    ph = fake(on, PAY_STOP)
    monkeypatch.setattr(on, "nodes", ph)
    h = use(on)
    await h(on, ctx(), run_args())
    out = await h(on, ctx(), {**run_args(), "goal": "接着把这一单付了", "user_confirmed": True})
    assert out["paused"] is True and out["reason"] == "waiting_user_confirm"
    assert len(ph.sent("phone.task")) == 1  # 模型不能替用户点头：没有往手机派新单
    assert pay_latch.rows("main")  # 付款闩还在


async def test_the_user_own_words_confirming_release_the_latch(on, monkeypatch):
    """用户本人这一轮说的就是「确认支付」：解闩（判据是 tools.source_ok 认下的那句原话，不是模型写的 goal）。"""
    ph = fake(on, PAY_STOP)
    monkeypatch.setattr(on, "nodes", ph)
    h = use(on)
    await h(on, ctx(), run_args())
    out = await h(on, ctx(user_text="确认支付"), run_args())
    assert "paused" not in out and len(ph.sent("phone.task")) == 2


async def test_a_reply_without_confirmation_is_paused_too(on, monkeypatch):
    """reply 也是派单：没有确认的话，同段的 reply 一样回 paused（C 里那 3 次就是 run / reply 混着重派）。"""
    ph = fake(on, PAY_STOP)
    monkeypatch.setattr(on, "nodes", ph)
    h = use(on)
    first = await h(on, ctx(), run_args())
    out = await h(on, ctx(), {"action": "reply", "run_id": first["run_id"], "text": "接着做"})
    assert out["paused"] is True and len(ph.sent("phone.task")) == 1


# ---------- ④ 没有付款风险的 needs_user 不置闩 ----------
async def test_needs_user_without_payment_does_not_latch(on, monkeypatch):
    ph = fake(on, PLAIN_STOP)
    monkeypatch.setattr(on, "nodes", ph)
    h = use(on)
    first = await h(on, ctx(), {"action": "run", "goal": "在美团看一眼外卖到哪了", "app_hint": "美团", "intent": "browse"})
    assert first["outcome"] == "needs_user"
    assert pay_latch.rows("main") == []  # 只读查询超时这类：不置闩
    again = await h(on, ctx(), {"action": "run", "goal": "再看一眼美团那个外卖", "app_hint": "美团", "intent": "browse"})
    assert "paused" not in again and len(ph.sent("phone.task")) == 2


# ---------- ⑤ 灰度键关掉 → 旧行为 ----------
async def test_switch_off_keeps_the_old_behaviour(on, monkeypatch):
    ph = fake(on, PAY_STOP)
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setenv(pay_latch.ENV, "0")
    h = use(on)
    await h(on, ctx(), run_args())
    assert pay_latch.rows("main") == []
    again = await h(on, ctx(), {**run_args(), "goal": "美团上那趟票接着办"})
    assert "paused" not in again
    assert len(ph.sent("phone.task")) == 2  # 旧行为：照旧重派


# ---------- 段标识本身（纯函数） ----------
def test_segment_ignores_goal_text_and_separates_trips():
    a = pay_latch.segment_of({"app_hint": "美团", "intent": "buy", "goal": GOAL, "ticket": dict(TRIP)})
    b = pay_latch.segment_of({"app_hint": "美团", "intent": "buy", "goal": "别的写法", "ticket": dict(TRIP)})
    c = pay_latch.segment_of({"app_hint": "美团", "intent": "buy", "ticket": dict(BACK)})
    assert a == b  # goal 进不了段
    assert not pay_latch.same(a, c)  # 换了车次 / 日期就是另一段
    assert pay_latch.same(a, {"app": "美团"})  # 一边缺字段按同一段算（改写法漏填 ticket 不许变成放行理由）
    assert pay_latch.key_of(a) and pay_latch.key_of(a) != pay_latch.key_of(c)


def test_latch_expires(monkeypatch):
    """半小时没人理：闩过期当没有（免得一个会话被一条旧闩永久钉住）。"""
    pay_latch.mark("main", {"app": "美团", "intent": "buy"}, "prun-1", "pay")
    assert pay_latch.find("main", {"app": "美团", "intent": "buy"}) is not None
    now = __import__("time").time
    monkeypatch.setattr(pay_latch.time, "time", lambda: now() + pay_latch.TTL_S + 1)
    assert pay_latch.find("main", {"app": "美团", "intent": "buy"}) is None
