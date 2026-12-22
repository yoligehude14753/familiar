# 「这类事以后不用管」（用户 11-13 00:46 / 00:48：只要这一个选项，管一整类）：Familiar 自己发来的东西上的一个选项。点了之后这一类不再主动处理、不再来说；
# 哪一类是判断那一步出卡时写的一句（别的消息记标题和原文），属不属于这一类由模型对着清单定，程序不比字面、不设天数；设置里看得到这份清单、能恢复。
# 没点这个选项的一律正常判、正常发：「先不用」只收起这一张；连着没理不再整类先静；旧版因为「说过不要」拦着的升级后不再拦，
# 也不把历史上的「先不用」转成这个选项。用例断言到 chat.history 实际返回的最新几条。
from __future__ import annotations
from task_run_helpers import run_task

import asyncio
import json
import os
import time

import pytest
from test_card_gone import in_latest, latest, on_card, recent_part, row
from test_proactive_dedup import ASK, WHO, cards, first_card, main_count, model, run, say, water
from test_proactive_dedup import phone  # noqa: F401
from test_proactive_event_chain import phone as _phone  # noqa: F401

from pam.initiative import proactive_dont
from pam.initiative import proactive_settings as ps

OLD_KEYS = ("declined_overlap = 0.6\ndeclined_days = 30\nirrelevant_silence_days = 14\n"
            "ignored_weak_after = 3\nignored_after = 6\nignored_quiet_days = 7\n")


def muted_part(prompt: str) -> str:
    return prompt.split("他说过以后不用管的（", 1)[1]


def old_override(app) -> None:
    """线上覆盖文件里还留着被删的键：不报错、不起作用。"""
    f = app.cfg.data_dir / "design" / "policies" / "proactive.toml"
    f.write_text("[triggers]\nevent_debounce_seconds = 3600\ndebounce_seconds = 3600\n" + OLD_KEYS + "[quiet_hours]\nlearn = false\n")
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 5 + time.time() % 1))


async def new_cards_in_chat(app, known: set[str]) -> list[str]:
    """他现在打开主聊天，最新几条里有哪些之前没有的主动卡。"""
    return [i for m in await latest(app, 6) for i in on_card(m) if i not in known]


