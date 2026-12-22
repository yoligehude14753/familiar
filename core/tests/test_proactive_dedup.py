# 同一件事又来了（docs/design/proactive.md「同一件事又来了」；用户 11-13：「识别到了就重发，除非用户点不再提醒」）：
# 这次值不值得出声由判断定；它说值得，程序就出，不再因为「办过、问过、没有新东西」不出声、也不先问「要不要再办」。判断交的 same_as（说的是之前哪一件）
# 只用来定发哪一张：那件事的卡还开着就改那张、挪到最新，了结了的另出一张。不看过了几天、问过几次、信号强弱。
# 假模型，不连真服务；要「过了一天」的用例改库里的时间，不挪时钟。
from __future__ import annotations
from card_click import click, retry_click  # noqa: F401

import json
import os
import time

import pytest
from conftest import finish, prompt_of, step_of
from test_proactive_event_chain import cards, notif, publish, signal_of
from test_proactive_event_chain import phone as _phone  # noqa: F401

from pam.initiative import proactive_dont
from pam.initiative.proactive_events import split_lines

WHO = "室友"
ASK = "家里水快喝完了，是不是要订水了"
# 同事件链的 phone 夹具（手动「立即运行」、白天）
BASE = "[triggers]\nevent_debounce_seconds = 3600\ndebounce_seconds = 3600\n[quiet_hours]\nlearn = false\n"
_n = iter(range(1, 10_000))


@pytest.fixture
def phone(_phone):
    set_policy(_phone, "")
    return _phone


def say(text: str, **kw) -> dict:
    return notif(text, WHO, key=f"0|com.tencent.mm|{WHO}{next(_n)}", **kw)


def set_policy(app, extra: str) -> None:
    """运行时覆盖 policies/proactive.toml；mtime 往后挪，下一次取参数一定重读（热改）。"""
    f = app.cfg.data_dir / "design" / "policies" / "proactive.toml"
    f.write_text(BASE + extra)
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 5 + time.time() % 1))


def water(**kw) -> dict:
    """判断对「订水」这件事交的东西；same_as 由用例给。"""
    return {"exit": "one_step", "weight": "useful", "reason": f"{WHO}在问订水", "topic": "订桶装水", "seen": f"{WHO}：{ASK}", "standing": "open",
            "plan": "找上次那家下单，付款那一下出卡给你确认", "button": "好，帮我下单", "no": "这周不订", "do": "在外卖 App 找上次订的桶装水下单，付款那一下出卡给他确认",
            "research": "", "claim_ids": [], **kw}


def model(fake_llm, answer, seen: dict | None = None):
    """answer(信号正文, 整份提示) → judge 交的字段；后面的核实 / 提议用固定回答。"""
    seen = {} if seen is None else seen

    def r(m, role, tools):
        st = step_of(m)
        if st == "proactive/judge":
            if signal_of(m).startswith("新背景）"):  # 「不用了」记成的边界会另起一个「新背景」触发：不在这里测
                return finish(exit="quiet", reason="不改变做法", topic="其他", claim_ids=[])
            seen.setdefault("judge", []).append(prompt_of(m))
            return finish(**answer(signal_of(m), prompt_of(m)))
        if st == "proactive_work/offer":
            return finish(text=f"{WHO}说家里水快喝完了。上次订的那家今天还能送。要我下单吗？", yes="好，帮我下单", no="这周不订",
                          do="在外卖 App 找上次订的桶装水下单，付款那一下出卡给他确认")
        if st:
            return finish(outcome="no_change", reason="查过")
        return "查过了，上次那家今天还能送。"
    fake_llm.responder = r
    return seen


async def run(app, *items, wait: float = 20) -> list[dict]:
    if items:
        await publish(app, *items)
    res = await app.proactive.run_now(wait=wait)
    return [x for x in res["results"] if x["kind"] == "event"]


async def first_card(app, fake_llm) -> dict:
    """第一次：对方问要不要订水 → 备好一张差一步的卡。"""
    model(fake_llm, lambda sig, p: water())
    [r] = await run(app, say(ASK))
    assert r["outcome"] == "enqueued"
    [c] = cards(app)
    assert c["exit"] == "one_step" and c["status"] == "new" and c["message_id"]
    return c


