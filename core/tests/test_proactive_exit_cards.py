# 主动出口卡（proactive_exits，presentation kind proactive_card）：proactive.work.done → 主聊天一张卡、每件事各发一条、节制挡住先存后合发、
# 有时效的另发、「打开」返回文件、channel=goal 的中间步骤不进主聊天；proactive.card.act / proactive.discover.list / proactive.card.inject。
# （旧主动结果卡及其两个接口、专用表已随 M61 删除。）
from __future__ import annotations
from card_click import click, retry_click  # noqa: F401

import json
from datetime import datetime, timedelta

import pytest
from pam.initiative import proactive_settings as ps
from pam.store.events import (
    BOT_MESSAGE,
    DELTA_PRESENTATION,
    PROACTIVE_OFFER_ACTED,
    PROACTIVE_WORK_DONE,
)
from pam.chat.presentations import token
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


def at(app, monkeypatch, hour: int, minute: int = 0, day: int = 0) -> datetime:
    t = (datetime.now(app.tasks.tz) + timedelta(days=day)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app=None: t)
    return t


@pytest.fixture(autouse=True)
def daytime(app, monkeypatch):
    """出口卡要过通知节制：「现在」固定成当天 15:00（不在安静时段）；测安静时段的用例自己改。"""
    at(app, monkeypatch, 15)