async def test_mute_keeps_that_kind_of_thing_quiet_until_restored(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    it = phone.proactive_exits.get(old["item_id"])
    assert it["mute"] == {"label": "不再提醒"} and it["muted"] is False
    [shown] = [i for m in await latest(phone) for x in m.get("presentations") or [] for i in x["data"].get("items") or [] if i["item_id"] == old["item_id"]]
    assert shown["mute"] == {"label": "不再提醒"}  # 他在聊天里看到的那张卡上有这个选项
    res = await phone.proactive_exits.act(old["item_id"], "mute")
    assert res["item"]["status"] == "declined" and res["item"]["muted"] is True
    [d] = proactive_dont.muted(phone.db)
    assert (d["type"], d["scope"], d["key"], d["label"], d["until"]) == ("muted", "kind", old["item_id"], "订桶装水", None)  # 判断没写哪一类：用卡的主题
    assert ASK in d["extra"]["seen"]
    [line] = ps.settings(phone)["dont"]  # 设置里看得到：哪一类，不到期，点的是哪个选项
    assert (line["id"], line["type"], line["what"], line["scope"], line["said"], line["until"]) == (d["id"], "muted", "订桶装水", "kind", "不再提醒", None)
    assert "说过以后不用管的这几类事（不主动去做，也不主动来说）：「订桶装水」" in ps.prefs_for_model(phone)  # 聊天、目标、定时任务各轮的模型也看得到
    # 这一类又来了：清单交给判断，它认出来（same_as 写清单里的 id）就不出卡——哪怕它同时写了要出
    known, n = {old["item_id"]}, main_count(phone)
    seen = model(fake_llm, lambda sig, p: water(same_as=d["id"], seen=f"{WHO}又问：是不是该订水了"))
    [r] = await run(phone, say("是不是该订水了"))
    part = muted_part(seen["judge"][-1])
    assert f"[{d['id']}]" in part and "「订桶装水」｜当时那条：" in part and ASK in part
    assert "他点了这类事以后不用管" in recent_part(seen["judge"][-1])
    assert r["outcome"] == "quiet" and "以后不用管" in r["reason"] and len(cards(phone)) == 1 and main_count(phone) == n
    assert await new_cards_in_chat(phone, known) == []
    # 它点的是那张卡的 id 也一样
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水订一下吧"))
    [r] = await run(phone, say("水订一下吧"))
    assert r["outcome"] == "quiet" and "以后不用管" in r["reason"] and await new_cards_in_chat(phone, known) == []
    # 不是这一类的事：判断没点清单（same_as 空）→ 照常出卡，在对话最新的位置
    model(fake_llm, lambda sig, p: water(topic="订电影票", seen=f"{WHO}：周六看电影要不要订票", reason="在问订票"))
    [r] = await run(phone, say("周六看电影要不要订票"))
    other = cards(phone)[-1]
    assert r["outcome"] == "enqueued" and other["topic"] == "订电影票" and await in_latest(phone, other["item_id"])
    known.add(other["item_id"])
    # 设置里恢复：清单空了，同一件事再来照常判、照常发
    ps.update(phone, {"dont_withdraw": [d["id"]]})
    assert proactive_dont.muted(phone.db) == [] and ps.settings(phone)["dont"] == [] and phone.proactive_exits.get(old["item_id"])["muted"] is False
    assert "以后不用管" not in ps.prefs_for_model(phone)
    seen = model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水到底订不订"))
    [r] = await run(phone, say("水到底订不订"))
    assert "（无）" in muted_part(seen["judge"][-1]) and r["outcome"] == "enqueued"
    [again] = await new_cards_in_chat(phone, known)
    assert row(phone, again)["status"] == "new" and await in_latest(phone, again)


async def test_not_now_only_closes_this_card(phone, fake_llm):
    """「先不用」只收起这一张：不记进「你说过不要的事」、不记「近期不要再提」，同一件事再来消息照常判、照常发。"""
    old = await first_card(phone, fake_llm)
    await phone.proactive_exits.act(old["item_id"], "no")
    await asyncio.sleep(0.05)
    assert row(phone, old["item_id"])["status"] == "declined" and phone.proactive_exits.get(old["item_id"])["muted"] is False
    assert proactive_dont.active(phone.db) == [] and ps.settings(phone)["dont"] == []
    assert phone.db.all("SELECT claim_id FROM memory_claims WHERE text LIKE '%不要再提%' OR text LIKE '%这周不订%'") == []
    seen = model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}又问：是不是该订水了"))
    [r] = await run(phone, say("是不是该订水了啊"))
    assert len(seen["judge"]) == 1  # 照常交给判断，没有在前面被拦掉
    assert "他点了先不用，只收起了那张卡" in recent_part(seen["judge"][-1]) and "（无）" in muted_part(seen["judge"][-1])
    assert r["outcome"] == "enqueued"
    [new] = await new_cards_in_chat(phone, {old["item_id"]})
    assert row(phone, new)["status"] == "new" and await in_latest(phone, new)
    # 再点一次「先不用」、同一件事再来：还是照常再发（不因为问过、他没要就不出声）
    await phone.proactive_exits.act(new, "no")
    [r] = await run(phone, say("嗯嗯，水的事"))
    assert r["outcome"] == "enqueued" and len(await new_cards_in_chat(phone, {old["item_id"], new})) == 1


