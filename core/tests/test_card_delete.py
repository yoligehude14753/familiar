# 删聊天里的一张卡（messages.delete 带 presentation_id，用户 11-12「卡片类消息没有删除键」）：
# 只删卡和正文里它的 token，产物留在产物页；气泡删完什么都不剩时整条走普通删除；选项卡不能单删；补推表不再有这张卡。
from __future__ import annotations

import asyncio
import time

import pytest

from pam.store.events import MESSAGE_DELETED, PRESENTATION_DELETED
from pam.chat.presentations import token
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def file_card(app, title="评估"):
    app.session_store.main_session_id()
    app.ws.path("outputs").mkdir(parents=True, exist_ok=True)
    app.ws.path(f"outputs/{title}.md").write_text("# " + title, encoding="utf-8")
    return app.artifacts.publish(f"outputs/{title}.md", "main", title=title)


def host(app, text, *cards):
    mid = app.session_store.add_message("main", "assistant", text, created_at=time.time() - 100)
    app.presentations.bind("main", mid, text)
    return mid


async def history_cards(r, mid):
    m = [x for x in (await r.call("chat.history", {}))["messages"] if x["message_id"] == mid]
    return [p["id"] for p in m[0]["presentations"]] if m else None


async def test_delete_one_card_keeps_text_and_artifact(app):
    a, b = file_card(app, "评估"), file_card(app, "方案")
    mid = host(app, f"做好了 {a['embed_token']} {b['embed_token']}")
    r = rpc(app)
    assert await history_cards(r, mid) == [a["presentation_id"], b["presentation_id"]]
    s0 = app.bus.last_seq()
    assert await r.call("messages.delete", {"message_id": mid, "presentation_id": a["presentation_id"]}) == {"ok": True}
    evs = [(e["event"], e["payload"]) for e in app.bus.since(s0) if e["event"] in (PRESENTATION_DELETED, MESSAGE_DELETED)]
    assert evs == [(PRESENTATION_DELETED, {"session_id": "main", "message_id": mid, "presentation_id": a["presentation_id"]})]
    assert await history_cards(r, mid) == [b["presentation_id"]]
    content = app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"]
    assert a["embed_token"] not in content and b["embed_token"] in content and "做好了" in content
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (a["artifact_id"],))["deleted"] == 0  # 产物去产物页删
    assert not app.db.one("SELECT 1 AS x FROM events WHERE type='delta.presentation' AND json_extract(payload,'$.presentation_id')=?", (a["presentation_id"],))


async def test_last_card_of_cardonly_bubble_deletes_message(app):
    a = file_card(app)
    mid = host(app, a["embed_token"])
    r = rpc(app)
    s0 = app.bus.last_seq()
    out = await r.call("messages.delete", {"message_id": mid, "presentation_id": a["presentation_id"]})
    assert out == {"ok": True, "message_deleted": True}
    assert [e["event"] for e in app.bus.since(s0) if e["event"] in (PRESENTATION_DELETED, MESSAGE_DELETED)] == [MESSAGE_DELETED]
    assert await history_cards(r, mid) is None
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (a["artifact_id"],))["deleted"] == 0


async def test_card_with_its_own_text_version_deletes_message_in_one_go(app):
    """为这张卡发的那条（主动卡：正文只是卡的文字版，meta.category 是卡的 kind）：点一次删卡，消息一起删（用户 11-13 要点两次）。"""
    a = file_card(app)
    mid = app.session_store.add_message("main", "assistant", f"看到了：假的一件事\n做了：假的一步\n\n{a['embed_token']}", created_at=time.time() - 100,
                                meta={"source": "proactive", "category": "file"})
    app.presentations.bind("main", mid, a["embed_token"])
    other = file_card(app, "方案")
    keep = app.session_store.add_message("main", "assistant", f"另有正文 {other['embed_token']}", created_at=time.time() - 90, meta={"source": "proactive", "category": "proactive_card"})
    app.presentations.bind("main", keep, other["embed_token"])
    r = rpc(app)
    assert await r.call("messages.delete", {"message_id": mid, "presentation_id": a["presentation_id"]}) == {"ok": True, "message_deleted": True}
    assert await history_cards(r, mid) is None
    assert await r.call("messages.delete", {"message_id": keep, "presentation_id": other["presentation_id"]}) == {"ok": True}  # 不是为这张卡发的：只删卡、留正文
    assert "另有正文" in app.db.one("SELECT content FROM messages WHERE message_id=?", (keep,))["content"]