def events(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


# ---------- 新结果：proactive.work.done → proactive_exits ----------
def done(app, title="西藏路书整理", **extra):
    a = app.artifacts.create(title, f"# {title}\n\n正文", session_id=None)
    app.bus.emit(PROACTIVE_WORK_DONE, {"artifact_id": a["artifact_id"], "title": title, "summary": f"{title}的摘要。还有第二句。", "reason": "你上周存了一份西藏路书",
                                       "trigger_kind": "material", **extra})
    return a["artifact_id"]


def exit_of(app, aid: str) -> dict:
    return app.db.one("SELECT * FROM proactive_exits WHERE artifact_id=?", (aid,))


def test_work_done_button_text_comes_from_the_model_brief(app, monkeypatch):
    """做完的卡上打开成果的按钮字是判断那一步写的（brief.button）；它没写才兜底成「查看」（CORE-207）。"""
    monkeypatch.setattr(app.proactive_exits, "_brief", lambda wid: {"button": "看路书", "seen": "你存了一份路书", "_kind": "material"} if wid else {})
    aid = done(app, work_id="w_btn")
    assert app.proactive_exits.get(exit_of(app, aid)["item_id"])["button"] == {"label": "看路书", "action": "open"}
    aid2 = done(app, "另一份", work_id="")
    assert app.proactive_exits.get(exit_of(app, aid2)["item_id"])["button"] == {"label": "查看", "action": "open"}


def test_work_done_button_falls_back_to_localised_view_text(app, monkeypatch):
    """判断那一步没写按钮字（button 缺字段 / 空串 / 只有空白）时，做完的卡兜底成本地化的「查看」/「Open」，不是空串（CORE-207）。
    空串在端上等于「没有这个按钮」：一张写着「做完了」的卡却点不开那份成果。兜底走 _t 这条 i18n 通道，不写死单语言。"""
    monkeypatch.setattr(app.proactive_exits, "_brief", lambda wid: {"button": "   ", "seen": "你存了一份路书", "_kind": "material"} if wid else {})
    aid = done(app, "空白按钮", work_id="w_btn_blank")
    assert app.proactive_exits.get(exit_of(app, aid)["item_id"])["button"] == {"label": "查看", "action": "open"}
    assert app.db.one("SELECT button_label FROM proactive_exits WHERE artifact_id=?", (aid,))["button_label"] == "查看"
    app.cfg.language = "en"
    try:
        aid2 = done(app, "English one", work_id="w_btn_blank_en")
        assert app.proactive_exits.get(exit_of(app, aid2)["item_id"])["button"] == {"label": "Open", "action": "open"}
    finally:
        app.cfg.language = "zh"
    # 别的卡照旧：模型没写字的按钮不显示（兜底只给「打开成果」这一种）
    n = app.proactive_exits.post(exit="notice", seen="看到了一件事", did="记下一件事", button=("", "ack"), topic="没写字", kind="material")
    assert app.proactive_exits.get(n["item_id"])["button"] == {"label": "", "action": "ack"}


def test_work_done_card_in_main_chat_and_each_result_its_own_message(app):
    q = app.bus.subscribe()
    aid = done(app)
    evs = events(q)
    bots = [e["payload"] for e in evs if e["event"] == BOT_MESSAGE]
    assert len(bots) == 1 and bots[0]["source"] == "proactive" and bots[0]["route"] in ("in_app", "push")
    cards = [e["payload"] for e in evs if e["event"] == DELTA_PRESENTATION and e["payload"]["kind"] == "proactive_card"]
    assert len(cards) == 1 and cards[0]["session_id"] == app.session_store.main_session_id() and not cards[0].get("update")
    it = cards[0]["data"]["items"][0]
    assert it["artifact_id"] == aid and it["exit"] == "done" and it["button"] == {"label": "查看", "action": "open"}  # 做完的事件里没有模型写的按钮字：兜底成「查看」（CORE-207），点得开那份成果
    assert it["file"]["artifact_id"] == aid and it["status"] == "new" and "西藏路书整理" in it["did"]
    # 卡在 chat.history 里（刷新后还在）；消息 meta 是出口卡
    pres = app.presentations.for_message(cards[0]["host_message_id"])
    assert pres[0]["kind"] == "proactive_card"
    m = app.db.one("SELECT content, meta FROM messages WHERE message_id=?", (cards[0]["host_message_id"],))
    meta = json.loads(m["meta"])
    assert meta["category"] == "proactive_card" and meta["item_ids"] == [it["item_id"]]

    # 同一天第二份：自己发一条、在对话最新的位置（不并进上面那张：那张可能早就不在他眼前了），原卡不动
    aid2 = done(app, title="川藏线天气")
    evs = events(q)
    [bot] = [e["payload"] for e in evs if e["event"] == BOT_MESSAGE]
    [new] = [e["payload"] for e in evs if e["event"] == DELTA_PRESENTATION and e["payload"]["kind"] == "proactive_card"]
    assert not new.get("update") and [x["artifact_id"] for x in new["data"]["items"]] == [aid2] and new["presentation_id"] != cards[0]["presentation_id"]
    assert exit_of(app, aid2)["message_id"] == new["host_message_id"] == bot["message_id"] != cards[0]["host_message_id"]
    content = app.db.one("SELECT content FROM messages WHERE message_id=?", (cards[0]["host_message_id"],))["content"]
    assert content == m["content"] and token(cards[0]["presentation_id"]) in content
    last = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at DESC, rowid DESC LIMIT 1", (app.session_store.main_session_id(),))
    assert last["message_id"] == new["host_message_id"]
    # 同主题又做完一份（另一份文件）：照样记一条、照样发一条——做不做这一份是判断那一步定的，出口不按「几天内出过同主题」丢结果
    n = app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"]
    done(app, title="川藏线天气")
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"] == n + 1 and len([e for e in events(q) if e["event"] == BOT_MESSAGE]) == 1


def test_gate_holds_then_flush_sends_each_card(app, monkeypatch):
    """主动消息暂停着：事照常做完，条目先存着（held_reason、没有 presentation）；取消暂停后各发一条。安静时段不压卡（另有用例）。"""
    until = ps.now_local(app) + timedelta(hours=3)
    monkeypatch.setattr(ps, "snoozed_until", lambda app: until)
    a1, a2 = done(app, title="夜里第一份"), done(app, title="夜里第二份")
    rows = [exit_of(app, a) for a in (a1, a2)]
    assert all(r["held_reason"] == "暂停中" and r["presentation_id"] is None for r in rows)
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE kind='proactive_card'")["n"] == 0
    assert app.proactive_exits.flush() == 0  # 还暂停着：不放
    monkeypatch.setattr(ps, "snoozed_until", lambda app: None)
    assert app.proactive_exits.flush() == 2
    rows = [exit_of(app, a) for a in (a1, a2)]
    assert rows[0]["presentation_id"] and rows[1]["presentation_id"] and rows[0]["presentation_id"] != rows[1]["presentation_id"] and all(r["held_reason"] is None for r in rows)
    assert [[x["item_id"] for x in app.presentations.get(r["presentation_id"])["data"]["items"]] for r in rows] == [[r["item_id"]] for r in rows]
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=? AND role='assistant'", (app.session_store.main_session_id(),))["n"] == 2
    assert app.proactive_exits.flush() == 0  # 发过的不再发


def test_timely_posts_separate_card(app):
    """同一天已经有一张卡：有时效的不并进去，另发一条。"""
    done(app)
    first = app.db.one("SELECT presentation_id, message_id FROM proactive_exits")
    t = app.proactive_exits.post(exit="done", seen="明天 9 点的航班改到 11 点", did="改了接机提醒", button=("打开", "open"), topic="航班改签", kind="calendar", timely=True)
    assert t["timely"] and t["status"] == "new"
    row = app.db.one("SELECT presentation_id, message_id, held_reason FROM proactive_exits WHERE item_id=?", (t["item_id"],))
    assert row["presentation_id"] and row["presentation_id"] != first["presentation_id"] and row["message_id"] != first["message_id"]
    meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (row["message_id"],))["meta"])
    assert meta["priority"] == "high" and meta["item_ids"] == [t["item_id"]]