async def test_old_rows_stop_blocking_and_not_now_is_not_turned_into_mute(phone, fake_llm):
    """升级前留下的：卡上点「先不用」记的、标过不相关的不再拦，也不转成「以后不用管」；聊天里亲口说某件事别管了的留在清单里。
    旧覆盖文件里的旧键、旧的「静着的类」记录都不报错、不起作用。"""
    t = time.time()
    phone.db.kv_set("proactive.dont", json.dumps([
        {"id": "dnt_old1", "type": "declined", "scope": "one", "key": "订桶装水", "label": "订桶装水", "said": "这周不订", "at": t - 3600, "until": t + 29 * 86400,
         "extra": {"conversation": WHO, "actor": WHO, "body": ASK}},
        {"id": "dnt_old2", "type": "irrelevant", "scope": "one", "key": "event:notification|订桶装水", "label": "订桶装水", "said": "", "at": t - 3600,
         "until": t + 13 * 86400, "extra": {"work_id": "pwk_x"}},
        {"id": "dnt_old3", "type": "declined", "scope": "one", "key": "团购的事", "label": "团购的事", "said": "团购的事别管了", "at": t - 3600, "until": t + 29 * 86400,
         "extra": {}}], ensure_ascii=False))
    phone.db.kv_set("proactive.quiet_kinds", json.dumps({"event:message": {"until": t + 5 * 86400, "since": 0, "n": 6, "weak": False, "at": t}}))
    old_override(phone)
    seen = model(fake_llm, lambda sig, p: water())
    [r] = await run(phone, say(ASK))
    assert len(seen["judge"]) == 1 and r["outcome"] == "enqueued"  # 以前这句在判断前就被「说过不要」/「这类先静着」拦掉
    [c] = cards(phone)
    assert c["status"] == "new" and await in_latest(phone, c["item_id"])
    assert [m["id"] for m in proactive_dont.muted(phone.db)] == ["dnt_old3"]
    part = muted_part(seen["judge"][-1])
    assert "团购的事" in part and "订桶装水" not in part
    s = ps.settings(phone)
    assert [d["id"] for d in s["dont"]] == ["dnt_old3"] and s["quiet_kinds"] == []
    assert ps.update(phone, {"restore_kinds": ["event:message"]})["quiet_kinds"] == []  # 旧端还会发：照收


async def test_unanswered_cards_never_silence_the_kind(phone, fake_llm):
    """连着好几张卡没理、说了先不用：这一类照常判、照常发（以前 3 张少发、6 张全停一周）。"""
    ex = phone.proactive_exits
    for i in range(7):
        it = ex.post(exit="one_step", seen=f"{WHO}：第 {i} 件事", did="要我办吗？", button=("办", "confirm"), dismiss="先不用", topic=f"第 {i} 件事",
                     kind="event:message", origin="event:notification", payload={"trigger_id": f"trg_{i}"})
        if i % 2:
            await ex.act(it["item_id"], "no")
    with phone.db.write() as c:
        c.execute("UPDATE proactive_exits SET delivered_at=delivered_at-3*86400, created_at=created_at-3*86400")
    seen = model(fake_llm, lambda sig, p: water())
    [r] = await run(phone, say(ASK))
    assert len(seen["judge"]) == 1 and r["outcome"] == "enqueued"
    new = cards(phone)[-1]
    assert new["topic"] == "订桶装水" and await in_latest(phone, new["item_id"])
    assert ps.settings(phone)["quiet_kinds"] == [] and "没理" not in ps.prefs_for_model(phone)


async def test_cards_that_skip_the_judge_have_no_mute(phone):
    """程序直接发的通知卡（建了跟进、模型连不上）：没有哪一步会去看清单，卡上没有这个选项（点了也拦不住），硬发 mute 报错。"""
    it = phone.proactive_exits.post(exit="notice", seen="「查快递」还没有结果", did="建了跟进，没变化不打扰", button=("撤销", "undo"), topic="查快递", kind="tracking")
    assert it["mute"] is None and it["muted"] is False
    with pytest.raises(ValueError):
        await phone.proactive_exits.act(it["item_id"], "mute")
    assert proactive_dont.muted(phone.db) == []


