# 「你说过不要的事」（T-205）：拒绝 / 👎 / 和我无关 / 别再做这类 / 聊天里说的都存在一处、能撤回和撤销、到期自动消失；
# 👎 只冷却那张卡的细类；「从哪些地方主动」六个来源开关挡对应细类；以前分开存的几处第一次读时搬过来。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import json
import time

import pytest

from pam.base import design
from pam.initiative import proactive_dont
from pam.initiative import proactive_settings as ps
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext
from pam.initiative import proactive_ledger as ledger


@pytest.fixture(autouse=True)
def _restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


def ev(cls: str) -> dict:
    return {"kind": "event", "payload": json.dumps({"cls": cls})}


def test_legacy_stores_are_ignored(app):
    t = time.time()
    app.db.kv_set("proactive.work_cooldowns", json.dumps({"material": t + 3 * 86400}))
    app.db.kv_set("proactive.work_off", json.dumps({"calendar": t - 100}))
    app.db.kv_set("proactive.cooldowns", json.dumps({"idea": {"until": t + 5 * 86400, "reason": "r", "strict": True}}))
    assert proactive_dont.view(app.db, False) == []  # 不兼容旧版本：旧的几处不再搬进来（库打开时一次性清掉）
    assert proactive_dont.muted(app.db) == []


def test_thumbs_down_cools_only_the_fine_kind(app):
    from pam.store.events import MESSAGE_REACTION

    tr = app.proactive
    w = app.proactive.enqueue_work({"kind": "event", "key": "ev:1", "origin": "wechat", "title": "快递到了", "cls": "order"}, [], {"topic": "快递催单"})
    mid = app.session_store.add_message(app.session_store.main_session_id(), "assistant", "快递在驿站放了两天了")
    app.proactive.delivered(w["work_id"], mid)
    app.bus.emit(MESSAGE_REACTION, {"session_id": app.session_store.main_session_id(), "message_id": mid, "by": "user", "emoji": "👎"})
    assert "订单和快递" in (tr._pre_quiet(ev("order")) or "") and "冷却到" in tr._pre_quiet(ev("order"))
    assert tr._pre_quiet(ev("message")) is None  # 别人发来的消息不受影响
    row = proactive_dont.view(app.db, False)[0]
    assert row["what"] == "订单和快递" and row["scope"] == "kind" and row["until"] > (time.time() + 13 * 86400) * 1000


def test_thumbs_down_on_mixed_proactive_card_does_not_cool(app):
    tr = app.proactive
    with app.db.write() as c:
        for i, k in enumerate(("media", "media")):
            c.execute("INSERT INTO proactive_exits(item_id, exit, kind, message_id, created_at) VALUES(?,?,?,?,?)", (f"pex_{i}", "done", k, "m1", time.time()))
        for i, k in enumerate(("media", "calendar")):
            c.execute("INSERT INTO proactive_exits(item_id, exit, kind, message_id, created_at) VALUES(?,?,?,?,?)", (f"pey_{i}", "done", k, "m2", time.time()))
    assert tr._card_kind("m1") == "media" and tr._card_kind("m2") == "" and tr._card_kind("none") == ""


async def test_sources_switch_blocks_its_fine_kind(app):
    rpc = Rpc(app, background=lambda c: None)
    s = await rpc.call("proactive.settings", {})
    assert [x["key"] for x in s["sources"]] == ["message", "order", "file", "photo", "calendar", "outside"] and all(x["enabled"] for x in s["sources"])
    s = await rpc.call("proactive.settings.update", {"sources": [{"key": "order", "enabled": False}, {"key": "photo", "enabled": False}]})
    assert {x["key"]: x["enabled"] for x in s["sources"]} == {"message": True, "order": False, "file": True, "photo": False, "calendar": True, "outside": True}
    tr = app.proactive
    assert "「订单」这个来源在设置里关着" in tr._pre_quiet(ev("order")) and tr._pre_quiet(ev("message")) is None
    assert tr._pre_quiet({"kind": "material", "origin": "ingest:android.photos"}) and tr._pre_quiet({"kind": "material", "origin": "artifact"}) is None
    with pytest.raises(RpcError):
        await rpc.call("proactive.settings.update", {"sources": [{"key": "weather", "enabled": False}]})