def settle(app, iid: str, **cols) -> None:
    """把卡改成某个了结的状态（默认：他点了、办成了）。"""
    cols = {"status": "acted", "run_state": "done", "acted_at": time.time(), **cols}
    with app.db.write() as c:
        c.execute(f"UPDATE proactive_exits SET {', '.join(f'{k}=?' for k in cols)} WHERE item_id=?", (*cols.values(), iid))


def backdate(app, iid: str, hours: float) -> None:
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET created_at=created_at-?, delivered_at=delivered_at-?, acted_at=acted_at-? WHERE item_id=?", (*[hours * 3600] * 3, iid))


def main_count(app) -> int:
    return app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=? AND role='assistant'", (app.session_store.main_session_id(),))["n"]


def works(app) -> list[dict]:
    return app.db.all("SELECT * FROM proactive_work ORDER BY created_at, rowid")


# ---------- 对照表 A：办成之后对方提出新的明确要求（线上记录 3）----------
async def test_new_request_after_done_goes_out_again_with_last_time(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    settle(phone, old["item_id"])
    seen = model(fake_llm, lambda sig, p: water(same_as=old["item_id"], weight="urgent", standing="agreed", seen=f"{WHO}：水又喝完了，再订一桶吧"))
    [r] = await run(phone, say("水又喝完了，再订一桶吧"))
    assert r["outcome"] == "enqueued" and r["exit"] == "one_step"  # 主题名和上次一样也照常发起：以前在这里被「7 天内做过」压掉
    prior = seen["judge"][-1].split("最近办过 / 提过的和判过没出声的（", 1)[1]
    assert f"[{old['item_id']}]" in prior and "「订桶装水」：办成了" in prior  # 上一次什么时候、做到哪，给判断看
    rules = seen["judge"][-1].split("信号（")[0]  # 提示词正文：不再让模型照抄旧主题名、也不用它自己决定改哪张卡
    assert "照抄" not in rules and "update" not in rules and "same_as" in rules
    new = cards(phone)[-1]
    assert len(cards(phone)) == 2 and new["item_id"] != old["item_id"] and new["topic"] == old["topic"] and new["status"] == "new" and new["message_id"]
    assert new["why"].startswith("上次 ") and "办成了" in new["why"] and "来自：" in new["why"]  # 卡上带一句上次的情况
    assert json.loads(works(phone)[-1]["brief"])["again"]["of"] == old["item_id"]


# ---------- 办成过的事又被提起（线上记录 2）→ 照常再发一张；这张还开着时再提 → 改这张；点「先不用」只收起这一张，再来照常再发 ----------
async def test_mentioned_again_goes_out_again_and_not_now_only_closes_that_card(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    settle(phone, old["item_id"])
    seen = model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}又问：是不是该订水了"))
    await publish(phone, say("到哪了"))
    await publish(phone, say("是不是该订水了"))
    await publish(phone, say("晚上吃啥"))
    [t] = phone.db.all("SELECT * FROM proactive_triggers WHERE status='queued' AND work_id IS NULL")
    assert json.loads(t["payload"])["count"] == 3  # 同一会话没判的几句并成一个触发
    [r] = await run(phone)
    assert r["outcome"] == "enqueued" and not r.get("ask")  # 不先问「要不要再办」，也不因为办过不出声
    new = cards(phone)[-1]
    assert len(cards(phone)) == 2 and new["item_id"] != old["item_id"] and new["status"] == "new" and new["message_id"]
    assert new["seen"] == f"{WHO}又问：是不是该订水了" and new["why"].startswith("上次 ") and "ask" not in json.loads(new["payload"])
    # 这张还开着：对方再提一遍，改这张、不另出一张
    [again] = await run(phone, say("水的事别忘了"))
    assert again["outcome"] == "updated" and again["card_id"] == new["item_id"] and len(cards(phone)) == 2
    # 点「先不用」：只收起这一张，不记成说过不要；同一件事再来照常再发一张
    await phone.proactive_exits.act(new["item_id"], "no")
    assert proactive_dont.active(phone.db) == []
    n_judge = len(seen["judge"])
    [after] = await run(phone, say("是不是该订水了啊"))
    assert after["outcome"] == "enqueued" and len(seen["judge"]) == n_judge + 1 and len(cards(phone)) == 3
    assert cards(phone)[-1]["status"] == "new" and cards(phone)[-1]["message_id"]


# ---------- 对照表 C / G / U：问的是别的、寒暄、不相干的新消息 ----------
async def test_model_quiet_and_unrelated_messages_are_left_alone(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    settle(phone, old["item_id"])

    def answer(sig, p):
        if "看电影" in sig:  # 不相干的新消息：不归到旧主题下面，当新的一件事
            return water(topic="周六看电影", seen=f"{WHO}约你周六看电影", plan="要我看看场次吗？", button="帮我看场次", do="查周六的场次")
        return {"exit": "quiet", "weight": "none", "reason": "问的是上次怎么订的，不是要再订" if "怎么订" in sig else "寒暄", "topic": "订桶装水",
                "same_as": old["item_id"]}
    model(fake_llm, answer)
    [asked_how] = await run(phone, say("你上次水是怎么订的"))  # 线上记录 4：问渠道，不是要订
    [thanks] = await run(phone, say("好的谢谢"))  # 他刚处理完，对方来一句寒暄
    assert asked_how["outcome"] == thanks["outcome"] == "quiet" and len(cards(phone)) == 1
    [movie] = await run(phone, say("周六要不要一起看电影"))
    assert movie["outcome"] == "enqueued" and [c["topic"] for c in cards(phone)] == ["订桶装水", "周六看电影"]
    assert cards(phone)[-1]["why"].startswith("来自：")  # 不是同一件事：不带「上次」


# ---------- 同一条通知再到 / 原话转述：值不值得出声是判断的事，它说值得就再发，程序不因为「办过、这次没有新东西」压掉 ----------
async def test_same_notice_again_goes_out_when_the_judge_says_so(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    settle(phone, old["item_id"])
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"]))
    [r] = await run(phone, say(f"刚才说了，{ASK}"))
    assert r["outcome"] == "enqueued" and len(cards(phone)) == 2 and cards(phone)[-1]["message_id"]


# ---------- 对照表 F：资讯 / 材料类同题材（弱信号）：同样照模型说的走，代码不因为信号弱就一律不出声 ----------
async def test_weak_signal_on_handled_topic_follows_the_model_too(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    settle(phone, old["item_id"])
    tr = phone.proactive

    async def feed(i: int) -> dict:
        model(fake_llm, lambda sig, p: {"exit": "suggest", "weight": "useful", "reason": "同题材的资讯", "topic": "订桶装水", "seen": f"看到一篇桶装水的测评（{i}）",
                                        "plan": "要不要换一家？", "button": "就这么办", "same_as": old["item_id"], "claim_ids": []})
        tid = tr.record("feed", f"feed:water{i}", origin="feed:rss", title="桶装水横向测评", detail="- 桶装水横向测评")
        return await tr.judge(phone.db.one("SELECT * FROM proactive_triggers WHERE trigger_id=?", (tid,)))

    r = await feed(0)  # 办过的题材，模型说值得提：照常提（以前弱信号遇到办过的事一律被代码压掉），建议也进主聊天
    new = cards(phone)[-1]
    assert r["outcome"] == "posted" and len(cards(phone)) == 2 and new["exit"] == "suggest" and new["message_id"]
    r = await feed(1)  # 那张建议还开着：改那张，不另出一张
    assert r["outcome"] == "updated" and r["card_id"] == new["item_id"] and len(cards(phone)) == 2


# ---------- 对照表 H / I：上一张卡还开着，做法没变（只是又提起）→ 改这张、挪到最新，不另出一张 ----------
# 做法（do / did）换了的另见 test_changed_card_meaning_gets_a_new_id：已经发到他眼前的卡不再复用同一个 item_id。
async def test_open_card_is_updated_not_duplicated(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    n_msg = main_count(phone)
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水的事记得啊", do=old["do"]))
    [r] = await run(phone, say("水的事记得啊"))
    assert r["outcome"] == "updated" and r["card_id"] == old["item_id"] and r["notified"]
    [c] = cards(phone)  # 同一件事、同一个做法：还是这一张，换成最新那句「看到了」并挪到最新（原来那条撤掉，条数不变）
    assert c["seen"] == f"{WHO}：水的事记得啊" and c["do"] == old["do"] and c["item_id"] == old["item_id"]
    assert main_count(phone) == n_msg and len(works(phone)) == 1 and c["message_id"] != old["message_id"]
    assert not phone.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (old["message_id"],))
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水的事别忘了啊", do=old["do"]))
    [again] = await run(phone, say("水的事别忘了啊"))  # 再来一次：照旧是这一张
    assert again["outcome"] == "updated" and again["card_id"] == old["item_id"] and again["moved"]
    assert len(cards(phone)) == 1 and main_count(phone) == n_msg and len(works(phone)) == 1


# ---------- 同一主题换了做法：已经发到他眼前的卡不复用 item_id ----------
async def test_changed_card_meaning_gets_a_new_id(phone, fake_llm):
    """同 topic A→B：B 是新的一张卡，A 那张原样留着——端上旧快照点 A，执行的是 A 写着的那件事，不是 B。"""
    old = await first_card(phone, fake_llm)
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：换成瓶装水吧",
                                         plan="改订另一家的一箱瓶装水", button="按新方案准备", do="在另一个外卖 App 订一箱瓶装水"))
    [result] = await run(phone, say("换成瓶装水吧"))

    all_cards = cards(phone)
    assert result["outcome"] == "enqueued" and len(all_cards) == 2
    [fresh_card] = [c for c in all_cards if c["item_id"] != old["item_id"]]
    assert fresh_card["do"] == "在另一个外卖 App 订一箱瓶装水" and fresh_card["status"] == "new"
    kept = phone.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (old["item_id"],))
    assert kept["do"] == old["do"] and kept["status"] == "new"  # 旧卡没被改写：点它还是它写着的那件事


async def test_old_card_click_still_runs_what_it_showed(phone, fake_llm, monkeypatch):
    old = await first_card(phone, fake_llm)
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：换成瓶装水吧",
                                         plan="改订另一家的一箱瓶装水", button="按新方案准备", do="在另一个外卖 App 订一箱瓶装水"))
    await run(phone, say("换成瓶装水吧"))

    ack = await click(phone.proactive_exits, old["item_id"], "confirm", card_revision=old["card_revision"])
    assert ack["accepted"]
    snapshot = phone.proactive_exits.attempt_snapshot(ack["attempt_id"])
    assert snapshot["instruction"] == old["do"]  # 点旧卡跑的还是它写着的那件事，不是同主题新卡的做法


