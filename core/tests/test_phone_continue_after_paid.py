# 续做与付后核实（11-20 美团太原 ¥359.58，plan/tasks/美团机票未出确认与未结束.md 根因 B）：
#   月付免密、提交订单即扣款，扣款后任务到步数上限，Core 把原目标原样再发一遍：手机被切走、从美团首页重新搜票、在日期上点了 18 次日历图标，有重复下单风险。
#   四处修：①续做前先问「这一单现在什么状态」，已发起 / 已付就不再续做购买，改只读核实；②付后核实由 Core 在任务终态时自己派，不靠手机报「做完」；
#   ③同一按钮连点 N 次页面没变就停下交还用户；④没有事先批准就扣了款：结论和聊天里如实、显著地说。
# 用假手机脚本重现：第一段「手机」在 invoke 里把线上看到的屏（提交订单被放行、屏上「免密支付中 / 交易成功 ¥359.58」）报给 Core，再交回步数上限。
# 去掉修复（phone_use._verify_paid / phone_pay.charge_state / phone_vision._same_tap_stop），本文件的用例应变红（报告里记了做法）。
# 跑：uv run pytest tests/test_phone_continue_after_paid.py
import json
import time

import pytest

from pam.mesh.nodes import NodeError
from pam.phone import pay_charge, phone_pay, phone_use, phone_vision
from test_phone_fix import DONE, Nodes, _waits, on, phone, run, tasks  # noqa: F401  on / _waits 是 fixture
from test_phone_pay import Driver, on as pay_on  # noqa: F401

GOAL = "买一张 12-01 北京到太原的机票，做到付款完成"
LIMIT = {"ok": True, "result": {"ok": False, "outcome": "failed", "engine": "s1", "steps": 34, "message": "到了步数上限 34 还没做完"}}
SUCCESS = "交易成功 ¥359.58\n支付优惠 -¥0.42\n订单号 8800123456783456\n完成"
PENDING = "免密支付中\n¥359.58"
SUBMIT = {"button": "提交订单", "decision": "not_payment", "why": "page_kind:checkout"}  # 11-20 线上：闸门把提交订单放行、没出卡
CARD = {"button": "提交订单", "decision": "card_approved", "amount_minor": 35958, "source_id": "apr_x"}  # 用户在卡上批过


def verify_says(word):
    return {"ok": True, "result": {"ok": True, "outcome": "done", "engine": "s1", "steps": 5, "answer": f"订单页：北京首都机场→太原\n核实结果：{word}"}}


class Script(Nodes):
    """假手机：第一次 phone.task 时「做了前 34 步」——把线上那几屏报给 Core（屏上文字走真的 note_page / decisions），再交回 first；
    之后的 phone.task 依次交回 later（可以是 dict、或一个会抛的 Exception）。"""

    def __init__(self, nodes, first, later, decisions=(), screens=(), trip=True):
        super().__init__(nodes, {})
        self.first, self.later, self.decisions, self.screens, self.trip = first, list(later), list(decisions), list(screens), trip

    async def invoke(self, node_id, command, params, **kw):
        if command != "phone.task":
            return await super().invoke(node_id, command, params, **kw)
        self.calls.append((node_id, command, params))
        if len([1 for _, c, _ in self.calls if c == "phone.task"]) == 1:
            r = phone_use._by_id(params["run_id"])
            st = phone_pay.state(r)
            if self.trip:  # 订单账里这一单读到过航班和乘机人（确认订单页读页时写的）
                with self.app.db.write() as db:
                    db.execute("INSERT INTO pay_orders(order_id,session_id,run_id,app,amount_minor,facts,seen_at,last_at) VALUES(?,?,?,?,?,?,?,?)",
                               ("pord_t", "main", r.run_id, "com.sankuai.meituan", 35958,
                                json.dumps({"kind": "checkout", "total_minor": 35958, "order_key": "k-tyn",
                                            "trip": {"code": "CA1201", "date": "12-01", "from": "北京", "to": "太原", "seat": "经济舱", "people": ["王小明"]}}), time.time(), time.time()))
            st.decisions.extend(dict(d) for d in self.decisions)
            for text in self.screens:
                phone_pay.note_page(r, text)
            return self.first
        nxt = self.later.pop(0) if len(self.later) > 1 else self.later[0]
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def script(on, monkeypatch, first, later, **kw):
    fake = Script([phone("redmi", 1)], first, later, **kw)
    fake.app = on
    monkeypatch.setattr(on, "nodes", fake)
    return fake