async def test_card_on_merged_step(app):
    """只挂卡没正文的那一步并进下一条有正文的回复：端上拿的是有正文那条的 id，也能删。"""
    a = file_card(app)
    app.session_store.main_session_id()
    app.session_store.add_message("main", "user", "做一份", created_at=time.time() - 200)
    step = app.session_store.add_message("main", "assistant", "", created_at=time.time() - 150)
    app.presentations.bind("main", step, a["embed_token"])
    mid = app.session_store.add_message("main", "assistant", "给你", created_at=time.time() - 100)
    r = rpc(app)
    assert await history_cards(r, mid) == [a["presentation_id"]]
    assert await r.call("messages.delete", {"message_id": mid, "presentation_id": a["presentation_id"]}) == {"ok": True}
    assert await history_cards(r, mid) == []


async def test_option_card_and_errors(app):
    app.session_store.main_session_id()
    opt = app.presentations.create("option", {"options": [{"label": "好"}, {"label": "改"}]}, "main")
    mid = host(app, "要我继续吗 " + opt["embed_token"])
    r = rpc(app)
    with pytest.raises(RpcError) as e:
        await r.call("messages.delete", {"message_id": mid, "presentation_id": opt["presentation_id"]})
    assert e.value.code == "not_deletable"
    with pytest.raises(RpcError) as e:
        await r.call("messages.delete", {"message_id": mid, "presentation_id": "wgt_000000000000"})
    assert e.value.code == "not_found"
    u = app.session_store.add_message("main", "user", "我说的 " + token(opt["presentation_id"]))
    with pytest.raises(RpcError) as e:
        await r.call("messages.delete", {"message_id": u, "presentation_id": opt["presentation_id"]})
    assert e.value.code == "not_deletable"


async def test_card_still_in_progress_is_refused_until_it_ends(app):
    """删卡不能让事还在后台跑：运行中的工作流 / 浏览器任务、没点的遗忘预览回 in_progress；结束后同一张卡能删。"""
    app.session_store.main_session_id()
    r = rpc(app)

    hosts = {}

    async def attempt(card):
        mid = hosts.setdefault(card["presentation_id"], host(app, "在做 " + card["embed_token"]))  # 卡绑在第一次那条上，再试还是那条
        return await r.call("messages.delete", {"message_id": mid, "presentation_id": card["presentation_id"]})

    wf = app.presentations.create("workflow_run", {"run_id": "wfr_none", "name": "x", "title": "x", "phases": []}, "main")
    mid = host(app, "跑着 " + wf["embed_token"])
    app.presentations._update_state(app.presentations.get(wf["presentation_id"]), {"status": "running"})
    with pytest.raises(RpcError) as e:
        await r.call("messages.delete", {"message_id": mid, "presentation_id": wf["presentation_id"]})
    assert e.value.code == "in_progress"
    assert await history_cards(r, mid) == [wf["presentation_id"]]  # 卡还在
    app.presentations._update_state(app.presentations.get(wf["presentation_id"]), {"status": "done"})
    assert await r.call("messages.delete", {"message_id": mid, "presentation_id": wf["presentation_id"]}) == {"ok": True}  # 气泡还有正文，只删卡

    br = app.presentations.create("browser_task", {"browserTask": {"status": "running"}}, "main")
    with pytest.raises(RpcError) as e:
        await attempt(br)
    assert e.value.code == "in_progress"
    with app.db.write() as c:
        c.execute("UPDATE presentations SET data=? WHERE presentation_id=?", ('{"browserTask": {"status": "completed"}}', br["presentation_id"]))
    assert (await attempt(br))["ok"]

    fg = app.presentations.create("forget", {"plan_id": "p1", "topic": "x", "status": "pending", "categories": [], "expires_at": int((time.time() + 600) * 1000)}, "main")
    with pytest.raises(RpcError) as e:
        await attempt(fg)
    assert e.value.code == "in_progress"
    app.presentations._update_state(app.presentations.get(fg["presentation_id"]), {"status": "cancelled"})
    assert (await attempt(fg))["ok"]


async def test_proactive_message_with_option_card_deletes_whole_message(app):
    from pam.initiative import proactive_ledger as ledger

    app.session_store.main_session_id()
    opt = app.presentations.create("option", {"prompt": "", "options": [{"text": "选天津西"}, {"text": "先不用"}]}, "main")
    mid = app.session_store.post_agent_message("main", "你提过的事 " + opt["embed_token"], meta={"source": "proactive", "category": "H"})
    app.presentations.bind("main", mid, "你提过的事 " + opt["embed_token"])
    ledger.log_outcome(app, None, {"key": "msg:H:1", "category": "H", "fp_text": "你提过的事"}, "delivered", "你提过的事", priority="regular", message_id=mid)
    r = rpc(app)
    assert await r.call("messages.delete", {"message_id": mid}) == {"ok": True}
    ids = [m["message_id"] for m in (await r.call("chat.history", {}))["messages"]]
    assert mid not in ids
    assert not app.db.one("SELECT 1 AS x FROM presentations WHERE presentation_id=?", (opt["presentation_id"],))
    assert app.db.one("SELECT 1 AS x FROM proactive_log WHERE message_id=? AND outcome='delivered'", (mid,))