async def test_said_in_chat_about_one_thing_joins_the_same_list(phone, fake_llm):
    """他在聊天里说某件事别管了（助手记的那一条）：和卡上点的在同一份清单里交给判断，不到期，设置里能撤回。"""
    ps.update(phone, {"dont": {"what": "团购的事", "said": "团购的事别管了"}})
    [d] = proactive_dont.muted(phone.db)
    assert (d["type"], d["scope"], d["label"], d["until"]) == ("said", "one", "团购的事", None)
    seen = model(fake_llm, lambda sig, p: water(same_as=d["id"], topic="团购", seen=f"{WHO}：团购还参加吗"))
    [r] = await run(phone, say("团购还参加吗"))
    part = muted_part(seen["judge"][-1])
    assert f"[{d['id']}]" in part and "团购的事" in part and "他说：团购的事别管了" in part
    assert r["outcome"] == "quiet" and cards(phone) == []
    ps.update(phone, {"dont_withdraw": [d["id"]]})
    assert proactive_dont.muted(phone.db) == []


async def test_judge_writes_which_kind_and_that_is_what_gets_recorded(phone, fake_llm):
    """哪一类由判断那一步在出卡时写一句（sort）：他点的时候记下的就是这句，设置里和给模型的清单里都是它。"""
    model(fake_llm, lambda sig, p: water(sort="家里日用品该补货了"))
    [r] = await run(phone, say(ASK))
    assert r["outcome"] == "enqueued"
    [c] = cards(phone)
    await phone.proactive_exits.act(c["item_id"], "mute")
    [d] = proactive_dont.muted(phone.db)
    assert d["label"] == "家里日用品该补货了" and [x["what"] for x in ps.settings(phone)["dont"]] == ["家里日用品该补货了"]
    seen = model(fake_llm, lambda sig, p: water(same_as=d["id"], topic="买纸巾", seen=f"{WHO}：纸巾也没了"))
    [r] = await run(phone, say("纸巾也没了，买点吧"))  # 另一件事、同一类：不出卡
    assert "「家里日用品该补货了」" in muted_part(seen["judge"][-1]) and r["outcome"] == "quiet" and len(cards(phone)) == 1