def phone_calls(fake):
    return [p for _, c, p in fake.calls if c == "phone.task"]


def chat_texts(app):
    return [r["content"] for r in app.db.all("SELECT content FROM messages WHERE session_id='main' ORDER BY created_at")]


# ---------- ① 续做不能丢「已付成功」 ----------
async def test_step_limit_after_paid_verifies_read_only_instead_of_buying_again(on, monkeypatch):
    """太原：第 34 步到上限，屏上已是「交易成功」。Core 不再把「买一张机票」原样再发，改派只读核实；核实到「已出票」才报已付。"""
    fake = script(on, monkeypatch, LIMIT, [verify_says("已出票")], decisions=[SUBMIT], screens=[PENDING, SUCCESS])
    out = await run(on, {"goal": GOAL, "app_hint": "美团", "intent": "buy"})
    calls = phone_calls(fake)
    assert len(calls) == 2, out
    assert calls[0]["run_id"] == calls[1]["run_id"]
    second = calls[1]
    assert "买一张" not in second["goal"] and "只读核实" in second["goal"] and "不要搜索" in second["goal"]  # 不是原 goal
    assert second["readonly"] is True and second["intent"] == "browse" and second["max_steps"] == pay_charge.VERIFY_STEPS
    assert "北京→太原" in second["goal"] and "CA1201" in second["goal"] and "王小明" in second["goal"] and "后四位 3456" in second["goal"]  # 带已做到哪的摘要
    assert "8800123456783456" not in second["goal"]  # 整个订单号不进目标
    assert out["outcome"] == "done" and out["payment"]["state"] == "paid" and "已出票" in out["message"]
    assert out["payment"]["charge"]["amount_minor"] == 35958 and out["payment"]["verify_result"]["state"] == "paid"


async def test_step_limit_without_payment_still_continues_but_carries_where_it_got_to(on, monkeypatch):
    """没发起支付的老路径不变：照样续做一次；续做的目标带上已经选好的航班 / 乘机人，并说「别从首页重搜」。"""
    fake = script(on, monkeypatch, LIMIT, [DONE], decisions=[{"button": "订", "decision": "not_payment", "why": "page_kind:other"}])
    out = await run(on, {"goal": GOAL, "app_hint": "美团", "intent": "buy"})
    calls = phone_calls(fake)
    assert len(calls) == 2 and GOAL in calls[1]["goal"] and "readonly" not in calls[1]
    assert "这一单已经走到：已选：北京→太原 12-01 CA1201 经济舱" in calls[1]["goal"] and "王小明" in calls[1]["goal"] and "不要从首页重新搜索" in calls[1]["goal"]
    assert out["outcome"] == "done"


# ---------- ② 付完核实由 Core 在任务收尾时派 ----------
async def test_core_verifies_at_the_end_even_when_the_phone_never_says_done(on, monkeypatch):
    """手机端没报「做完」（这里是普通的失败收尾，不是步数上限）：只要发起过支付，Core 终态时自己派一次只读核实，结果写进任务结论和订单账。"""
    failed = {"ok": False, "outcome": "failed", "engine": "s1", "steps": 20, "message": "手机没有交回结果"}
    fake = script(on, monkeypatch, {"ok": True, "result": failed}, [verify_says("已支付")], decisions=[SUBMIT], screens=[SUCCESS])
    out = await run(on, {"goal": GOAL, "app_hint": "美团", "intent": "buy"})
    assert len(phone_calls(fake)) == 2 and out["payment"]["state"] == "paid" and out["outcome"] == "done"
    assert "直接重试" not in json.dumps(out, ensure_ascii=False)  # 不能让主模型照「失败了就重试」再买一次
    row = on.db.one("SELECT facts FROM pay_orders WHERE run_id=?", (out["run_id"],))
    f = json.loads(row["facts"])
    assert f["paid"] is True and f["verify_state"] == "paid"  # 核实结果写进订单账


