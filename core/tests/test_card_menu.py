# 卡的「⋯」菜单（docs/design/unified-card-shell.md）：菜单项由 Core 按卡的类型声明（chat/card_menu.py），端上只画项、调 call。
# 用例：1 聊天里的卡（文件卡有删除、选项卡没有；call 指向的现有方法真的能用） 2 审批卡：待批没有任何项（按钮仍是 approval.decide 的选项），已结束才有删除
#       3 主动卡：菜单有「不再提醒」+ 删除；删掉所在消息后发现列表里不会复活 4 发现列表条目的菜单（不再提醒 = card.act mute，删除 = card.act no，不新增方法）
#       5 手机任务卡：进行中没有，结束了才有 6 call 的方法只在白名单里
from __future__ import annotations

import asyncio

import pytest
from approval_helpers import label_card
from test_approval_delete import card as approval_card
from test_card_delete import file_card, host
from test_proactive_dedup import first_card
from test_proactive_dedup import phone  # noqa: F401
from test_proactive_event_chain import phone as _phone  # noqa: F401

from pam.chat import card_menu
from pam.entry.rpc import Rpc


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


async def hist(app):
    return (await rpc(app).call("chat.history", {"limit": 50}))["messages"]


def menu_of(p: dict) -> dict:
    return {x["id"]: x for x in p["menu"]}


async def test_file_card_has_delete_and_the_call_works(app):
    a = file_card(app)
    mid = host(app, f"做好了 {a['embed_token']}")
    r = rpc(app)
    m = next(x for x in await hist(app) if x["message_id"] == mid)
    [p] = m["presentations"]
    d = menu_of(p)["delete"]
    assert d["danger"] and d["confirm"]["title"] and d["call"] == {"method": "messages.delete", "params": {"message_id": mid, "presentation_id": a["presentation_id"]}}
    assert "mute" not in menu_of(p)
    await r.call(d["call"]["method"], d["call"]["params"])  # 端上就是原样调它
    assert not app.db.one("SELECT 1 AS x FROM presentations WHERE presentation_id=?", (a["presentation_id"],))


async def test_option_card_has_no_delete(app):
    mid = app.session_store.add_message("main", "assistant", "选哪个？")
    opt = app.presentations.create("option", {"prompt": "", "options": [{"text": "甲"}, {"text": "乙"}]}, "main")
    app.presentations.bind("main", mid, "选哪个？ " + opt["embed_token"])
    m = next(x for x in await hist(app) if x["message_id"] == mid)
    assert [p["menu"] for p in m["presentations"] if p["kind"] == "option"] == [[]]


async def test_pending_approval_has_no_menu_and_keeps_its_buttons(app):
    aid = approval_card(app, "apr_menu_p")
    label_card(app, aid)
    [a] = [x for x in (await rpc(app).call("approvals.list", {"session_id": "main"}))["approvals"] if x["approval_id"] == aid]
    assert a["status"] == "pending" and a["menu"] == []
    assert any(o["id"] == "allow_once" for o in a["options"])  # 按钮没动：仍是 approval.decide 的选项


async def test_finished_approval_menu_deletes_through_approvals_delete(app):
    aid = approval_card(app, "apr_menu_d", status="approved")
    [a] = [x for x in (await rpc(app).call("approvals.list", {"session_id": "main"}))["approvals"] if x["approval_id"] == aid]
    [d] = a["menu"]
    assert d["id"] == "delete" and d["call"] == {"method": "approvals.delete", "params": {"approval_id": aid}}
    await rpc(app).call(d["call"]["method"], d["call"]["params"])
    assert aid not in [x["approval_id"] for x in (await rpc(app).call("approvals.list", {"session_id": "main"}))["approvals"]]


async def proactive_card_in_history(app, iid):
    for m in await hist(app):
        for p in m["presentations"]:
            if p["kind"] == "proactive_card" and iid in [i["item_id"] for i in p["data"]["items"]]:
                return m, p
    raise AssertionError("历史里没有这张主动卡")


