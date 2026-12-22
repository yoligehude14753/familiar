# 手机任务停在审批卡上时，模型拿到卡面实情；用户停在卡上时说明停在哪张卡；模型一轮先结束、之后批准做完，结果自动交回。
# 跑：uv run pytest tests/test_phone_approval_facts.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import pytest

from conftest import tool_call, wait_background
from pam.phone import llm_proxy, phone_pay, phone_use
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext

from test_phone_tasks import Conn, Phone, until, drain


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    """这些用例测操作器本身：派出去照旧等到有结果。看得见的对话派出去这一轮就结束（R3-01）另见 test_phone_tasks 的 detached 用例。"""
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    phone_use._SEEN_NODES.clear()
    app.sentinel.poll_s = 0.02
    return app


def _texts(call) -> str:
    return "\n".join(str(m.get("content") or "") for m in call["messages"])


GOAL = "在某外卖 App 里照上次那单再买一桶水：店铺「好水送到家（东站）」，商品「某牌饮用水 18.9L 单桶」，走到提交订单那一下为止。"
WANT = {"shop": "好水送到家（东站）", "items": ["某牌饮用水 18.9L 单桶"]}  # 主模型建任务时填的结构化参数（phone.use 的 shop / items）；goal 文字里的店名不再被抠
PKG = "com.example.food"


def _page(shop, items, total=1650, quantity=None):
    return {"kind": "checkout", "shop": shop, "items": [{"name": n, "spec": None, "qty": None, "subtotal_minor": None, "checked": None} for n in items],
            "total_minor": total, "quantity": quantity, "address": None, "recipient": None, "pay_button": "提交订单", "charges_now": None,  # 读不出是否扣款：仍按付款步骤出卡
            
            "read_by": "model", "unsure": []}


# ---------- 纯函数：任务点名的店 / 商品和屏上对一对 ----------
def test_targets_come_only_from_structured_params():
    fields = phone_pay.task_fields({"goal": GOAL, **WANT})
    assert fields == WANT
    run = type("R", (), {"params": fields, "goal": GOAL})()
    assert phone_pay.wanted_of(run) == WANT
    assert phone_pay.task_fields({"goal": GOAL}) == {}                      # 只在 goal 里写了店名商品：不收
    assert phone_pay.wanted_of(type("R", (), {"params": {}, "goal": GOAL})()) == {"shop": None, "items": []}
    assert not hasattr(phone_pay, "targets") and not hasattr(phone_pay, "_NAMED")


@pytest.mark.parametrize("seen, verdict", [
    ("好水送到家(东站)", "same"),            # 全角半角括号
    ("好水送到家东站", "same"),              # 屏上没括号
    ("好水送到家", "same"),                  # 屏上没写分店：拿不准就不拦
    ("好水送到家（西站）", "different"),     # 同名不同分店
    ("某某米粉（西门店）", "different"),     # 完全另一家
    ("好水到家（东站）", "unsure"),          # 像但不一样：不拦
])
def test_shop_vs(seen, verdict):
    assert phone_pay.shop_vs("好水送到家（东站）", seen) == verdict


def test_mismatch_lines():
    assert phone_pay.mismatch(WANT, _page("好水送到家（东站）", ["某牌饮用水18.9L 单桶"])) == []
    bad = phone_pay.mismatch(WANT, _page("某某米粉（西门店）", ["招牌米粉", "卤蛋"]))
    assert bad[0] == "与任务不符：任务要的店是「好水送到家（东站）」，屏上是「某某米粉（西门店）」"
    assert "任务要的商品是「某牌饮用水 18.9L 单桶」" in bad[1] and "招牌米粉" in bad[1]


def test_regex_read_gives_only_a_check_clue_not_items():
    text = "好水送到家（东站）\n某牌饮用水 18.9L 单桶 ×1\n猜你喜欢\n另一牌 18.9L 桶装水\n合计 ¥16.5\n提交订单"
    page = phone_pay.regex_page(text)
    assert page["items"] == [] and page["shop"] is None
    assert page["total_minor"] is None and page["regex_amount_minor"] == 1650  # 规矩《付款确认》§11：正则金额只作校验线索，不当判定