@pytest.mark.parametrize("later", [verify_says("未确认"), {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "订单页没找到"}},
                                   NodeError("offline", "手机掉线了")])
async def test_unreadable_verification_says_unconfirmed_never_paid(on, monkeypatch, later):
    """读不到订单状态（核实写未确认 / 没写结果行 / 手机掉线）：报「未确认」，不报已付，不让重新下单。"""
    script(on, monkeypatch, LIMIT, [later], decisions=[SUBMIT], screens=[SUCCESS])
    out = await run(on, {"goal": GOAL, "app_hint": "美团", "intent": "buy"})
    assert out["outcome"] == "unconfirmed" and out["payment"]["state"] == "unconfirmed" and "未确认" in out["message"]
    assert "不要告诉用户已付" in out["message"] and out["payment"].get("verify") is None
    row = on.db.one("SELECT facts FROM pay_orders WHERE run_id=?", (out["run_id"],))
    assert json.loads(row["facts"]).get("paid") is not True


async def test_verification_that_sees_pending_is_not_reported_paid(on, monkeypatch):
    script(on, monkeypatch, LIMIT, [verify_says("待支付")], decisions=[SUBMIT], screens=[PENDING])
    out = await run(on, {"goal": GOAL, "app_hint": "美团", "intent": "buy"})
    assert out["outcome"] == "unconfirmed" and "还没付成" in out["message"]


async def test_task_without_any_payment_is_not_verified(on, monkeypatch):
    """没点过付款、屏上也没有扣款迹象的任务（比价、看订单）：不派核实。屏上的「已出票」只在点过结账按钮之后才算（订单列表里别的旧订单不算）。"""
    fake = script(on, monkeypatch, {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "看了", "steps": 3}}, [DONE],
                  decisions=[{"button": "订单", "decision": "not_payment", "why": "page_kind:other"}], screens=["北京→上海 已出票 ¥300"])
    out = await run(on, {"goal": "看一下我最近的订单", "app_hint": "美团", "intent": "browse"})
    assert len(phone_calls(fake)) == 1 and "charge" not in (out.get("payment") or {})


# ---------- ④ 没批准就扣款：如实告诉 ----------
async def test_unapproved_charge_is_told_plainly_in_conclusion_and_chat(on, monkeypatch):
    """11-20 太原：闸门放行了提交订单，没有任何批准记录，钱已经扣了。结论第一句和聊天里都要说「已扣款 ¥359.58，事先没有出付款确认卡」。"""
    script(on, monkeypatch, LIMIT, [verify_says("已出票")], decisions=[SUBMIT], screens=[SUCCESS])
    out = await run(on, {"goal": GOAL, "app_hint": "美团", "intent": "buy"})
    head = "这一单已扣款 ¥359.58，事先没有出付款确认卡"
    assert out["message"].startswith(head) and out["payment"]["undisclosed"].startswith(head) and head in out["next"]
    assert any(head in t and t.startswith("⚠️") for t in chat_texts(on))  # 直接在聊天里留一条，不靠主模型转述
    assert out["outcome"] == "done"  # 付成功是真的，只是要如实说没出卡