async def test_open_returns_file(app):
    aid = done(app)
    it = exit_of(app, aid)
    r = await app.proactive_exits.act(it["item_id"], "open")
    assert r["file"]["artifact_id"] == aid and r["item"]["status"] == "acted"
    r = await app.proactive_exits.act(it["item_id"], "open")  # 点过再点：照样给文件
    assert r["file"]["artifact_id"] == aid
    with pytest.raises(ValueError):
        await click(app.proactive_exits, it["item_id"], "confirm")  # 这一条只有 open / no


async def test_no_on_done_is_not_a_decline(app):
    """做完的点「不要」：只收起这一张（PROACTIVE_OFFER_ACTED 没有、「你说过不要的事」里也没有）。"""
    from pam.initiative import proactive_dont

    aid = done(app)
    it = exit_of(app, aid)
    q = app.bus.subscribe()
    r = await app.proactive_exits.act(it["item_id"], "no")
    assert r["item"]["status"] == "declined"
    assert not [e for e in events(q) if e["event"] == PROACTIVE_OFFER_ACTED]
    assert proactive_dont.active(app.db) == []


def test_goal_channel_step_not_in_main_chat(app):
    """多步计划的中间步（channel=goal）：不进主聊天、不记出口条目（目标旁聊里有）。"""
    q = app.bus.subscribe()
    done(app, title="第二步：住宿", channel="goal")
    assert not [e for e in events(q) if e["event"] in (BOT_MESSAGE, DELTA_PRESENTATION)]
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"] == 0


def test_proactive_module_off_no_card(app):
    app.modules.set("proactive", False)
    done(app)
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE kind='proactive_card'")["n"] == 0


async def test_rpc_card_act_and_discover(client, app, fake_llm):  # noqa: F811
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    r = await w.req("proactive.plan.get", {"goal_id": "goal_none"}, timeout=10)
    assert r["ok"] and r["result"]["plan"] is None
    # 新出口：proactive.card.act / proactive.discover.list
    aid = done(app)
    iid = exit_of(app, aid)["item_id"]
    r = await w.req("proactive.card.act", {"item_id": iid, "action": "undo"}, timeout=10)
    assert r["error"]["code"] == "bad_request"  # 这一条的按钮是 open
    r = await w.req("proactive.card.act", {"item_id": "pci_missing", "action": "open"}, timeout=10)
    assert r["error"]["code"] == "not_found"
    r = await w.req("proactive.card.act", {"item_id": iid, "action": "open"}, timeout=10)
    assert r["ok"] and r["result"]["file"]["artifact_id"] == aid and r["result"]["item"]["status"] == "acted"
    r = await w.req("proactive.discover.list", {"exit": "done"}, timeout=10)
    assert r["ok"] and r["result"]["items"] == []  # 主动发现只列还没处理的卡（CONTRACT proactive.discover.list）
    r = await w.req("proactive.discover.list", {"exit": "notice"}, timeout=10)
    assert r["error"]["code"] == "bad_request"