# ---------- 审批卡带回卡面实情；店不对不出卡 ----------
def _money_task(rpc, answers, label="提交订单", times=1):
    async def task(ph, params):
        ph.running = params["run_id"]
        for i in range(times):
            p = {"run_token": params["run_token"], "risk": "money", "label": label, "app": PKG, "app_name": "某外卖", "approve_key": f"k{i}"}
            answers.append(await rpc.call("phone.task.approve", p, Conn({"phone-1"})))
            if answers[-1].get("stop"):
                break
        ph.running = None
        return {"ok": True, "result": {"ok": False, "outcome": "stopped", "message": "停下了", "engine": "mika", "steps": 5}}
    return task


def _read_as(monkeypatch, page):
    async def read(app, run, detail=None):
        return dict(page)
    monkeypatch.setattr(phone_pay, "read_page", read)


async def test_waiting_approval_carries_what_the_card_says(on, monkeypatch):
    rpc, answers = Rpc(on, background=lambda c: None), []
    _read_as(monkeypatch, _page("好水送到家（东站）", ["某牌饮用水18.9L 单桶"], quantity=1))
    monkeypatch.setattr(on, "nodes", Phone(_money_task(rpc, answers)))
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 5)
    got = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": GOAL, **WANT})
    assert got["status"] == "waiting_approval"
    card = got["waiting_approval"]["card"]
    assert card["shop"] == "好水送到家（东站）" and card["amount"] == "¥16.5" and card["quantity"] == 1
    assert card["items"] == ["某牌饮用水18.9L 单桶 ×1"] and "mismatch" not in card
    assert "卡上读到：店铺：好水送到家（东站）；商品：某牌饮用水18.9L 单桶 ×1；数量：1 件；金额：¥16.5" in got["note"]
    again = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": got["run_id"], "wait_s": 0})
    assert again["waiting_approval"]["card"] == card                         # status 同一份
    phone_use.user_stopped(on, "main")
    await drain()


async def test_card_items_not_what_the_task_named_tells_the_model_not_to_ask_for_approval(on, monkeypatch):
    rpc, answers = Rpc(on, background=lambda c: None), []
    _read_as(monkeypatch, _page("好水送到家", ["招牌米粉"]))  # 屏上没写分店：店不拦；商品明确不是要的
    monkeypatch.setattr(on, "nodes", Phone(_money_task(rpc, answers)))
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 5)
    got = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": GOAL, **WANT})
    assert got["status"] == "waiting_approval"
    assert got["waiting_approval"]["card"]["mismatch"][0].startswith("与任务不符：任务要的商品是")
    assert "别批" in got["note"] and "不要叫用户去批" in got["note"]
    phone_use.user_stopped(on, "main")
    await drain()


async def test_shop_named_only_in_goal_text_is_not_compared(on, monkeypatch):
    """目标文字里写了店铺「好水送到家（东站）」，但主模型没填 shop 参数：不比对、不拦（以前会从文字里抠出店名，抠错了还误拦）。"""
    rpc, answers = Rpc(on, background=lambda c: None), []
    _read_as(monkeypatch, _page("某某米粉（西门店）", ["招牌米粉"]))
    monkeypatch.setattr(on, "nodes", Phone(_money_task(rpc, answers)))
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 5)
    got = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": GOAL})
    assert got["status"] == "waiting_approval"
    assert "mismatch" not in got["waiting_approval"]["card"]
    phone_use.user_stopped(on, "main")
    await drain()


def test_wrong_shop_only_when_param_given_and_clearly_different():
    assert phone_pay.wrong_shop("好水送到家（东站）", "某某米粉（西门店）") == "好水送到家（东站）"
    assert phone_pay.wrong_shop(None, "某某米粉（西门店）") is None          # 没填：不比对
    assert phone_pay.wrong_shop("好水送到家（东站）", None) is None          # 屏上没读到店：不拦
    assert phone_pay.wrong_shop("好水送到家（东站）", "好水到家（东站）") is None  # 拿不准：不拦


