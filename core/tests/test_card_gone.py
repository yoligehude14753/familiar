# 主动卡已经不在他的对话里（他把卡 / 那条消息删了，或留在清空掉的那段对话里）：不算「还开着」。
# 线上 0.3.9.59：他删了一张还没点的差一步卡，库里那张卡仍是「没处理」，之后同一件事的消息全被并进这张看不见的卡（日志写「改了卡」），他什么都收不到。
# 事实给判断那一步（那张卡后来怎样），出不出声仍由它定；程序只保证不往看不见的卡上悄悄并、不报「改了卡」：有新的就把那张卡改好重新发到最新。
# 卡有更新就挪到对话最新的位置（还是同一张：原来那条撤掉，库里还是这一条），通知照这张卡的级别。
# 不变量：要告诉他的每一件事，都在他当前对话最新的位置有一条看得见的消息——用例断言到 chat.history 返回的最新几条里有这张卡，不只看表里的状态。
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import timedelta

from test_proactive_dedup import ASK, BASE, WHO, cards, first_card, main_count, model, run, say, set_policy, water, works
from test_proactive_dedup import phone  # noqa: F401
from test_proactive_event_chain import at, publish
from test_proactive_event_chain import phone as _phone  # noqa: F401

from card_click import click
from pam.chat import chat_clear
from pam.initiative import proactive_settings as ps
from pam.store.db import dumps
from pam.store.events import MESSAGE_DELETED
from pam.entry.rpc import Rpc
from pam.chat.sessions import delete_card, delete_message


def open_part(prompt: str) -> str:
    return prompt.split("已经发给他、还开着的卡和正在办的事（", 1)[1].split("最近办过 / 提过的和判过没出声的（", 1)[0]


def recent_part(prompt: str) -> str:
    return prompt.split("最近办过 / 提过的和判过没出声的（", 1)[1]


def row(app, iid: str) -> dict:
    return app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))


def remove(app, c: dict) -> None:
    """照他在聊天里的做法删：点一次删卡，为这张卡发的那条消息（正文只是卡的文字版）一起删掉（用户 11-13）。"""
    assert delete_card(app, c["message_id"], c["presentation_id"]) == {"ok": True, "message_deleted": True}
    assert not has_msg(app, c["message_id"]) and app.proactive_exits.gone(row(app, c["item_id"])) == "deleted"


def has_msg(app, mid: str) -> bool:
    return bool(app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (mid,)))


def card_msgs(app, iid: str) -> list[dict]:
    """主聊天里带着这张卡的消息（meta.item_ids）。"""
    rows = app.db.all("SELECT message_id, content, meta FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at, rowid", (app.session_store.main_session_id(),))
    return [r for r in rows if iid in (json.loads(r["meta"] or "{}").get("item_ids") or [])]


async def latest(app, n: int = 3) -> list[dict]:
    """他现在打开主聊天看到的最新 n 条（chat.history 默认返回的范围：清空之前的、删掉的都不在里面）。"""
    return (await Rpc(app, background=lambda c: None).call("chat.history", {"limit": 50}, None))["messages"][-n:]


def on_card(m: dict) -> list[str]:
    """这条消息上的主动卡里有哪些条目。"""
    return [i["item_id"] for x in m.get("presentations") or [] if x["kind"] == "proactive_card" for i in x["data"].get("items") or []]


async def in_latest(app, iid: str, n: int = 3) -> bool:
    return any(iid in on_card(m) for m in await latest(app, n))


def last_trigger(app) -> dict:
    return app.db.one("SELECT * FROM proactive_triggers WHERE kind='event' ORDER BY created_at DESC, rowid DESC LIMIT 1")


# ---------- 卡已经不在他的对话里 ----------
def forget_deleted_at(app, iid: str) -> None:
    """模拟升级前删的老数据：库里没有删除时间（deleted_at 缺值 = 视为未删，照旧「改好重新发」）。"""
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET deleted_at=NULL WHERE item_id=?", (iid,))


def age_deleted_at(app, iid: str, days: float) -> None:
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET deleted_at=deleted_at-? WHERE item_id=?", (days * 86400, iid))


async def test_deleted_card_is_not_open_and_cools_down_instead_of_resending(phone, fake_llm, caplog):
    """S-22 / D-PRO-16：他亲手删掉没点的卡，库里记删除时间；冷却内同一件事来了新消息不改好重发、不另出一张、也不算「还开着」。"""
    old = await first_card(phone, fake_llm)
    assert phone.proactive_exits.gone(old) == "" and row(phone, old["item_id"])["deleted_at"] is None
    n = main_count(phone)
    remove(phone, old)
    assert not has_msg(phone, old["message_id"]) and main_count(phone) == n - 1
    assert row(phone, old["item_id"])["deleted_at"] and row(phone, old["item_id"])["status"] == "new"  # 记了删除时间；状态还是「没处理」
    assert phone.proactive_exits.open_cards() == []  # 不算开着
    assert phone.proactive_exits.list() == []  # 目标页「主动发现」里也不再列成没处理
    seen = model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水没了，今天订两桶吧",
                                              button=old["button_label"], plan=old["did"], do=old["do"]))
    with caplog.at_level(logging.INFO, logger="pam.proactive_exits"):
        [r] = await run(phone, say("水没了，今天订两桶吧"))
    p = seen["judge"][-1]
    assert f"[{old['item_id']}]" not in open_part(p)  # 不再列在「还开着的卡」里
    assert f"[{old['item_id']}]" in recent_part(p) and "「订桶装水」：问过他，他没点，把那张卡从对话里删了" in recent_part(p)  # 事实给判断看
    assert r["outcome"] == "quiet" and "冷却" in r["reason"] and "删过那张卡" in r["reason"]
    assert last_trigger(phone)["reason_code"] == "deleted_cooldown"
    assert main_count(phone) == n - 1 and len(works(phone)) == 1  # 没重发、没另起一单
    c = row(phone, old["item_id"])
    assert c["message_id"] == old["message_id"] and not has_msg(phone, c["message_id"]) and c["seen"] == old["seen"]
    assert not await in_latest(phone, old["item_id"], 3)