async def test_approved_charge_is_not_flagged(on, monkeypatch):
    """用户在卡上批过的付款：不加「没出卡」的告知（只有漏网时才说）。"""
    script(on, monkeypatch, LIMIT, [verify_says("已出票")], decisions=[CARD], screens=[SUCCESS])
    out = await run(on, {"goal": GOAL, "app_hint": "美团", "intent": "buy"})
    assert "undisclosed" not in out["payment"] and "没有出付款确认卡" not in out["message"]
    assert not any("没有出付款确认卡" in t for t in chat_texts(on))


async def test_amount_unknown_is_said_as_unknown(on, monkeypatch):
    script(on, monkeypatch, LIMIT, [verify_says("已出票")], decisions=[SUBMIT], screens=["交易成功"], trip=False)
    out = await run(on, {"goal": GOAL, "app_hint": "美团", "intent": "buy"})
    assert out["message"].startswith("这一单已扣款 金额未读到，事先没有出付款确认卡")


# ---------- ③ 同一按钮连点停下 ----------
def _tap(x, y, label="日历图标"):
    return {"action": "tap", "x": x, "y": y, "label": label, "thought": "点日历"}


async def test_same_button_tapped_repeatedly_without_change_hands_the_page_back(pay_on):
    """11-20 选日期：日历图标 (928,125) / (890,125) / (890,170) 来回点，页面一直是同一屏。点满 4 次后第 5 次不再点，交还用户。"""
    d = await Driver(pay_on).start("在美团选 12-01 的日期")
    r = phone_use._by_id(d.run_id)
    page = {"page_text": "航班列表\n11-21 11-22 11-23\n日历图标", "nodes": "@e1 Button \"日历图标\" (928,125)"}
    out = [phone_vision._same_tap_stop(r, _tap(x, y), page, "img") for x, y in [(928, 125), (890, 125), (890, 170), (928, 125)]]
    assert [a["action"] for a in out] == ["tap"] * 4  # 满 4 次之前照常点（慢加载 / 动画头几次可能没反应）
    stop = phone_vision._same_tap_stop(r, _tap(890, 125), page, "img")
    assert stop["action"] == "hand_to_user" and "点了 4 次" in stop["reason"] and "页面都没有变化" in stop["reason"]
    # 停下之后计数清零；之后换了页面再点不受影响
    assert phone_vision._same_tap_stop(r, _tap(890, 125), {**page, "page_text": "选好日期了"}, "img")["action"] == "tap"


async def test_page_change_or_other_button_resets_the_count(pay_on):
    d = await Driver(pay_on).start("在美团选日期")
    r = phone_use._by_id(d.run_id)
    a, b = {"page_text": "A 页", "nodes": ""}, {"page_text": "B 页", "nodes": ""}
    for _ in range(3):  # 点三次，页面变了：重新数
        assert phone_vision._same_tap_stop(r, _tap(500, 500), a, "i")["action"] == "tap"
    for _ in range(6):  # 页面每次不同（翻页 / 逐步选择）：永远不触发
        for pg in (a, b):
            assert phone_vision._same_tap_stop(r, _tap(500, 500), pg, "i")["action"] == "tap"
    for _ in range(8):  # 同一页上点不同的位置（相距远）：不算同一个按钮
        for x in (100, 400, 700):
            assert phone_vision._same_tap_stop(r, _tap(x, 300), a, "i")["action"] == "tap"


async def test_same_tap_limit_is_policy_and_zero_turns_it_off(pay_on, monkeypatch):
    d = await Driver(pay_on).start("在美团选日期")
    r = phone_use._by_id(d.run_id)
    monkeypatch.setattr(phone_use, "_policy", lambda k, default: 2 if k == "same_tap_max" else default)
    pg = {"page_text": "X", "nodes": ""}
    assert [phone_vision._same_tap_stop(r, _tap(1, 1), pg, "i")["action"] for _ in range(3)] == ["tap", "tap", "hand_to_user"]
    monkeypatch.setattr(phone_use, "_policy", lambda k, default: 0 if k == "same_tap_max" else default)
    assert all(phone_vision._same_tap_stop(r, _tap(1, 1), pg, "i")["action"] == "tap" for _ in range(30))