# ---------- 同一件事、同一做法又来：仍然只在原来那张卡上更新（修复不把去重丢掉） ----------
async def test_same_card_meaning_still_deduplicates(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"], seen=f"{WHO}：水的事记得啊", do=old["do"]))
    [result] = await run(phone, say("水的事记得啊"))

    all_cards = cards(phone)
    assert result["outcome"] == "updated" and result["card_id"] == old["item_id"]
    assert len(all_cards) == 1 and all_cards[0]["do"] == old["do"]


# ---------- 再来几次都一样：没有间隔和次数 ----------
async def test_coming_again_has_no_code_side_gap_or_count(phone, fake_llm):
    """办成过的事每次又来、判断说值得，都照常再发一张：代码不按「24 小时内问过」「已经问过 2 次」压掉。
    旧覆盖文件里留着 ask_gap_hours / ask_max / window_days 不报错、也不起作用。"""
    old = await first_card(phone, fake_llm)
    settle(phone, old["item_id"])
    set_policy(phone, "[dedup]\nask_max = 1\nask_gap_hours = 24\nwindow_days = 7\n")
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"]))
    for i in (1, 2, 3):
        [r] = await run(phone, say(f"是不是该订水了（第 {i} 次）"))
        assert r["outcome"] == "enqueued" and not r.get("ask"), (i, r)
        settle(phone, cards(phone)[-1]["item_id"])  # 他点了，办成了
    assert len(cards(phone)) == 4


# ---------- 对照表 M / N：模型没点名是之前哪一件 → 就是新的一件事，照常发起（代码不按主题名替它认）；点了名、那件事已了结 → 照常再发，带一句上次 ----------
async def test_unnamed_is_a_new_thing_and_named_goes_out_with_last_time(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    settle(phone, old["item_id"])
    backdate(phone, old["item_id"], 1)  # 刚办过（远在以前的 7 天窗口内）也一样
    seen = model(fake_llm, lambda sig, p: water())  # 没交 same_as：主题名和上次一模一样
    [r] = await run(phone, say("该订水了吧"))
    assert r["outcome"] == "enqueued" and not r.get("ask") and len(cards(phone)) == 2
    assert "again" not in json.loads(works(phone)[-1]["brief"])
    assert f"[{old['item_id']}]" in seen["judge"][-1]  # 上次那件给它看了，认不认是它的事
    settle(phone, cards(phone)[-1]["item_id"])
    model(fake_llm, lambda sig, p: water(same_as="pci_nope"))  # 点的 id 不存在：对不上，同样当新的一件事
    [r] = await run(phone, say("再订一桶"))
    assert r["outcome"] == "enqueued" and len(cards(phone)) == 3
    settle(phone, cards(phone)[-1]["item_id"])
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"]))  # 点了名：照常再发，不先问
    [r] = await run(phone, say("水的事"))
    assert r["outcome"] == "enqueued" and not r.get("ask") and cards(phone)[-1]["why"].startswith("上次 ")


# ---------- 对照表 D / O / V：测试重放做过的、没做成的、查过没提的，都不挡 ----------
async def test_replayed_failed_and_unseen_priors_do_not_block(phone, fake_llm):
    tr = phone.proactive
    model(fake_llm, lambda sig, p: water())
    # 线上记录 1：同一条通知被重放了两次（测试），留下两张工作单
    await publish(phone, say(ASK))
    [t] = phone.db.all("SELECT * FROM proactive_triggers WHERE kind='event'")
    for _ in range(2):
        out = await tr.replay(tr.replay_source(trigger_id=t["trigger_id"]), wait=20)
        assert out["outcome"] == "enqueued"
    assert len(works(phone)) == 2 and tr.priors("event") == [] and len(tr.priors("event", test=True)) == 2
    [real] = await run(phone)  # 真实的那一句照常发起，不被重放做过的压掉，也不问「要不要再办」
    assert real["outcome"] == "enqueued" and len(works(phone)) == 3
    real_card = next(c for c in cards(phone) if c["work_id"] == real["work_id"])
    assert "上次" not in real_card["why"]
    # 那一单后来没做成：不算办过，再提就是新的一件事
    with phone.db.write() as c:
        c.execute("UPDATE proactive_work SET status='failed' WHERE work_id=?", (real["work_id"],))
        c.execute("DELETE FROM proactive_exits WHERE work_id=?", (real["work_id"],))
    seen = model(fake_llm, lambda sig, p: water(same_as=real["work_id"]))
    [r] = await run(phone, say("水真的没了"))
    assert r["outcome"] == "enqueued" and "「订桶装水」：没做成（不算办过）" in seen["judge"][-1]
    # 做完了、可 artifact_ids 是空的（他手上其实没有东西）：D20 起不再渲染成「查过，没提」，照实写「已交付但无文件」；
    # 卡上仍然不写「上次」（没给过他东西），再有人提照常发起，不问
    with phone.db.write() as c:
        c.execute("DELETE FROM proactive_exits WHERE work_id=?", (r["work_id"],))
    [last] = [x for x in tr.priors("event") if x["work"] == r["work_id"]]
    assert (last["code"], last["state"]) == ("delivered", "closed")
    assert tr._fate(last) == "已交付但无文件（artifact_ids=[]）" and tr._last(last) == ""
    model(fake_llm, lambda sig, p: water(same_as=r["work_id"]))
    [v] = await run(phone, say("是不是该订水了"))
    assert v["outcome"] == "enqueued" and "上次" not in cards(phone)[-1]["why"]


# ---------- 在别处办成的（没经过主动链路）也是「上一次」----------
async def test_done_elsewhere_counts_as_last_time(phone, fake_llm):
    from pam.tasking import task_done

    seen: dict = {}

    def answer(sig, p):
        cid = phone.db.one("SELECT claim_id FROM memory_claims WHERE origin=?", (task_done.ORIGIN,))["claim_id"]
        return water(same_as=cid)
    model(fake_llm, answer, seen)
    real = fake_llm.responder
    fake_llm.responder = lambda m, role, tools: finish(done=True, text="已办成：在外卖 App 订了一桶水并付款", close_ids=[]) if step_of(m) == "memory/done" else real(m, role, tools)
    await task_done.record(phone, what="在外卖 App 订桶装水", where="外卖 App", detail="支付成功", ref="phone:run_d1", sure=True)
    [r] = await run(phone, say(ASK))  # 在别处办成过、又有人提：照常再发，卡上带一句上次
    assert r["outcome"] == "enqueued" and not r.get("ask")
    assert "又有人提起时 same_as 写这里的 id" in seen["judge"][-1]
    new = cards(phone)[-1]
    assert new["topic"] == "订桶装水" and "办成了" in new["why"]
    [r] = await run(phone, say("该订水了吧"))  # 那张还开着：按同一件认出来，改那张、不另出
    assert r["outcome"] == "updated" and r["card_id"] == new["item_id"] and len(cards(phone)) == 1


# ---------- 对照表 P / Q / R / S：他在跟的事状态变了 ----------
def order(app, body: str, n: int) -> None:
    t = time.time()
    app.proactive.events.on_event({"obs_id": f"obs_order{n}", "cls": "order", "app": "购物", "package": "shop.example", "conversation": "订单通知", "actor": "",
                                            "body": body, "text": body, "direction": "in", "observed_at": t, "created_at": t})


def parcel(**kw) -> dict:
    return {"exit": "done", "weight": "useful", "reason": "他买的东西状态变了", "topic": "包裹物流", "seen": "购物：你的包裹运输中", "standing": "open",
            "plan": "跟这单到签收", "research": "看物流到哪了", "claim_ids": [], **kw}


async def test_tracked_thing_changes_update_card_and_important_ones_notify(phone, fake_llm):
    job = phone.tasks.create("包裹物流", "看看包裹到哪了", "daily@09:00", created_by="assistant", done_when="签收")["job_id"]
    card = phone.proactive_exits.post(exit="done", seen="购物：你的包裹已发货", did="跟上了「包裹物流」，签收为止", button=("撤销", "undo"), topic="包裹物流",
                                      kind="event:order", origin="event:shop.example:订单通知", job_id=job)
    iid, first_msg = card["item_id"], phone.proactive_exits.get(card["item_id"])
    row = lambda: phone.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))  # noqa: E731
    mid, n_msg = row()["message_id"], main_count(phone)
    assert mid and first_msg["status"] == "new"
    [p] = [x for x in phone.proactive.priors("event") if x["id"] == iid]
    assert (p["code"], p["state"]) == ("following", "open")
    has = lambda m: bool(phone.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (m,)))  # noqa: E731
    # P：中间状态（运输中），值得但不要紧 → 卡换成最新的、挪到最新（还是这一张，原来那条撤掉），照普通的通知、不升成要紧的
    model(fake_llm, lambda sig, p: parcel(same_as=iid))
    order(phone, "你的包裹运输中", 1)
    [r] = await run(phone)
    assert r["outcome"] == "updated" and r["notified"] and row()["seen"] == "购物：你的包裹运输中" and row()["did"].startswith("跟上了")
    assert main_count(phone) == n_msg and row()["message_id"] != mid and not has(mid) and not row()["timely"] and len(works(phone)) == 0
    mid = row()["message_id"]
    # 模型觉得这次不值得说（quiet）：不出声，也不去动那张卡（没有「悄悄改卡」：改了就得在最新的位置让他看到）
    model(fake_llm, lambda sig, p: {"exit": "quiet", "weight": "none", "reason": "只是到了下一站", "topic": "包裹物流", "seen": "购物：包裹到达本市分拣中心",
                                    "same_as": iid})
    order(phone, "包裹到达本市分拣中心", 2)
    [r] = await run(phone)
    assert r["outcome"] == "quiet" and row()["seen"] == "购物：你的包裹运输中" and main_count(phone) == n_msg and row()["message_id"] == mid
    # Q：要紧的新情况（已签收）→ 卡换成最新的、升成要紧的、挪到最新并通知一次；原处不留东西
    model(fake_llm, lambda sig, p: parcel(same_as=iid, weight="urgent", seen="购物：你的包裹已签收"))
    order(phone, "你的包裹已签收", 4)
    [r] = await run(phone)
    assert r["outcome"] == "updated" and r["notified"] and row()["seen"] == "购物：你的包裹已签收"
    assert main_count(phone) == n_msg and row()["message_id"] != mid and not has(mid) and row()["timely"] and len(cards(phone)) == 1
    new_item = phone.presentations.get(row()["presentation_id"])["data"]["items"][0]
    assert new_item["status"] == "new" and new_item["seen"] == "购物：你的包裹已签收"
    # R：跟进结束、卡算了结之后，状态又变且值得说 → 当新的一件事照常出，不被「提过」压掉
    phone.tasks.update(job, enabled=False)
    [p] = [x for x in phone.proactive.priors("event") if x["id"] == iid]
    assert (p["code"], p["state"]) == ("given", "closed")
    model(fake_llm, lambda sig, p: parcel(same_as=iid, weight="urgent", seen="购物：包裹被退回"))
    order(phone, "包裹被退回", 6)
    [r] = await run(phone, wait=0)
    assert r["outcome"] == "enqueued" and json.loads(works(phone)[-1]["brief"])["again"]["of"] == iid