async def test_deleted_card_resends_after_cooldown(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    remove(phone, old)
    n = main_count(phone)
    age_deleted_at(phone, old["item_id"], 8)  # 冷却 7 天已过
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水没了，今天订两桶吧", button="好，订两桶"))
    [r] = await run(phone, say("水没了，今天订两桶吧"))
    assert r["outcome"] == "updated" and r["card_id"] == old["item_id"] and r["moved"]
    assert len(cards(phone)) == 1 and main_count(phone) == n + 1 and await in_latest(phone, old["item_id"], 1)


async def test_cooldown_zero_days_keeps_old_behaviour(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    remove(phone, old)
    set_policy(phone, "[backoff]\ndeleted_card_cooldown_days = 0\n")  # 0 = 不冷却
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"]))
    [r] = await run(phone, say(f"刚才说了，{ASK}"))
    assert r["outcome"] == "updated" and r["moved"]


async def test_deleted_card_resent_with_new_button_rewrites_original_card(phone, fake_llm):
    """他亲手删掉的卡重发给了新的做法 / 按钮：写进原卡、走 updated、升 card_revision；持有旧版本的端点击被 stale_card 拒绝。"""
    old = await first_card(phone, fake_llm)
    remove(phone, old)
    age_deleted_at(phone, old["item_id"], 8)  # 冷却 7 天已过
    old_revision = row(phone, old["item_id"])["card_revision"]
    new_do = "在外卖 App 订两桶桶装水，付款那一下出卡给他确认"
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水没了，今天订两桶吧", button="好，订两桶",
                                         plan="订两桶水，付款那一下出卡给你确认", do=new_do))
    [r] = await run(phone, say("水没了，今天订两桶吧"))
    assert r["outcome"] == "updated" and r["card_id"] == old["item_id"] and r["moved"]
    [c] = cards(phone)
    assert c["item_id"] == old["item_id"] and c["button_label"] == "好，订两桶" and c["do"] == new_do and c["did"] == "订两桶水，付款那一下出卡给你确认"
    assert c["card_revision"] > old_revision
    snapshot = json.loads(c["action_snapshot"])
    assert snapshot["button_label"] == "好，订两桶" and snapshot["instruction"] == new_do
    ack = await click(phone.proactive_exits, old["item_id"], c["button_action"], card_revision=old_revision)
    assert ack["accepted"] is False and ack["reason"] == "stale_card"


async def test_update_card_still_refuses_to_change_action_of_cleared_delivered_card(phone, fake_llm):
    """清空聊天后卡还在「主动发现」里、别的端可能持有它的快照：改做法返回 None（调用方另起一单），原卡一个字不动。"""
    old = await first_card(phone, fake_llm)
    exits = phone.proactive_exits
    await chat_clear.clear(phone, phone.session_store.main_session_id())
    assert exits.gone(row(phone, old["item_id"])) == "cleared"
    before = row(phone, old["item_id"])
    assert exits.update_card(old["item_id"], seen=old["seen"], did="改订另一家的水", do="改订另一家的水", button="改订") is None
    after = row(phone, old["item_id"])
    assert (after["do"], after["did"], after["button_label"], after["card_revision"]) == (before["do"], before["did"], before["button_label"], before["card_revision"])


async def test_delete_message_path_also_marks_deleted_at(phone, fake_llm):
    """两条删除路径都记：删整条消息（delete_message）和只删卡（delete_card，卡在带正文的消息上、消息留着）。"""
    old = await first_card(phone, fake_llm)
    delete_message(phone, old["message_id"])
    assert row(phone, old["item_id"])["deleted_at"]
    # 已经记过的不被后一次覆盖
    first = row(phone, old["item_id"])["deleted_at"]
    assert phone.proactive_exits.mark_deleted(message_ids=[old["message_id"]]) == 0 and row(phone, old["item_id"])["deleted_at"] == first


def test_delete_card_alone_marks_deleted_at(app, monkeypatch):
    at(app, monkeypatch, 15)
    ex = app.proactive_exits
    a = ex.post(exit="one_step", seen="甲：要不要订", did="要我下单吗？", button=("好，下单", "confirm"), topic="甲的事", kind="event:message")
    ra = row(app, a["item_id"])
    sid = app.session_store.main_session_id()
    other = app.session_store.add_message(sid, "assistant", "这是一段别的话")  # 另一条消息，不是这张卡的
    del other
    delete_card(app, ra["message_id"], ra["presentation_id"])
    assert row(app, a["item_id"])["deleted_at"]
    assert ex.cooling(row(app, a["item_id"])) > time.time() and ex.update_card(a["item_id"], seen="甲：订两份吧") is None  # 冷却内不改不发
    age_deleted_at(app, a["item_id"], 8)
    assert ex.cooling(row(app, a["item_id"])) == 0 and ex.update_card(a["item_id"], seen="甲：订两份吧")["moved"]