async def test_withdraw_undo_and_expiry(app):
    rpc = Rpc(app, background=lambda c: None)
    tr = app.proactive
    proactive_dont.add(app.db, "muted", "pci_menu", label="周末菜单", scope="kind")
    proactive_dont.add(app.db, "never", "event:order", label="event:order", scope="kind")
    old = proactive_dont.add(app.db, "said", "旧事", label="旧事", scope="one", days=1)
    rows = (await rpc.call("proactive.settings", {}))["dont"]
    assert [r["what"] for r in rows] == ["旧事", "订单和快递", "周末菜单"]  # 新的在前
    # 到期自动消失
    all_rows = json.loads(app.db.kv_get(proactive_dont.KV))
    app.db.kv_set(proactive_dont.KV, json.dumps([{**r, "until": time.time() - 1} if r["id"] == old["id"] else r for r in all_rows]))
    rows = (await rpc.call("proactive.settings", {}))["dont"]
    assert [r["what"] for r in rows] == ["订单和快递", "周末菜单"]
    # 撤回 → 以后可以再提；撤销 → 原样放回（原日期）
    order = rows[0]
    s = await rpc.call("proactive.settings.update", {"dont_withdraw": [order["id"], "dnt_gone"]})
    assert [r["what"] for r in s["dont"]] == ["周末菜单"] and tr._pre_quiet(ev("order")) is None
    s = await rpc.call("proactive.settings.update", {"dont_undo": [order["id"]]})
    assert [r["what"] for r in s["dont"]] == ["订单和快递", "周末菜单"] and s["dont"][0]["at"] == order["at"] and tr._pre_quiet(ev("order"))
    with pytest.raises(RpcError):  # 已经撤销过了
        await rpc.call("proactive.settings.update", {"dont_undo": [order["id"]]})
    menu = s["dont"][1]
    await rpc.call("proactive.settings.update", {"dont_withdraw": [menu["id"]]})
    assert proactive_dont.muted(app.db) == []


async def test_chat_said_goes_into_the_list(app):
    tool = app.tools.get("proactivity.settings")
    visible = ToolContext(session_id="main", origin="chat", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    visible.turn["input_id"] = app.session_store.add_message("main", "user", "改一下主动消息")
    assert "dont" in ps.tool_params()
    r = await tool.handler(app, visible, {"dont": {"what": "快递催单", "said": "快递的事别管了", "source": "order"}})
    assert r["dont"][0] == {**r["dont"][0], "what": "快递催单", "scope": "kind", "said": "快递的事别管了", "until": None}
    assert "聊天里说过不要" in app.proactive._pre_quiet(ev("order"))
    r = await tool.handler(app, visible, {"dont": {"what": "周末菜单", "said": "这个不用"}})
    assert r["dont"][0]["scope"] == "one" and r["dont"][0]["until"] is None  # 只这一件：不到期，和点过的「这类事以后不用管」在同一份清单里交给模型
    assert [m["label"] for m in proactive_dont.muted(app.db)] == ["周末菜单"]
    hidden = ToolContext(session_id="main", origin="proactive", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "只能在用户的对话里做" in (await tool.handler(app, hidden, {"dont": {"what": "x"}}))["error"]
    assert "error" in await tool.handler(app, visible, {"dont": {"what": "x", "source": "weather"}})


async def test_user_turned_off_old_category_shows_and_restores(app):
    """设置页不再列旧的十一个类别：他亲手关掉的列进「暂时静音的类」（off_categories），能恢复；默认就关的不列"""
    rpc = Rpc(app, background=lambda c: None)
    assert (await rpc.call("proactive.settings", {}))["off_categories"] == []  # feed / idea / approval 默认关，没人动过
    s = await rpc.call("proactive.settings.update", {"categories": [{"key": "goal", "enabled": False}]})
    assert s["off_categories"] == [{"key": "goal", "label": "目标进展"}] and not ps.category_on("goal")
    s = await rpc.call("proactive.settings.update", {"categories": [{"key": "goal", "enabled": True}]})
    assert s["off_categories"] == [] and ps.category_on("goal")