async def test_followed_job_without_card_important_change_goes_out(phone, fake_llm):
    job = phone.tasks.create("包裹物流", "看看包裹到哪了", "daily@09:00", created_by="assistant", done_when="签收")["job_id"]
    seen = model(fake_llm, lambda sig, p: parcel(same_as=job))
    order(phone, "你的包裹运输中", 11)
    [r] = await run(phone, wait=0)
    assert f"[{job}] 在跟｜包裹物流" in seen["judge"][-1]
    assert r["outcome"] == "updated" and r["card_id"] == job and len(works(phone)) == 0  # 在跟着、没有可改的卡、不要紧：只记一笔
    model(fake_llm, lambda sig, p: parcel(same_as=job, weight="urgent", seen="购物：你的包裹已签收"))
    order(phone, "你的包裹已签收", 12)
    [r] = await run(phone, wait=0)
    assert r["outcome"] == "enqueued" and len(works(phone)) == 1  # 要紧的：照常出，不因为「已经在跟」只记一笔
    assert phone.proactive._update_prior({"trigger_id": "x", "title": ""}, None, {"card": "", "code": "following", "id": job}, {}, "one_step",
                                                  "useful", "", True) is None  # 对着在跟的事要问他一句（不是又一次状态变化）：也当新的一件事出，不只记一笔