async def test_wrong_shop_never_shows_a_card_and_goes_back_then_stops(on, monkeypatch):
    rpc, answers = Rpc(on, background=lambda c: None), []
    _read_as(monkeypatch, _page("某某米粉（西门店）", ["招牌米粉 ×3"]))
    monkeypatch.setattr(on, "nodes", Phone(_money_task(rpc, answers, times=3)))
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 5)
    got = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": GOAL, **WANT})
    await drain()
    assert on.db.one("SELECT COUNT(*) n FROM approvals")["n"] == 0           # 一张卡都没出
    assert answers[0]["allowed"] is False and not answers[0].get("stop")
    assert "这不是要的店" in answers[0]["message"] and "返回，重新找「好水送到家（东站）」" in answers[0]["message"]
    assert answers[1]["stop"] is True and len(answers) == 2                  # 再错一次就停下交回
    done = got if got["status"] == "finished" else await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": got["run_id"]})
    assert done["payment"]["state"] == "wrong_shop" and "没找到任务要的店「好水送到家（东站）」" in done["question"]


# ---------- 用户停在卡上：说明停在哪张卡、卡上是什么 ----------
async def test_chat_stop_during_turn_stops_the_task_with_it_and_voids_the_card(on, fake_llm, monkeypatch):
    """11-17 起（delegated 一起停）：phone.use 回了要你批、模型正在写回复时用户按聊天的停止：这一轮派出去的手机任务一起停，卡作废（没有点），
    停止汇报逐件写「已停」和停在哪张卡、卡上是什么，不再说「还在做」。（原 R3-01「只停回复、手机任务还在」已改。）"""
    rpc, answers = Rpc(on, background=lambda c: None), []
    _read_as(monkeypatch, _page("某某米粉（西门店）", ["招牌米粉"], total=None))
    monkeypatch.setattr(phone_pay, "judge", _card_judge)  # 只看停止说明：让这张卡照常出来（真判定在店不对时不出卡，见上一条）
    monkeypatch.setattr(on, "nodes", Phone(_money_task(rpc, answers)))
    calls = {"n": 0}

    async def hook(messages):
        calls["n"] += 1
        if calls["n"] == 2:  # phone.use 已经回了 waiting_approval，模型正在写回复时用户按停止
            on.agent.cancel("main")
            await asyncio.sleep(5)
    fake_llm.hook = hook
    fake_llm.push(tool_call("phone__use", action="run", goal=GOAL, app_hint="某外卖", **WANT))
    turn = await on.agent.run_turn("照上次那单再买一桶水", session_id="main")
    assert turn["status"] == "cancelled"
    report = on.db.one("SELECT content FROM messages WHERE session_id='main' AND json_extract(meta,'$.stop_report')=1")["content"]
    assert "已停：手机任务" in report and "没有跟着停" not in report
    assert "停下时手机停在审批卡上：这一步是在「某外卖」里点「提交订单」" in report and "这张卡已作废，没有点" in report
    note = on.db.one("SELECT content FROM messages WHERE session_id='main' AND json_extract(meta,'$.runtime')='stopped'")["content"]
    assert "已经一起停了" in note and "还在做" not in note.replace("不要说它们还在做", "")
    await drain()
    assert on.db.one("SELECT COUNT(*) n FROM approvals WHERE status='pending'")["n"] == 0  # 卡随任务作废，不再能批
    assert answers and answers[0]["decision"] == "voided"


async def _card_judge(app, run, p):
    page = await phone_pay.read_page(app, run)
    return phone_pay.Verdict("card", "提交订单", page, card={"name": "某外卖", "args": phone_pay.card_args("某外卖", "提交订单", {**page, "total_minor": 0}),
                                                            "package": PKG})


