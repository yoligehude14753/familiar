# 主动卡拆单并卡（11-20 三亚机票 / 住宿）：同一条消息拆出的两件事不能因为 seen 一样就并成一张（标题住宿、正文机票）；
# 确需并时标题、按钮、工单跟正文一起换；判断提示词不把「车票、住宿」绑成一类联想；手机选 App 只认用户原话。假模型，不连真服务。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json

from conftest import step_of  # noqa: F401
from test_phone_center import Phone, done, drain, on, rpc, use  # noqa: F401
from test_proactive_exits import daytime, post  # noqa: F401

from pam.base.tool_api import ToolContext
from pam.initiative.proactive_triggers import KIND_RULES
from pam.phone import phone_use
from pam.store.db import now

ORIGIN = "event:com.tencent.mm:L"
SEEN = "微信里 L 刚发来：周五晚上走，周日晚上回，下个周末去三亚吧"


def work(app, tid: str, wid: str, part_of: str | None = None) -> str:
    """一条触发 + 它的工单（part_of：一批判断里拆出的另一件事，挂在第一件的触发上）。"""
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_triggers(trigger_id,kind,key,origin,payload,created_at) VALUES(?,?,?,?,?,?)",
                  (tid, "event", tid + ("+1" if part_of else ""), ORIGIN, json.dumps({"part_of": part_of} if part_of else {}), now()))
        c.execute("INSERT INTO proactive_work(work_id,trigger_id,kind,origin,created_at,updated_at) VALUES(?,?,?,?,?,?)", (wid, tid, "event", ORIGIN, now(), now()))
    return wid


def card(app, topic, button, wid, **kw):
    return post(app, topic=topic, exit="one_step", kind="event", origin=ORIGIN, seen=kw.pop("seen", SEEN), did=kw.pop("did", f"要不要我去{topic}？"),
                button=(button, "confirm"), work_id=wid, do=kw.pop("do", f"去{topic}"), **kw)


def test_siblings_from_one_batch_are_two_cards(app, daytime):
    a = work(app, "trg_a", "pwk_a")
    b = work(app, "trg_b", "pwk_b", part_of="trg_a")
    stay = card(app, "三亚住宿", "去订三亚住宿", b)
    air = card(app, "三亚往返机票", "去查机票", a)
    assert air["item_id"] != stay["item_id"]  # seen 一样也是两件事
    got = {r["topic"]: (r["button_label"], r["work_id"]) for r in app.db.all("SELECT * FROM proactive_exits")}
    assert got == {"三亚住宿": ("去订三亚住宿", "pwk_b"), "三亚往返机票": ("去查机票", "pwk_a")}


def test_same_action_merges_and_changed_button_gets_new_id(app, daytime):
    a = work(app, "trg_x", "pwk_x")
    b = work(app, "trg_y", "pwk_y")  # 不同批的另一条消息：同一件事的后续，照常并
    old = card(app, "三亚住宿", "去订三亚住宿", a, dismiss="先不订")
    before = app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (old["item_id"],))
    new = card(app, "周末三亚住宿", "去订三亚住宿", b, did=before["did"], do=before["do"], dismiss="不用了", why="来自：微信")
    assert new["item_id"] == old["item_id"] and app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"] == 1
    r = app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (old["item_id"],))
    assert (r["topic"], r["button_label"], r["dismiss_label"], r["work_id"], r["do"], r["why"]) == ("周末三亚住宿", "去订三亚住宿", "不用了", "pwk_y", before["do"], "来自：微信")
    assert r["did"] == before["did"]
    flight = card(app, "三亚往返机票", "去查机票", b, did=before["did"], do=before["do"])
    assert flight["item_id"] != old["item_id"]
    assert app.proactive_exits.get(old["item_id"])["button"]["label"] == "去订三亚住宿"


def test_judge_rules_do_not_pair_ticket_with_lodging():
    rule = KIND_RULES["event"]
    assert "车票、住宿" not in rule and "没提住宿" in rule and "同一次出行意图只出一张卡" in rule
    from pam import prompts
    assert "往返" in prompts.render("steps/proactive_judge")