# ---------- 对照表 T：新到的几句和之前的话分开给判断 ----------
async def test_new_lines_and_earlier_context_are_separated(phone, fake_llm):
    seen = model(fake_llm, lambda sig, p: {"exit": "quiet", "weight": "none", "reason": "在问到哪了", "topic": "闲聊"})
    t = time.time()
    iso = lambda x: time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime(x))  # noqa: E731
    msgs = [{"sender": WHO, "text": "是不是该订水了", "timestamp_local": iso(t - 600)}, {"sender": WHO, "text": "到哪了", "timestamp_local": iso(t - 5)}]
    await publish(phone, say("到哪了", messages=msgs))  # 通知里带着同一会话的上一句
    await publish(phone, say("快到了说一声", messages=[*msgs, {"sender": WHO, "text": "快到了说一声", "timestamp_local": iso(t)}]))
    [trg] = phone.db.all("SELECT * FROM proactive_triggers WHERE status='queued' AND work_id IS NULL")
    new, before = split_lines(trg["detail"], json.loads(trg["payload"])["count"])
    assert new == [f"{WHO}：快到了说一声", f"{WHO}：到哪了"] and before == [f"{WHO}：是不是该订水了"]  # 后到的一句排进「新到的」，不落到前文后面
    await run(phone)
    sig = signal_of_text(seen["judge"][-1])
    assert f"新到的：\n- {WHO}：快到了说一声\n- {WHO}：到哪了\n同一会话之前的话（已经看过，只用来理解新到的）：\n- {WHO}：是不是该订水了" in sig
    assert "标着「之前的话」的已经看过" in seen["judge"][-1]
    # 没有前文的照旧，不多一段空标题
    await publish(phone, say("晚上吃啥"))
    await run(phone)
    assert "新到的：" not in signal_of_text(seen["judge"][-1]) and f"- {WHO}：晚上吃啥" in signal_of_text(seen["judge"][-1])