async def test_discover_list_filters_by_goal_id(client, app, fake_llm):  # noqa: F811
    """目标详情页「Familiar 主动做的」：proactive.discover.list 带 goal_id 只回这个目标的条目，别的目标和没挂目标的都不出现；不带 goal_id 全列。"""
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    a1 = done(app, "西藏路书", work_id="w_g1", goal_id="goal_tibet")
    a2 = done(app, "日本签证", work_id="w_g2", goal_id="goal_japan")
    a3 = done(app, "没挂目标", work_id="w_g3")
    r = await w.req("proactive.discover.list", {"goal_id": "goal_tibet"}, timeout=10)
    assert r["ok"] and [x["artifact_id"] for x in r["result"]["items"]] == [a1]
    r = await w.req("proactive.discover.list", {"goal_id": "goal_none"}, timeout=10)
    assert r["ok"] and r["result"]["items"] == []
    r = await w.req("proactive.discover.list", {}, timeout=10)
    assert {x["artifact_id"] for x in r["result"]["items"]} == {a1, a2, a3}


# ---------- proactive.card.inject：owner 设备直接发一张「做完了」的卡（演示 / 运维，不走判断链路） ----------
async def test_inject_card_is_a_real_card_and_open_finds_it(app):
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    r = Rpc(app, background=lambda c: None)
    a = app.artifacts.create("卡点竖屏版", "# 视频占位", session_id=None)
    q = app.bus.subscribe()
    out = await r.handler("proactive.card.inject")({"seen": "手机相册里多了 3 段视频", "did": "已经剪好一个 24 秒的竖屏版本，打开看一下", "artifact_id": a["artifact_id"],
                                                     "button": "看成片"}, None)
    assert out["delivered"] and out["artifact_id"] == a["artifact_id"]
    evs = events(q)
    bots = [e["payload"] for e in evs if e["event"] == BOT_MESSAGE]
    assert len(bots) == 1 and bots[0]["source"] == "proactive"
    cards = [e["payload"] for e in evs if e["event"] == DELTA_PRESENTATION and e["payload"]["kind"] == "proactive_card"]
    it = cards[0]["data"]["items"][0]
    assert cards[0]["session_id"] == app.session_store.main_session_id() and it["button"] == {"label": "看成片", "action": "open"} and it["file"]["artifact_id"] == a["artifact_id"]
    assert it["seen"].startswith("手机相册里多了") and "24 秒" in it["did"]
    got = await r.handler("proactive.card.act")({"item_id": out["item_id"], "action": "open"}, None)  # 不是 not_found
    assert got["file"]["artifact_id"] == a["artifact_id"] and got["item"]["status"] == "acted"
    assert app.presentations.for_message(out["message_id"])[0]["kind"] == "proactive_card"  # 刷新后还在
    # 同一份产物再发一次是另一张卡（fresh），不改旧的
    again = await r.handler("proactive.card.inject")({"seen": "x", "did": "y", "artifact_id": a["artifact_id"], "topic": "另一张"}, None)
    assert again["item_id"] != out["item_id"]
    with pytest.raises(RpcError) as e:
        await r.handler("proactive.card.inject")({"seen": "x", "did": "y", "artifact_id": "art_nope"}, None)
    assert e.value.code == "not_found"
    with pytest.raises(RpcError) as e:
        await r.handler("proactive.card.inject")({"seen": "x", "did": "y"}, None)
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        await r.handler("proactive.card.inject")({"seen": "x", "did": "y", "artifact_id": a["artifact_id"], "source": "task"}, None)
    assert e.value.code == "bad_request"


async def test_inject_card_registers_workspace_file(app):
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    r = Rpc(app, background=lambda c: None)
    p = app.ws.path("outputs/v3.mp4")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
    out = await r.handler("proactive.card.inject")({"seen": "看到了", "did": "剪好了", "artifact_path": "outputs/v3.mp4", "title": "卡点竖屏版"}, None)
    row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (out["artifact_id"],))
    assert row["path"] == "outputs/v3.mp4" and row["title"] == "卡点竖屏版"
    with pytest.raises(RpcError) as e:
        await r.handler("proactive.card.inject")({"seen": "x", "did": "y", "artifact_path": "outputs/none.mp4"}, None)
    assert e.value.code == "bad_request"