async def test_stop_after_the_turn_ended_keeps_the_card_on_record(on, monkeypatch):
    """模型说完「去卡上批」这一轮就结束了：聊天的停止键不动手机任务和卡（R3-01）；用户在卡上停下时卡作废，记下停在哪张卡、卡面是什么。"""
    rpc, answers = Rpc(on, background=lambda c: None), []
    _read_as(monkeypatch, _page("好水送到家", ["招牌米粉"]))
    monkeypatch.setattr(on, "nodes", Phone(_money_task(rpc, answers)))
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 5)
    got = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": GOAL, **WANT})
    assert got["status"] == "waiting_approval"
    on.agent.cancel("main")
    assert not answers  # 卡还在，手机那一下还在等
    rid = got["run_id"]
    assert (await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "stop", "run_id": rid}))["cancelled"] is True
    await drain()
    lines = "\n".join(phone_use.stop_card_lines(on, "main", 0))
    assert "停下时手机停在审批卡上" in lines and "商品：招牌米粉" in lines and "与任务不符：任务要的商品是" in lines
    assert answers[0]["decision"] == "voided"


async def test_declined_card_is_in_the_result(on, monkeypatch):
    rpc, answers = Rpc(on, background=lambda c: None), []

    async def task(ph, params):
        ph.running = params["run_id"]
        p = {"run_token": params["run_token"], "risk": "outbound", "label": "发送", "app": "com.example.chat", "app_name": "某聊天",
             "detail": "明天见", "approve_key": "k1"}
        answers.append(await rpc.call("phone.task.approve", p, Conn({"phone-1"})))
        ph.running = None
        return {"ok": True, "result": {"ok": False, "outcome": "infeasible", "message": "用户没批，没发", "engine": "mika", "steps": 3}}

    monkeypatch.setattr(on, "nodes", Phone(task))
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 5)
    got = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "给某人发「明天见」"})
    assert got["waiting_approval"]["card"] == {"button": "发送", "content": "明天见"}
    on.sentinel.decide(got["approval_id"], "deny")
    await drain()
    done = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "status", "run_id": got["run_id"]})
    assert done["declined_card"]["label"] == "发送" and done["declined_card"]["card"]["content"] == "明天见"
    assert "拒绝了" in done["declined_card"]["note"]


def use(app):
    return app.tools.get("phone.use").handler


async def test_turn_ended_then_approved_then_done_wakes_the_session(on, fake_llm, monkeypatch):
    """线上 11-11 18:04–18:06：模型一轮只说了「你点允许我就接着走」就结束；用户批准、手机做完，主聊天再无消息。
    现在：run 做完时没有 phone.use 在等，Core 自己起一轮把结果交给模型。"""
    rpc, approved = Rpc(on, background=lambda c: None), asyncio.Event()

    async def task(ph, params):
        ph.running = params["run_id"]
        p = {"run_token": params["run_token"], "risk": "outbound", "label": "提交评价", "app": "com.example.shop", "app_name": "某购物 App",
             "detail": "宝贝很好", "approve_key": "k1"}
        got = await rpc.call("phone.task.approve", p, Conn({"phone-1"}))
        approved.set()
        ph.running = None
        assert got["allowed"] is True
        return {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "评价已经提交，页面显示「评价成功」", "engine": "mika", "steps": 6}}

    monkeypatch.setattr(on, "nodes", Phone(task))
    fake_llm.push(tool_call("phone__use", action="run", goal="在某购物 App 给最近一单写好评并提交", app_hint="某购物 App"),
                  "手机停在「提交评价」前，你在卡上点允许我就接着走。")
    turn = await on.agent.run_turn("帮我给最近一单写个好评", session_id="main")
    assert turn["status"] == "done" and "允许" in turn["text"]
    tool_msg = on.db.one("SELECT content FROM messages WHERE session_id='main' AND role='tool' ORDER BY created_at DESC LIMIT 1")
    assert "waiting_approval" in tool_msg["content"]
    n_before = len(fake_llm.calls)

    aid = on.db.one("SELECT approval_id FROM approvals WHERE status='pending'")["approval_id"]
    fake_llm.push("评价已经提交好了。")
    on.sentinel.decide(aid, "allow_once")
    assert await until(lambda: approved.is_set(), 300)
    await drain()
    await wait_background(on)

    later = fake_llm.calls[n_before:]
    assert later, "run 做完后没有起一轮把结果交给模型"
    assert any("评价已经提交，页面显示「评价成功」" in _texts(c) for c in later)
    last = on.db.one("SELECT content FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at DESC LIMIT 1")
    assert last["content"] == "评价已经提交好了。"