async def test_proactive_card_menu_has_mute_and_delete_and_delete_does_not_resurrect(phone, fake_llm):  # noqa: F811
    app = phone
    c = await first_card(app, fake_llm)
    iid = c["item_id"]
    r = rpc(app)
    m, p = await proactive_card_in_history(app, iid)
    menu = menu_of(p)
    assert menu["mute"]["call"] == {"method": "proactive.mute", "params": {"message_id": m["message_id"]}} and not menu["mute"].get("done")
    assert menu["delete"]["call"]["method"] == "messages.delete"
    assert iid in [x["item_id"] for x in (await r.call("proactive.discover.list", {}))["items"]]
    await r.call(menu["delete"]["call"]["method"], menu["delete"]["call"]["params"])  # 点菜单里的删除
    # 发现列表里不会复活：那条消息和卡都没了，库里那一项虽然还是「没处理」，列表不再给它（删除的现有行为，见 proactive_exits.list）
    assert iid not in [x["item_id"] for x in (await r.call("proactive.discover.list", {}))["items"]]
    assert app.proactive_exits.gone(app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))) == "deleted"
    assert not any(p["kind"] == "proactive_card" for m in await hist(app) for p in m["presentations"])


async def test_proactive_card_mute_through_menu_marks_done(phone, fake_llm):  # noqa: F811
    app = phone
    c = await first_card(app, fake_llm)
    r = rpc(app)
    m, p = await proactive_card_in_history(app, c["item_id"])
    call = menu_of(p)["mute"]["call"]
    await r.call(call["method"], call["params"])
    assert app.db.one("SELECT status FROM proactive_exits WHERE item_id=?", (c["item_id"],))["status"] == "declined"
    _, p2 = await proactive_card_in_history(app, c["item_id"])
    assert menu_of(p2)["mute"]["done"] is True


async def test_discovery_list_item_menu_uses_card_act_only(phone, fake_llm):  # noqa: F811
    app = phone
    c = await first_card(app, fake_llm)
    r = rpc(app)
    [it] = [x for x in (await r.call("proactive.discover.list", {}))["items"] if x["item_id"] == c["item_id"]]
    menu = {x["id"]: x for x in it["menu"]}
    assert menu["mute"]["call"] == {"method": "proactive.card.act", "params": {"item_id": c["item_id"], "action": "mute"}}
    assert menu["delete"]["call"] == {"method": "proactive.card.act", "params": {"item_id": c["item_id"], "action": "no"}}  # 删除 = 收起这一项，不新增方法
    assert menu["delete"]["confirm"]["body"]
    assert it["mute"] and it["mute"]["label"]  # 旧字段 item.mute 保留 0.4.0.3 一个版本（旧客户端还在读它画按钮）
    await r.call("proactive.card.act", menu["delete"]["call"]["params"])
    assert c["item_id"] not in [x["item_id"] for x in (await r.call("proactive.discover.list", {}))["items"]]


def test_phone_menu_only_when_ended(app):
    assert card_menu.for_phone(app, "m1", {"state": "running"}) == []
    assert card_menu.for_phone(app, "m1", {}) == []
    [d] = card_menu.for_phone(app, "m1", {"state": "done"})
    assert d["call"] == {"method": "messages.delete", "params": {"message_id": "m1"}} and d["confirm"]["title"]
    assert card_menu.for_phone(app, "m1", {"state": "not_done"})


def test_calls_are_whitelisted(app):
    assert card_menu.CALLS == {"messages.delete", "approvals.delete", "proactive.card.act", "proactive.mute"}
    with pytest.raises(AssertionError):
        card_menu._item("delete", "x", "goals.delete", {})


# ---------- 推送事件也带最新 menu（端上直播里推来的卡不用等刷新才有菜单；状态变了 menu 跟着刷新） ----------
def captured(app):
    got: list[dict] = []
    app.bus.observe(got.append)
    return got


def of(got, name, **match):
    return [e["payload"] for e in got if e["event"] == name and all(e["payload"].get(k) == v for k, v in match.items())]


def test_new_card_event_carries_menu(app):
    got = captured(app)
    a = file_card(app)
    mid = host(app, f"做好了 {a['embed_token']}")
    evs = of(got, "delta.presentation", presentation_id=a["presentation_id"])
    assert evs, "绑定时没推 delta.presentation"
    d = {x["id"]: x for x in evs[-1]["menu"]}["delete"]
    assert d["call"] == {"method": "messages.delete", "params": {"message_id": mid, "presentation_id": a["presentation_id"]}}