def signal_of_text(prompt: str) -> str:
    return prompt.split("信号（")[-1].split("来路（")[0]


# ---------- 用现成的重放（dedup=true、dry_run）看同一条事件会怎么判 ----------
async def test_replay_with_dedup_and_dry_run_reports_the_decision(phone, fake_llm):
    old = await first_card(phone, fake_llm)
    settle(phone, old["item_id"])
    tr = phone.proactive
    await publish(phone, say("再订一桶吧"))
    [t] = phone.db.all("SELECT * FROM proactive_triggers WHERE status='queued' AND work_id IS NULL")
    n = (len(cards(phone)), len(works(phone)), phone.db.one("SELECT COUNT(*) AS n FROM proactive_log")["n"])
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"]))
    out = await tr.replay(tr.replay_source(trigger_id=t["trigger_id"]), dry_run=True, dedup=True)
    assert out["outcome"] == "worth" and not out.get("ask") and out["brief"]["again"]["of"] == old["item_id"] and "办成了" in out["brief"]["again"]["last"]
    # 重放出来的是测试：真实办过的那一件它看得到（test=True 看全部），只判不落任何记录
    assert n == (len(cards(phone)), len(works(phone)), phone.db.one("SELECT COUNT(*) AS n FROM proactive_log")["n"])
    # 不带 dedup 的重放：不看之前办过的，照常出
    model(fake_llm, lambda sig, p: water(same_as=old["item_id"]))
    out = await tr.replay(tr.replay_source(trigger_id=t["trigger_id"]), dry_run=True)
    assert out["outcome"] == "worth" and "again" not in out["brief"]