async def test_familiar_own_messages_carry_the_option_and_user_asked_ones_do_not(phone, fake_llm):
    """不是卡的主动消息（目标推进的话、Familiar 自己建的跟进的结果）标签上也有这个选项；他自己建的定时任务、提醒没有；主动卡的在卡上。
    点了记下这条消息的标题和原文，设置里能恢复，给各轮模型看的设置说明里列出来。"""
    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import RpcError

    app, rpc = phone, Rpc(phone, background=lambda c: None)
    main = app.session_store.main_session_id()
    gid = app.goals.create("把旧仓库里写着的口令清掉")["goal_id"]
    goal_mid = app.session_store.post_agent_message(main, "我注意到还有两处配置里写着口令，要不要我先列出来？", meta={"source": "goal_loop", "goal_id": gid, "tell_state": "waiting"})
    mine = app.tasks.create("每天看一眼汇率", "查今天美元兑人民币的汇率", "daily@09:00")["job_id"]
    own = app.tasks.track("跟进耳机快递", "去购物 App 的订单页看耳机的物流", "interval@4h", done_when="物流显示已签收", object_key="耳机", announce=False)["job_id"]
    for jid, reply in ((mine, "今天 7.12。"), (own, "耳机到驿站了。")):
        fake_llm.push(reply)
        await run_task(app, jid, trigger='scheduled')
    card = await first_card(app, fake_llm)

    async def labels() -> dict[str, dict]:
        msgs = (await rpc.call("chat.history", {"session_id": "main"}, None))["messages"]
        return {m["label"]["kind"] + ":" + (m["label"].get("title") or ""): {**m["label"], "mid": m["message_id"]} for m in msgs if m.get("label")}

    got = await labels()
    assert got["goal:把旧仓库里写着的口令清掉"]["mute"] == {"label": "不再提醒", "done": False}
    assert got["follow:跟进耳机快递"]["mute"] == {"label": "不再提醒", "done": False}
    assert "mute" not in got["task:每天看一眼汇率"]
    assert got["proactive:订桶装水"]["mute"] == {"label": "不再提醒", "done": False}  # 主动卡的入口也在这条消息的 ⋯ 菜单里（消息标签），端上不再画在卡上
    assert app.proactive_exits.get(card["item_id"])["mute"]  # 卡上的 item.mute 只给「主动发现」列表用

    res = await rpc.call("proactive.mute", {"message_id": goal_mid})
    assert res["label"]["mute"]["done"] is True and (await labels())["goal:把旧仓库里写着的口令清掉"]["mute"]["done"] is True
    [d] = proactive_dont.muted(app.db)
    assert (d["type"], d["scope"], d["key"], d["label"]) == ("muted", "kind", "msg:" + goal_mid, "把旧仓库里写着的口令清掉")
    assert "还有两处配置里写着口令" in d["extra"]["seen"]
    await rpc.call("proactive.mute", {"message_id": goal_mid})  # 再点一次不重复记
    assert len(proactive_dont.muted(app.db)) == 1
    [line] = ps.settings(app)["dont"]
    assert (line["what"], line["scope"], line["said"]) == ("把旧仓库里写着的口令清掉", "kind", "不再提醒")
    assert "「把旧仓库里写着的口令清掉」" in ps.prefs_for_model(app)
    seen = model(fake_llm, lambda sig, p: water())
    await run(app, say("周六看电影要不要订票"))
    assert "「把旧仓库里写着的口令清掉」｜当时那条：我注意到还有两处配置里写着口令" in muted_part(seen["judge"][-1])  # 判断那一步也看得到
    with pytest.raises(RpcError):  # 他自己建的定时任务的结果上没有这个选项
        await rpc.call("proactive.mute", {"message_id": got["task:每天看一眼汇率"]["mid"]})
    with pytest.raises(RpcError):
        await rpc.call("proactive.mute", {"message_id": "msg_none"})
    ps.update(app, {"dont_withdraw": [d["id"]]})  # 设置里恢复
    assert (await labels())["goal:把旧仓库里写着的口令清掉"]["mute"]["done"] is False and "以后不用管" not in ps.prefs_for_model(app)
    # 主动卡消息：同一个入口（⋯ 菜单）点了，按卡上的那一项记，卡收起、记成「以后不用管」
    cur = (await labels())["proactive:订桶装水"]  # 中途又跑过一轮判断，卡可能被挪到最新：用现在这条
    assert cur["mute"]["done"] is False
    res = await rpc.call("proactive.mute", {"message_id": cur["mid"]})
    assert res["label"]["mute"]["done"] is True
    assert (await labels())["proactive:订桶装水"]["mute"]["done"] is True
    assert app.proactive_exits.get(card["item_id"])["muted"] is True


async def test_old_work_card_never_is_the_same_option(phone, fake_llm):
    """旧预览卡上的「这类以后不再主动做」并进这一个选项：记下是哪一类交给模型认，不再把这一大类整个关掉；以前这样关掉的照旧关着、能恢复。"""
    app = phone
    w = app.proactive.enqueue_work({"kind": "event", "key": "ev:w1", "origin": "wechat", "title": "团购接龙", "cls": "message"}, [], {"topic": "团购接龙", "seen": f"{WHO}：团购接龙开了"})
    assert app.proactive.feedback(w["work_id"], "never")["ok"]
    [d] = proactive_dont.muted(app.db)
    assert (d["type"], d["scope"], d["label"]) == ("muted", "kind", "团购接龙") and proactive_dont.active(app.db, "never") == []
    seen = model(fake_llm, lambda sig, p: water())
    [r] = await run(app, say(ASK))  # 同一大类（别人发来的消息）的别的事：照常判、照常发
    assert len(seen["judge"]) == 1 and "「团购接龙」" in muted_part(seen["judge"][-1]) and r["outcome"] == "enqueued"
    proactive_dont.add(app.db, "never", "event", label="event", scope="kind")  # 升级前按大类关掉的：照旧由程序挡，设置里能恢复
    seen = model(fake_llm, lambda sig, p: water())
    [r] = await run(app, say("水的事怎么说"))
    assert r["outcome"] == "quiet" and not seen.get("judge")