def test_cooling_ignores_missing_or_handled(app, monkeypatch):
    at(app, monkeypatch, 15)
    ex = app.proactive_exits
    a = ex.post(exit="one_step", seen="甲：要不要订", did="要我下单吗？", button=("好，下单", "confirm"), topic="甲的事", kind="event:message")
    r = row(app, a["item_id"])
    assert ex.cooling(r) == 0  # 缺值视为未删
    assert ex.cooling({**r, "deleted_at": time.time(), "status": "declined"}) == 0  # 他处理过的不冷却


async def test_deleted_card_mentioned_again_is_not_sent_again_in_cooldown(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    remove(phone, old)
    n = main_count(phone)
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"]))
    [r] = await run(phone, say(f"刚才说了，{ASK}"))
    assert r["outcome"] == "quiet" and main_count(phone) == n and len(cards(phone)) == 1  # 原话又来一遍：冷却内也不发


async def test_deleted_card_mentioned_again_without_deleted_at_is_sent_again(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    remove(phone, old)
    forget_deleted_at(phone, old["item_id"])
    n = main_count(phone)
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"]))
    [r] = await run(phone, say(f"刚才说了，{ASK}"))
    assert r["outcome"] == "updated" and r["moved"]
    assert len(cards(phone)) == 1 and main_count(phone) == n + 1 and len(card_msgs(phone, old["item_id"])) == 1
    assert await in_latest(phone, old["item_id"], 1)


async def test_changed_action_after_clear_keeps_old_discovery_card_intact(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    ex = phone.proactive_exits
    await chat_clear.clear(phone, phone.session_store.main_session_id())
    assert old["item_id"] in {c["item_id"] for c in ex.list(discovery=True)}
    fresh = ex.post(exit=old["exit"], topic=old["topic"], kind=old["kind"], seen=old["seen"],
                    did="改订另一家的水", do="改订另一家的水", button=("改订", "confirm"))
    assert fresh["item_id"] != old["item_id"]
    assert row(phone, old["item_id"])["do"] == old["do"]


async def test_deleted_card_he_said_no_to_is_never_resent(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    await phone.proactive_exits.act(old["item_id"], "mute")  # 他点了「这类事以后不用管」
    delete_message(phone, old["message_id"])
    n = main_count(phone)
    for i in (1, 2, 3):  # 判断说值得办、认出是他说过不用管的那一类：来几次都不出声
        model(fake_llm, lambda sig, p, i=i: water(same_as=old["item_id"], seen=f"{WHO}：水没了，订一桶吧（{i}）"))
        [r] = await run(phone, say(f"水没了，订一桶吧（{i}）"))
        assert r["outcome"] == "quiet" and "以后不用管" in r["reason"], i
    assert main_count(phone) == n and len(cards(phone)) == 1 and row(phone, old["item_id"])["status"] == "declined"


async def test_rows_already_gone_before_upgrade_need_no_migration(phone, fake_llm):
    """老数据：卡是「没处理」、消息行和小组件行早就不在了（没有任何标记）。读的时候现算，不改库、跑几遍都一样。"""
    old = await first_card(phone, fake_llm)
    with phone.db.write() as c:
        c.execute("DELETE FROM presentations WHERE presentation_id=?", (old["presentation_id"],))
        c.execute("DELETE FROM messages WHERE message_id=?", (old["message_id"],))
    ex, tr = phone.proactive_exits, phone.proactive
    for _ in range(2):
        assert ex.gone(row(phone, old["item_id"])) == "deleted" and ex.open_cards() == []
        [p] = [x for x in tr.priors("event") if x["card"] == old["item_id"]]
        assert p["code"] == "removed" and p["state"] == "gone"
    assert row(phone, old["item_id"]) == old  # 只读：这一行原样
    # 模型没点名（当成新的一件事、主题名相同）：照常去核实、写提议，出口认出是那张不在了的卡，改好重新发，不另出一张
    model(fake_llm, lambda sig, p: water(seen=f"{WHO}：水没了，今天订一桶吧"))
    [r] = await run(phone, say("水没了，今天订一桶吧"))
    assert r["outcome"] == "enqueued" and len(works(phone)) == 2
    [c] = cards(phone)
    assert c["item_id"] == old["item_id"] and c["message_id"] != old["message_id"] and has_msg(phone, c["message_id"]) and c["seen"] == f"{WHO}：水没了，今天订一桶吧"


async def test_judged_not_worth_saying_never_touches_a_card(phone, fake_llm, caplog):
    """判断说这次不值得说：不出声，也不去动那张卡——卡还在不在都一样。没有「悄悄改卡」这条路（改了就得在最新的位置让他看到）。"""
    old = await first_card(phone, fake_llm)
    n = main_count(phone)
    quiet = lambda seen: water(exit="quiet", weight="none", reason="只是又说了一句", same_as=old["item_id"], seen=seen)  # noqa: E731
    with caplog.at_level(logging.INFO, logger="pam.proactive_exits"):
        model(fake_llm, lambda sig, p: quiet(f"{WHO}：水站今天休息"))
        [r] = await run(phone, say("水站今天休息"))
        assert r["outcome"] == "quiet" and main_count(phone) == n
        assert row(phone, old["item_id"])["seen"] == old["seen"] and row(phone, old["item_id"])["message_id"] == old["message_id"]
        remove(phone, old)  # 卡被他删了之后也一样
        model(fake_llm, lambda sig, p: quiet(f"{WHO}：水站明天也休息"))
        [r] = await run(phone, say("水站明天也休息"))
    assert r["outcome"] == "quiet" and "改了卡" not in caplog.text and main_count(phone) == n - 1
    assert row(phone, old["item_id"])["seen"] == old["seen"] and row(phone, old["item_id"])["updated_at"] is None


async def test_running_card_deleted_keeps_going_without_claiming_a_card_update(phone, fake_llm, caplog):
    old = await first_card(phone, fake_llm)
    with phone.db.write() as c:  # 他点了、正在办
        c.execute("UPDATE proactive_exits SET status='acted', run_state='running', acted_at=? WHERE item_id=?", (time.time(), old["item_id"]))
    delete_card(phone, old["message_id"], old["presentation_id"])
    n = main_count(phone)
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水站说下午送"))
    with caplog.at_level(logging.INFO, logger="pam.proactive_exits"):
        [r] = await run(phone, say("水站说下午送"))
    assert r["outcome"] == "updated" and r["card_id"] == old["item_id"] and not r["moved"] and "改了卡" not in caplog.text  # 事情照常在办：只记一笔
    assert last_trigger(phone)["reason"].startswith("update：已经在办") and len(cards(phone)) == 1 and row(phone, old["item_id"])["seen"] == old["seen"]
    assert main_count(phone) == n


async def test_cleared_chat_puts_away_one_step_and_suggestion(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    ex = phone.proactive_exits
    tip = ex.post(exit="suggest", seen=f"{WHO}：周末要不要一起去看展", did="我可以先查一下这周末的场次", button=("好，查一下", "go"), topic="周末看展",
                  kind="event:message", timely=True)  # 要紧的建议也进主聊天
    tip_mid = row(phone, tip["item_id"])["message_id"]
    assert tip_mid and ex.gone(row(phone, tip["item_id"])) == ""
    res = await chat_clear.clear(phone, phone.session_store.main_session_id())
    assert res["kept"] == []  # 清空 = 收起并重新开始：没点的差一步卡也一起收起（用户 11-13），主动发现页里照常在
    assert ex.gone(row(phone, old["item_id"])) == "cleared" and ex.gone(row(phone, tip["item_id"])) == "cleared"
    assert ex.open_cards() == [] and not await in_latest(phone, old["item_id"], 50)
    # 主动发现只看卡本身的状态：清空主聊天不影响它，两张没处理的照列（用户 11-13）
    assert {x["item_id"] for x in ex.list(discovery=True)} == {old["item_id"], tip["item_id"]}
    [p] = [x for x in phone.proactive.priors("event") if x["card"] == tip["item_id"]]
    assert p["code"] == "cleared" and p["state"] == "gone"
    chat_clear.undo(phone, phone.session_store.main_session_id(), res["clear_id"])  # 撤销清空：又看得到了
    assert ex.gone(row(phone, tip["item_id"])) == "" and len(ex.open_cards()) == 2 and len(ex.list()) == 2 and len(works(phone)) == 1
    # 再清空一次，这回那条建议有了新情况：改好重新发到清空后的对话里，清空前那一条撤掉（全部历史里也只有一条）
    await chat_clear.clear(phone, phone.session_store.main_session_id())
    assert not await in_latest(phone, tip["item_id"], 50)  # 清空后的对话里没有它
    got = ex.update_card(tip["item_id"], seen=f"{WHO}：看展改到周日了")
    assert got["moved"] and not has_msg(phone, tip_mid) and ex.gone(row(phone, tip["item_id"])) == "" and len(card_msgs(phone, tip["item_id"])) == 1
    assert on_card((await latest(phone, 1))[0]) == [tip["item_id"]]


# ---------- 他点了办、办到一半自己停下了，同一件事又来明确要求（线上 11-13：被判成「问过他、他没点、把卡删了」，没出声） ----------
def clicked(app, iid: str) -> None:
    """他点了卡上的按钮、那一轮开工了。"""
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET status='acted', acted_at=?, run_state='queued', run_refs='{}' WHERE item_id=?", (time.time(), iid))
    app.proactive_exits.turn_started(iid, app.proactive_exits.get(iid)["active_attempt_id"])


def fate(app, iid: str) -> tuple[str, str]:
    tr = app.proactive
    [p] = [x for x in tr.priors("event") if x["card"] == iid]
    return p["code"], tr._fate(p)


async def test_stopped_by_him_is_told_as_stopped_and_a_new_request_reaches_him(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    ex = phone.proactive_exits
    clicked(phone, old["item_id"])
    ex.turn_ended(old["item_id"], "cancelled", None)  # 他按了停
    r0 = row(phone, old["item_id"])
    assert (r0["status"], r0["run_state"]) == ("acted", "failed") and ex.gone(r0) == ""  # 卡还在他的对话里，他点过
    stop = json.loads(r0["run_refs"])["_turn"]
    assert stop["why"] == "stopped" and abs(stop["at"] - time.time()) < 60
    code, text = fate(phone, old["item_id"])
    assert code == "stopped" and text.startswith("他点了办，") and text.endswith(" 他自己中途停下了")
    seen = model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水没了，今天再订一桶吧"))
    [r] = await run(phone, say("水没了，今天再订一桶吧"))
    line = next(x for x in recent_part(seen["judge"][-1]).splitlines() if f"[{old['item_id']}]" in x)
    assert "「订桶装水」：他点了办，" in line and "他自己中途停下了" in line and "没点" not in line and "删了" not in line  # 给判断的事实：点了、停了；不是没点、不是删了
    assert "他中途停下了，都不是 quiet 的理由" in seen["judge"][-1].split("信号（")[0]  # 提示词里那一句（集成分支已把 news 四分类改成「都不是 quiet 的理由」）
    assert r["outcome"] == "enqueued"  # 明确要求：照常办
    new = cards(phone)[-1]
    assert new["item_id"] != old["item_id"] and new["status"] == "new" and "办到一半你停下了" in new["why"]
    assert on_card((await latest(phone, 1))[0]) == [new["item_id"]]  # 他打开聊天，最新一条就是这张卡


async def test_stopped_rows_from_before_and_other_failures_say_what_happened(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    ex = phone.proactive_exits
    clicked(phone, old["item_id"])
    with phone.db.write() as c:  # 升级前停下的：没记是停下、几点停的，只有卡上那一行
        c.execute("UPDATE proactive_exits SET run_state='failed', run_note='被停下了', run_refs=? WHERE item_id=?",
                  (json.dumps({"_turn": {"state": "failed", "note": "被停下了"}}, ensure_ascii=False), old["item_id"]))
    assert fate(phone, old["item_id"]) == ("stopped", "他点了办，办到一半他自己停下了")  # 不知道几点，那半句不写
    clicked(phone, old["item_id"])
    ex.turn_ended(old["item_id"], "error", None)  # 不是他停的：照旧算没办成，写上怎么没办成
    assert fate(phone, old["item_id"]) == ("not_done", "他点了，没办成（中途出错了）")


# ---------- 卡有更新：挪到最新，还是同一张 ----------
async def test_updated_card_moves_to_latest_as_the_same_card(phone, fake_llm, caplog):
    old = await first_card(phone, fake_llm)
    ex = phone.proactive_exits
    ex.post(exit="notice", seen="后来的一条", did="之后又发过别的消息", button=("撤销", "undo"), topic="别的事", kind="tracking")  # 卡被后面的消息顶上去了
    n, s0 = main_count(phone), phone.bus.last_seq()
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：订两桶吧",
                                         button=old["button_label"], plan=old["did"], do=old["do"]))
    with caplog.at_level(logging.INFO, logger="pam.proactive_exits"):
        [r] = await run(phone, say("订两桶吧"))
    assert r["outcome"] == "updated" and r["card_id"] == old["item_id"] and r["moved"] and "改了卡，挪到最新" in caplog.text
    assert last_trigger(phone)["reason"].startswith(f"update：改了卡 {old['item_id']}，挪到最新")
    c = row(phone, old["item_id"])  # 库里还是这一条（另一条是上面那张通知）
    assert len(cards(phone)) == 2 and c["seen"] == f"{WHO}：订两桶吧" and c["button_label"] == old["button_label"] and c["status"] == "new"
    # 原来那条撤掉（各端收到 message.deleted），新的一条在对话最后：聊天里只有一张
    assert not has_msg(phone, old["message_id"]) and not phone.db.one("SELECT 1 AS x FROM presentations WHERE presentation_id=?", (old["presentation_id"],))
    assert [e["payload"]["message_id"] for e in phone.bus.since(s0) if e["event"] == MESSAGE_DELETED] == [old["message_id"]]
    assert main_count(phone) == n and [m["message_id"] for m in card_msgs(phone, old["item_id"])] == [c["message_id"]]
    last = phone.db.one("SELECT message_id, meta FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at DESC, rowid DESC LIMIT 1",
                        (phone.session_store.main_session_id(),))
    assert last["message_id"] == c["message_id"]
    [top] = await latest(phone, 1)  # chat.history 的最新一条就是这张卡，前面那张通知还在它上面
    assert top["message_id"] == c["message_id"] and on_card(top) == [old["item_id"]] and sum(old["item_id"] in on_card(m) for m in await latest(phone, 50)) == 1
    meta = json.loads(last["meta"])  # 通知照这张卡的级别：对方在等回的差一步卡是要紧的
    assert meta["priority"] == ("high" if c["timely"] else "regular") and meta["source"] == "proactive"
    [item] = phone.presentations.get(c["presentation_id"])["data"]["items"]
    assert item["item_id"] == old["item_id"] and item["status"] == "new" and item["seen"] == f"{WHO}：订两桶吧"
    # 补推表里不留旧那条的正文和卡：离线的端回来不会先看到旧卡再看到新卡
    assert phone.db.one("SELECT COUNT(*) AS n FROM events WHERE type IN ('bot_message','delta.presentation','delta.message_done')"
                        " AND (json_extract(payload,'$.message_id')=? OR json_extract(payload,'$.host_message_id')=?)", (old["message_id"],) * 2)["n"] == 0
    # 只是又提起、判断交的和卡上一样：还是这一张，再挪到最新（识别到就让他在最新位置看到，不另出一张）
    [again] = await run(phone, say("水的事记得啊"))
    assert again["outcome"] == "updated" and again["moved"] and main_count(phone) == n and len(cards(phone)) == 2
    assert (await latest(phone, 1))[0]["message_id"] == row(phone, old["item_id"])["message_id"] != c["message_id"]


def merge_like_old_version(app, into: dict, it: dict) -> None:
    """旧版 _surface 的做法：把新条目并进当天那张卡（改那条旧消息上的卡），不发新消息。用来造升级前留下的数据。"""
    ex = app.proactive_exits
    r = row(app, it["item_id"])
    old_pid, old_mid = r["presentation_id"], r["message_id"]
    pres = app.presentations.get(into["presentation_id"])
    with app.db.write() as c:
        c.execute("UPDATE presentations SET data=? WHERE presentation_id=?", (dumps({**pres["data"], "items": [*pres["data"]["items"], ex.get(it["item_id"])]}), into["presentation_id"]))
        c.execute("UPDATE proactive_exits SET presentation_id=?, message_id=?, delivered_at=? WHERE item_id=?", (into["presentation_id"], into["message_id"], time.time(), it["item_id"]))
        c.execute("DELETE FROM presentations WHERE presentation_id=?", (old_pid,))
        c.execute("DELETE FROM messages WHERE message_id=?", (old_mid,))


def test_moving_one_item_out_of_an_old_merged_card_keeps_the_rest(app, monkeypatch):
    """旧版留下的多项卡：其中一项有更新，只把这一项拿出来发到最新，其余留在原处。"""
    at(app, monkeypatch, 15)
    ex = app.proactive_exits
    a = ex.post(exit="done", seen="看到甲", did="整理了甲", button=("打开", "open"), topic="甲", kind="material")
    b = ex.post(exit="done", seen="看到乙", did="整理了乙", button=("打开", "open"), topic="乙", kind="material")
    merge_like_old_version(app, row(app, a["item_id"]), b)
    ra, rb = row(app, a["item_id"]), row(app, b["item_id"])
    assert ra["presentation_id"] == rb["presentation_id"]
    assert ex.update_card(a["item_id"], seen="甲有了新情况")["moved"]
    na = row(app, a["item_id"])
    assert na["message_id"] != ra["message_id"] and has_msg(app, ra["message_id"])  # 原来那条还在：里面还有乙
    assert [i["item_id"] for i in app.presentations.get(rb["presentation_id"])["data"]["items"]] == [b["item_id"]]
    assert [i["item_id"] for i in app.presentations.get(na["presentation_id"])["data"]["items"]] == [a["item_id"]]
    assert "整理了甲" not in app.db.one("SELECT content FROM messages WHERE message_id=?", (ra["message_id"],))["content"]


def test_paused_visible_card_stays_and_gone_card_waits_for_flush(app, monkeypatch):
    at(app, monkeypatch, 15)
    ex = app.proactive_exits
    a = ex.post(exit="one_step", seen="甲：要不要订", did="要我下单吗？", button=("好，下单", "confirm"), topic="甲的事", kind="event:message")
    b = ex.post(exit="one_step", seen="乙：要不要约", did="要我约吗？", button=("好，约", "confirm"), topic="乙的事", kind="event:message")
    ra, rb = row(app, a["item_id"]), row(app, b["item_id"])
    delete_message(app, rb["message_id"])
    forget_deleted_at(app, b["item_id"])  # 升级前删的老数据（没有删除时间）才会改好先存着；冷却内的见 test_delete_card_alone_marks_deleted_at
    until = ps.now_local(app) + timedelta(hours=3)
    monkeypatch.setattr(ps, "snoozed_until", lambda app: until)  # 他把主动消息暂停了
    got = ex.update_card(a["item_id"], seen="甲：订两份吧")
    assert not got["moved"] and row(app, a["item_id"])["message_id"] == ra["message_id"]  # 还看得见的：就地改，不挪
    assert app.presentations.get(ra["presentation_id"])["data"]["items"][0]["seen"] == "甲：订两份吧"
    got = ex.update_card(b["item_id"], seen="乙：改到周六吧")
    nb = row(app, b["item_id"])
    assert not got["moved"] and nb["seen"] == "乙：改到周六吧" and nb["presentation_id"] is None and nb["held_reason"] == "暂停中"  # 看不见的：改好先存着
    monkeypatch.setattr(ps, "snoozed_until", lambda app: None)
    assert ex.flush() == 1  # 放开了：重新发出来
    nb = row(app, b["item_id"])
    assert nb["message_id"] and has_msg(app, nb["message_id"]) and ex.gone(nb) == "" and nb["held_reason"] is None


def test_quiet_hours_hold_normal_card_but_urgent_still_moves(app, monkeypatch):
    """软预算（fe1fe47）之后：安静时段站内也先存着，不再「照常挪、只是不响」；紧急的放行（原用例按旧口径写，这里改成新口径）。"""
    at(app, monkeypatch, 15)
    ex = app.proactive_exits
    a = ex.post(exit="one_step", seen="甲：要不要订", did="要我下单吗？", button=("好，下单", "confirm"), topic="甲的事", kind="event:message")
    ra = row(app, a["item_id"])
    at(app, monkeypatch, 23, 30)
    got = ex.update_card(a["item_id"], seen="甲：订两份吧")
    assert not got["moved"] and row(app, a["item_id"])["message_id"] == ra["message_id"]  # 普通的：就地改，不挪
    got = ex.update_card(a["item_id"], seen="甲：订两份吧，要紧", urgent=True)
    na = row(app, a["item_id"])
    assert got["moved"] and na["message_id"] != ra["message_id"] and has_msg(app, na["message_id"]) and not has_msg(app, ra["message_id"])


# ---------- 每一件事都在他当前对话最新的位置有一条看得见的消息 ----------
def talk(app, text: str) -> None:
    """他在主聊天里说了一句、Familiar 回了一句（把之前的卡顶上去）。"""
    sid = app.session_store.main_session_id()
    app.session_store.add_message(sid, "user", text)
    app.session_store.add_message(sid, "assistant", f"好的：{text}")


def result(app, name: str, exit: str = "done", **kw) -> dict:
    return app.proactive_exits.post(exit=exit, seen=f"看到{name}", did=f"处理了{name}", button=("打开", "open") if exit == "done" else ("撤销", "undo"), topic=name,
                                    kind=kw.pop("kind", "material"), **kw)


async def test_every_result_is_its_own_message_at_the_latest_position(app, monkeypatch):
    """线上 11-12：同一天做完的 / 通知的都并进早上那张卡、不发新消息，他一条都看不到。现在每件事各发一条到最新的位置，不往旧消息里并。"""
    at(app, monkeypatch, 10)
    a = result(app, "甲")
    talk(app, "中午吃什么")
    talk(app, "下午开会")
    b = result(app, "乙", "notice", kind="tracking")
    assert on_card((await latest(app, 1))[0]) == [b["item_id"]]  # 最新一条就是乙，不是并进上面那张甲
    ra, rb = row(app, a["item_id"]), row(app, b["item_id"])
    assert ra["message_id"] != rb["message_id"] and [i["item_id"] for i in app.presentations.get(ra["presentation_id"])["data"]["items"]] == [a["item_id"]]
    talk(app, "晚上吃什么")
    c = result(app, "丙")
    msgs = await latest(app, 50)
    assert [on_card(m) for m in msgs if on_card(m)] == [[a["item_id"]], [b["item_id"]], [c["item_id"]]] and on_card(msgs[-1]) == [c["item_id"]]


async def test_results_after_clearing_the_chat_are_visible(app, monkeypatch):
    """他清空了对话：之后做完的事照样出现在清空后的对话里（以前并进清空前那张卡，chat.history 不返回）。"""
    at(app, monkeypatch, 10)
    a = result(app, "甲")
    await chat_clear.clear(app, app.session_store.main_session_id())
    assert await latest(app, 50) == []  # 做完的结果清空时不带过来
    b = result(app, "乙")
    c = result(app, "丙", "notice", kind="tracking")
    assert [on_card(m) for m in await latest(app, 50)] == [[b["item_id"]], [c["item_id"]]]
    assert [i["item_id"] for i in app.presentations.get(row(app, a["item_id"])["presentation_id"])["data"]["items"]] == [a["item_id"]]  # 清空前那张没被动过


async def test_items_merged_into_a_card_he_cannot_see_are_resent_once(app, monkeypatch):
    """升级前留下的：清空对话之后做完的几件事被并进了清空前那张卡，他从没见过。升级后各发一条到最新，只发一次；重复跑不再发。"""
    at(app, monkeypatch, 10)
    ex = app.proactive_exits
    a = result(app, "清空前就在卡里的")
    day = row(app, a["item_id"])
    await chat_clear.clear(app, app.session_store.main_session_id())
    late = [result(app, "清空后一"), result(app, "清空后二", "notice", kind="tracking"), result(app, "清空后三")]
    for it in late:
        merge_like_old_version(app, day, it)
    await ex.act(late[2]["item_id"], "no")  # 其中一件他在「主动发现」里处理过了
    talk(app, "在吗")
    ids = [late[0]["item_id"], late[1]["item_id"]]
    assert all(ex.gone(row(app, i)) == "cleared" for i in ids) and not any(on_card(m) for m in await latest(app, 50))  # 库里写着发过，他的对话里没有
    assert ex.flush() == 2
    assert [on_card(m) for m in await latest(app, 2)] == [[ids[0]], [ids[1]]] and all(ex.gone(row(app, i)) == "" for i in ids)  # 各发一条，在最新的位置
    # 清空前那张卡上只剩本来就在的和他处理过的：同一项不出现在两处
    assert [i["item_id"] for i in app.presentations.get(day["presentation_id"])["data"]["items"]] == [a["item_id"], late[2]["item_id"]]
    n = main_count(app)
    assert ex.flush() == 0 and ex.housekeep()["cards_flushed"] == 0 and main_count(app) == n  # 可重入：再跑不再发
    await chat_clear.clear(app, app.session_store.main_session_id())  # 他看过之后又清空：见过的不再补发
    assert ex.flush() == 0 and main_count(app) == n


def test_paused_never_shown_items_wait(app, monkeypatch):
    at(app, monkeypatch, 10)
    ex = app.proactive_exits
    a = result(app, "清空前就在卡里的")
    day = row(app, a["item_id"])
    with app.db.write() as c:
        ctx = json.loads(c.execute("SELECT context FROM sessions WHERE session_id=?", (app.session_store.main_session_id(),)).fetchone()[0] or "{}")
        ctx["clear"] = {"id": "clr_test", "at": time.time(), "t": time.time()}
        c.execute("UPDATE sessions SET context=? WHERE session_id=?", (dumps(ctx), app.session_store.main_session_id()))
    b = result(app, "清空后的")
    merge_like_old_version(app, day, b)
    until = ps.now_local(app) + timedelta(hours=3)
    monkeypatch.setattr(ps, "snoozed_until", lambda app: until)  # 主动消息暂停着：先不发，也不从原来那张卡上拿下来
    assert ex.flush() == 0 and row(app, b["item_id"])["presentation_id"] == day["presentation_id"]
    monkeypatch.setattr(ps, "snoozed_until", lambda app: None)
    assert ex.flush() == 1 and ex.gone(row(app, b["item_id"])) == ""


# ---------- 一批新到的话里有几件事：判断分别给结果，程序各自走 ----------
TRIP = "我周五去一趟外地，周日回来"


def trip(**kw) -> dict:
    """另一件事（和订水无关）：对方说要出门几天。"""
    return {"exit": "one_step", "weight": "useful", "reason": f"{WHO}要出门，问要不要订票", "topic": "周五出门的车票", "seen": f"{WHO}：{TRIP}", "standing": "open",
            "plan": "查周五去、周日回的车次，备到付款前", "button": "好，帮我订票", "no": "先不订", "do": "查周五去、周日回的车次并下单，付款那一下出卡给他确认",
            "research": "", "claim_ids": [], **kw}


def triggers(app) -> list[dict]:
    return app.db.all("SELECT * FROM proactive_triggers WHERE kind='event' ORDER BY created_at, rowid")


async def test_two_things_in_one_batch_get_two_results(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    n = main_count(phone)
    # 同一个会话连着来的几句并成一个触发：前一句还是订水，后一句是另一件事
    seen = model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：订两桶吧", button=old["button_label"], more=[trip()]))
    out = await run(phone, say("订两桶吧"), say(TRIP))
    assert len(seen["judge"]) == 1 and "订两桶吧" in seen["judge"][0] and TRIP in seen["judge"][0]  # 一次判断看到的是整批
    assert [(r["outcome"], r["topic"]) for r in out] == [("updated", "订桶装水"), ("enqueued", "周五出门的车票")]
    a, b = cards(phone)  # 订水那张就地改；另一件事单独一张卡，不被「改了卡」带过
    assert a["item_id"] == old["item_id"] and a["seen"] == f"{WHO}：订两桶吧" and a["button_label"] == old["button_label"]
    assert b["topic"] == "周五出门的车票" and b["status"] == "new" and b["message_id"] and main_count(phone) == n + 1
    assert phone.db.one("SELECT content FROM messages WHERE message_id=?", (b["message_id"],))["content"].count("订两桶") == 0
    t1, t2 = triggers(phone)[-2:]  # 另一件事有自己的触发：自己的那一句排最前，工单挂在它上面
    assert t1["status"] == "succeeded" and t1["reason"].startswith("update：改了卡") and t2["key"] == f"{t1['key']}+1"
    assert t2["status"] in ("queued", "succeeded") and t2["work_id"] and t2["detail"].split("\n")[0] == f"- {WHO}：{TRIP}"
    assert phone.db.one("SELECT brief FROM proactive_work WHERE work_id=?", (t2["work_id"],))["brief"].count(TRIP) >= 1  # 原话是它自己的那一句


async def test_each_thing_in_a_batch_follows_its_own_answer(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    await phone.proactive_exits.act(old["item_id"], "mute")
    # 第一件属于他点过「这类事以后不用管」的那一类（不再提）、第二件模型判不值得说（不出声）、第三件是新的请求（照常办）
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], more=[
        {"exit": "quiet", "weight": "none", "reason": "只是寒暄", "topic": "问好"}, trip()]))
    out = await run(phone, say("水的事记得啊"), say("最近还好吧"), say(TRIP))
    assert [r["outcome"] for r in out] == ["quiet", "quiet", "enqueued"] and "以后不用管" in out[0]["reason"] and "只是寒暄" in out[1]["reason"]
    assert [c["topic"] for c in cards(phone)] == ["订桶装水", "周五出门的车票"]
    ts = triggers(phone)[-3:]
    assert [t["status"] for t in ts][:2] == ["cancelled", "cancelled"] and ts[2]["work_id"] and len({t["trigger_id"] for t in ts}) == 3


async def test_dry_run_reports_every_thing_without_writing(phone, fake_llm):
    model(fake_llm, lambda sig, p: water(more=[trip()]))
    await run(phone, say("家里水快没了，订一桶吧"), say(TRIP))
    of = triggers(phone)[0]
    n_t, n_c = len(triggers(phone)), len(cards(phone))
    tr = phone.proactive
    r = await tr.replay(tr.replay_source(trigger_id=of["trigger_id"]), dry_run=True)
    assert r["outcome"] == "worth" and [x["outcome"] for x in r["more"]] == ["worth"] and r["more"][0]["brief"]["topic"] == "周五出门的车票"
    assert len(cards(phone)) == n_c and len(triggers(phone)) == n_t  # 只判不落：另一件事不记触发、不出卡


async def test_message_not_judged_before_restart_is_judged_soon_after(phone, fake_llm):
    """消息入库、还没判时 Core 重启：排着的那次去抖是进程里的任务，跟着没了；启动后补排一次（Triggers.resume，pam serve 起来时调），
    不等整点那次，卡照常出在对话最新的位置。没有待判的不排。"""
    tr = phone.proactive
    assert tr.resume() is False and tr._kick_task is None
    seen = model(fake_llm, lambda sig, p: water())
    await publish(phone, say(ASK))
    assert tr._pending() == 1 and seen.get("judge") is None  # 触发记下了，去抖还没到
    if tr._kick_task:  # 进程没了：排着的那次跟着没了
        tr._kick_task.cancel()
        tr._kick_task = tr._kick_due = None
    f = phone.cfg.data_dir / "design" / "policies" / "proactive.toml"
    mtime = f.stat().st_mtime
    f.write_text(BASE.replace("event_debounce_seconds = 3600", "event_debounce_seconds = 0"))  # 重启后的补判照新消息的去抖等：这里不等
    os.utime(f, (mtime + 10, mtime + 10))
    assert tr.resume() is True
    for _ in range(400):  # 最多 20 秒
        if cards(phone):
            break
        await asyncio.sleep(0.05)
    [c] = cards(phone)
    assert len(seen["judge"]) == 1 and c["topic"] == "订桶装水" and await in_latest(phone, c["item_id"])