# ---------- 发哪一张（不经模型）----------
def test_repeat_table_defaults(phone):
    tr = phone.proactive
    states = {"done": "closed", "not_done": "closed", "asked": "open", "unseen": "unseen", "declined": "declined", "removed": "gone"}
    prior = lambda code, **kw: {"id": "pci_x", "work": "", "card": "pci_x", "job": "", "at": time.time(), "topic": "订桶装水", "fp": "f", "exit": "one_step",  # noqa: E731
                                "code": code, "state": states[code], "seen": "", "ask": False, "of": "", **kw}
    # 还开着 / 问过他、卡已不在对话里：改那张（挪到 / 重新发到最新）；办成了、没办成（含他中途停下）、查过没提、点过「先不用」：另出一张
    want = {"done": "pass", "not_done": "pass", "asked": "update", "unseen": "pass", "declined": "pass", "removed": "update"}
    for code, act in want.items():
        assert all(tr._repeat(prior(code), e) == act for e in ("one_step", "suggest", "done")), code
    assert tr._repeat(prior("asked", exit="done"), "one_step") == "pass"  # 那张是做完的结果：这次要他点头的另出一张
    # 模型点了名的那件事有好几条记录：取还开着的那条；没点名、点的对不上就是新的一件事（不按主题名 / 指纹替它认）
    a, b = prior("done", id="pci_a", card="pci_a", at=1.0), prior("asked", id="pci_b", card="pci_b", at=2.0)
    c = prior("done", id="pci_c", card="pci_c", topic="周六看电影", fp="g", at=3.0)
    assert tr._prior_of([c, b, a], "pci_a", "zz", "别的名字", [])["id"] == "pci_b"
    assert tr._prior_of([c, b, a], "pci_c", "f", "订桶装水", []) is c
    assert tr._prior_of([c, a], "", "f", "订桶装水", []) is None and tr._prior_of([c, a], "pci_nope", "f", "订桶装水", []) is None