def test_option_card_event_menu_is_empty(app):
    got = captured(app)
    mid = app.session_store.add_message("main", "assistant", "选哪个？")
    opt = app.presentations.create("option", {"prompt": "", "options": [{"text": "甲"}, {"text": "乙"}]}, "main")
    app.presentations.bind("main", mid, "选哪个？ " + opt["embed_token"])
    assert [e["menu"] for e in of(got, "delta.presentation", presentation_id=opt["presentation_id"])] == [[]] * len(of(got, "delta.presentation", presentation_id=opt["presentation_id"]))


def test_approval_events_menu_follows_status(app):
    got = captured(app)
    aid = approval_card(app, "apr_menu_ev")
    app.sentinel.decide(aid, "allow_once")
    decided = of(got, "approval.decided", approval_id=aid)
    assert decided and decided[-1]["status"] == "approved"
    assert [x["id"] for x in decided[-1]["menu"]] == ["delete"]  # 批准后才允许删
    assert decided[-1]["menu"][0]["call"] == {"method": "approvals.delete", "params": {"approval_id": aid}}


def test_pending_approval_request_event_has_empty_menu(app):
    got = captured(app)
    aid = approval_card(app, "apr_menu_req")
    row = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
    assert app.sentinel.view(row)["menu"] == [] and app.sentinel.view(row)["status"] == "pending"
    assert not [e for e in of(got, "approval.decided", approval_id=aid)]


def test_phone_event_menu_follows_state(app):
    from pam.phone import phone_card

    got = captured(app)
    phone_card._emit_card(app, "main", "m_ph", "tc1", {"run_id": "r1", "state": "running"})
    phone_card._emit_card(app, "main", "m_ph", "tc1", {"run_id": "r1", "state": "done"})
    ph = [p["phone"] for p in of(got, "delta.tool_progress", tool_call_id="tc1")]
    assert ph[0]["menu"] == [] and [x["id"] for x in ph[1]["menu"]] == ["delete"]
    assert ph[1]["menu"][0]["call"] == {"method": "messages.delete", "params": {"message_id": "m_ph"}}


async def test_proactive_card_events_carry_menu_and_refresh_on_mute(phone, fake_llm):  # noqa: F811
    app = phone
    c = await first_card(app, fake_llm)
    got = captured(app)
    m, p = await proactive_card_in_history(app, c["item_id"])
    call = menu_of(p)["mute"]["call"]
    await rpc(app).call(call["method"], call["params"])
    upd = of(got, "proactive.card.updated", item_id=c["item_id"])
    assert upd and "menu" in upd[-1]  # 发现列表条目的事件带 menu（状态已不是 new：没有 mute / delete 项）
    assert upd[-1]["menu"] == []
    pres = [e for e in of(got, "delta.presentation", presentation_id=p["presentation_id"]) if e.get("update")]
    assert pres and {x["id"]: x for x in pres[-1]["menu"]}["mute"]["done"] is True  # 聊天卡的更新事件里「不再提醒」已是 done


async def test_card_updated_event_carries_muted(phone, fake_llm):  # noqa: F811
    app = phone
    c = await first_card(app, fake_llm)
    got = captured(app)
    m, p = await proactive_card_in_history(app, c["item_id"])
    call = menu_of(p)["mute"]["call"]
    await rpc(app).call(call["method"], call["params"])  # 点「不再提醒」
    upd = of(got, "proactive.card.updated", item_id=c["item_id"])
    assert upd[-1]["status"] == "declined" and upd[-1]["muted"] is True
    assert upd[-1].get("muted_kind")  # Core 已记下的那一类（proactive_dont 的 label），不新造
    _, p2 = await proactive_card_in_history(app, c["item_id"])
    assert menu_of(p2)["mute"]["done"] is True  # 和菜单的 done 同一来源


async def test_card_updated_event_muted_false_for_other_exits(phone, fake_llm):  # noqa: F811
    app = phone
    c = await first_card(app, fake_llm)
    got = captured(app)
    await rpc(app).call("proactive.card.act", {"item_id": c["item_id"], "action": "no"})  # 「不用管」：只收起，不记不再提醒
    upd = of(got, "proactive.card.updated", item_id=c["item_id"])
    assert upd and upd[-1]["status"] == "declined" and upd[-1]["muted"] is False and "muted_kind" not in upd[-1]