# ---------- 手机选 App：只认用户原话 ----------
async def run_goal(on, monkeypatch, goal, hint=None, turn=None, origin="chat"):
    ph = Phone(rpc(on), {"酒店": lambda p, q: _done(), "机票": lambda p, q: _done()})
    monkeypatch.setattr(on, "nodes", ph)
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 0.05)
    a = {"action": "run", "goal": goal, **({"app_hint": hint} if hint else {})}
    await use(on)(on, ToolContext(session_id="main", origin=origin, turn=turn or {}, turn_id=NO_TURN, allow=ALLOW_ALL), a)
    await drain()
    return ph.sent("phone.task")[-1]


async def _done():
    return done()


async def test_model_picked_app_is_corrected_to_default_when_user_did_not_name(on, monkeypatch):
    p = await run_goal(on, monkeypatch, "订三亚的酒店，周五入住", hint="飞猪")
    assert p["app_hint"] == "美团" and "不用飞猪" in p["goal"]
    # 主动核实：手机这一下是后台 worker 派出去的（origin=proactive_work，没有他的话可读），X2-01 的授权闸只给这个来源放行；
    # 这里 goal 里的携程是主模型写的，用户没点名
    p = await run_goal(on, monkeypatch, "在携程旅行 App 里只读查三亚机票价格", hint="携程旅行", origin="proactive_work")
    assert p["app_hint"] == "美团"
    p = await run_goal(on, monkeypatch, "在携程旅行 App 里只读查三亚机票价格", origin="proactive_work")  # 没填 hint、goal 里有携程：也不算点名
    assert p["app_hint"] == "美团"


async def test_user_named_app_is_kept_even_if_it_is_ctrip_or_fliggy(on, monkeypatch):
    p = await run_goal(on, monkeypatch, "订三亚的酒店", hint="飞猪", turn={"user_text": "用飞猪订三亚的酒店"})
    assert p["app_hint"] == "飞猪" and "不用" not in p["goal"]
    p = await run_goal(on, monkeypatch, "订三亚的机票", hint="携程旅行", turn={"user_text": "你去携程订机票"})
    assert p["app_hint"] == "携程旅行"
    p = await run_goal(on, monkeypatch, "订三亚的机票", turn={"user_text": "你去携程订机票"})  # 没填 hint：用户点名了就不补美团
    assert "app_hint" not in p
    p = await run_goal(on, monkeypatch, "订三亚的机票", hint="美团", turn={"user_text": "你去携程订机票"})  # 点名的是携程、模型填了美团：不动它（不替用户改成别的）
    assert p["app_hint"] == "美团"


async def test_card_approved_intent_and_last_user_message_count_as_user_words(on, monkeypatch):
    it = post(on, topic="订三亚酒店", exit="one_step", kind="event", button=("去携程订", "confirm"), do="在携程订三亚酒店两晚")
    from card_click import click

    ack = await click(on.proactive_exits, it["item_id"])
    ctx = on.proactive_exits.confirm_context(it["item_id"], ack["attempt_id"])  # 点卡 / 聊天里同意时放进 ctx.turn["proactive"] 的就是它（读认领时冻结的快照）
    assert "携程" in ctx["said"] and "来自" not in ctx["said"]
    p = await run_goal(on, monkeypatch, "订三亚酒店", hint="携程旅行", turn={"proactive": ctx}, origin="proactive_work")
    assert p["app_hint"] == "携程旅行"  # 卡上他批准的做法点了名
    from pam.chat.session_store import last_user_text
    on.session_store.add_message("main", "user", "订酒店用携程", meta={})
    on.session_store.add_message("main", "user", "[运行时说明]", meta={"hidden": True})
    assert last_user_text(on.db, "main") == "订酒店用携程"
    p = await run_goal(on, monkeypatch, "订三亚酒店", hint="携程旅行", turn={"user_text": "", "last_user_text": "订酒店用携程"}, origin="handoff")
    assert p["app_hint"] == "携程旅行"  # 交回那一轮：看他最近一句
    # 主动轮没有人说话：X2-01 授权闸起不再派手机任务（旧行为是派出去但 app 用默认值），
    # 所以这里断言「不派」而不是「app_hint == 美团」。
    before = len(phone_use.RUNS)
    out = await use(on)(on, ToolContext(session_id="main", origin="proactive",
                                        turn={"user_text": "", "last_user_text": "订酒店用携程"}, turn_id=NO_TURN, allow=ALLOW_ALL),
                         {"action": "run", "goal": "订三亚酒店", "app_hint": "携程旅行"})
    assert out.get("not_run") is True and out.get("code") == "phone_authorization_required"
    assert len(phone_use.RUNS) == before
