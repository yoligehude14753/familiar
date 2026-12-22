# 主动链路（docs/design/proactive.md「主动判断与出口（0.3.9.8…）」）端到端：手机通知走真上报路径 device.data.publish → 事件入口归一入库（event.in）
# → kind=event 触发 → steps/proactive_judge 一步判（exit=one_step）→ 工作单只读核实（steps/proactive_offer_research）+ steps/proactive_offer
# → proactive.offer.ready → 出口（proactive_exits）：节制 → 主聊天一张 proactive_card（差一步的：确认 + 不要）→ 反馈（D3）。
# 假模型、注入时钟（at）、重放 / 「立即运行」。T2 第一步：「注入一条 LL 的微信通知 → 产生主动出口卡」，全程不下单、不对外发送。
from __future__ import annotations

import asyncio
import json
import time
from datetime import timedelta

import pytest
from conftest import chat_rows, finish, prompt_of, schema_names, step_of, tool_call
from test_proactive_pipeline import _companion_defaults, _restore_design_state, at, policy  # noqa: F401

from pam.initiative import proactive_settings as ps
from pam.entry.rpc import Rpc

LL = "家里水快喝完了，是不是要买水了"


class Conn:
    node_ids = {"phone-1"}


def notif(text=LL, who="LL", posted=None, **kw):
    t = posted or time.time()
    iso = time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime(t))
    return {"key": f"0|com.tencent.mm|{who}", "package": "com.tencent.mm", "app_name": "微信", "title": who, "text": text, "conversation": who,
            "is_group": False, "messages": [{"sender": who, "text": text, "timestamp_local": iso}], "category": "msg", "ongoing": False,
            "posted_at": iso, "actions": [], "can_reply": True, **kw}


async def publish(app, *items):
    return await Rpc(app, background=lambda c: None).call("device.data.publish", {"device_id": "phone-1", "source": "notifications", "items": list(items)}, Conn())


def signal_of(m) -> str:
    """judge 提示里「信号（…）：」之后那段（触发正文 + 来源）。"""
    return prompt_of(m).split("信号（")[-1]


def chain(seen: dict, worth=True, research="上次买水的店、规格、间隔"):
    def r(m, role, tools):
        st = step_of(m)
        seen.setdefault("steps", []).append(st)
        if st == "proactive/judge":
            if not signal_of(m).startswith("新消息 / 新事件）"):  # 别的类（比如「这周不买」记成的新背景）：不在这条链路里
                seen.setdefault("other", []).append(prompt_of(m))
                return finish(exit="quiet", reason="不是事件", topic="其他", claim_ids=[])
            seen.setdefault("event", []).append(prompt_of(m))
            if not worth:
                return finish(exit="quiet", reason="寒暄", topic="闲聊")
            movie = "看电影" in signal_of(m)
            return finish(exit="one_step", reason="LL 约他周六看电影" if movie else "LL 在问要不要买水", topic="周六看电影" if movie else "买桶装水",
                          seen="LL 约你周六看电影" if movie else f"LL：{LL}", standing="open", when="",
                          plan="LL 约你周六看电影，要我看看场次吗？" if movie else f"LL 在微信里说{LL}。要我在美团下单吗？",
                          button="帮我看场次" if movie else "好，帮我下单", no="不用了" if movie else "这周不买",
                          do="" if movie else "在美团找上次买的桶装水，下单到支付前停下等他确认", research="" if movie else research, claim_ids=[])
        if st == "proactive_work/offer":
            seen["offer"] = prompt_of(m)
            return finish(text="LL 在微信里说家里水快喝完了。上次 11 月 1 日在美团「清泉送水」买的 19L 桶装水，19 点前下单当天到。要我下单吗？",
                          yes="好，帮我下单", no="这周不买", do="在美团「清泉送水」下单 19L 桶装水一桶，到支付前停下等他确认")
        if st:
            return finish(outcome="no_change", reason="查过")
        if "开口问他之前的只读核实" in json.dumps(m, ensure_ascii=False):
            seen["research"] = True
            seen["research_task"] = next(x["content"] for x in chat_rows(m) if x["role"] == "user")
            seen["research_system"], seen["research_tools"] = prompt_of(m), schema_names(tools or [])
            return "上次 11 月 1 日在美团「清泉送水」买的 19L 桶装水；店铺写 19 点前下单当天达。"
        return "好的，这周先不买，记下了。"
    return r


@pytest.fixture
def phone(app, monkeypatch):
    app.modules.set("phone", True)
    # 通知是从配对的安卓手机来的；没配对手机的实例不下发 phone.use（phone_use.phone_paired），所以这里摆一台配对过、此刻不在线的
    paired, real = {"node_id": "phone-1", "display_name": "Phone", "platform": "android", "online": False, "last_seen_at": None, "commands": []}, app.nodes.list
    monkeypatch.setattr(app.nodes, "list", lambda: real() + [paired])
    policy(app, "[triggers]\nevent_debounce_seconds = 3600\ndebounce_seconds = 3600\n[quiet_hours]\nlearn = false\n")  # 测试里手动「立即运行」
    at(app, monkeypatch, 15)
    return app


def cards(app):
    """出口条目（proactive_exits 表），旧的在前。"""
    return app.db.all("SELECT * FROM proactive_exits ORDER BY created_at, rowid")


async def test_ll_wechat_notification_becomes_one_step_card(phone, fake_llm):
    app, seen = phone, {}
    fake_llm.responder = chain(seen)
    await publish(app, notif())
    ob = app.db.one("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source='android.notifications'")
    assert ob["text"] == f"通知 微信 · LL：{LL}" and ob["event_class"] == "message"
    t = app.db.one("SELECT * FROM proactive_triggers WHERE kind='event'")
    assert t and t["status"] == "queued" and t["origin"] == "event:com.tencent.mm:LL"
    r = await app.proactive.run_now(wait=20)
    assert r["results"][0]["outcome"] == "enqueued" and r["results"][0]["exit"] == "one_step"
    assert "LL：" + LL in seen["event"][0] and seen.get("research") and "清泉送水" in seen["offer"]
    # 核实（T2「买水」实测）：用只读短提示，不是「后台做一份成果文件」那份；要查的在手机 App 里就用 phone.use，这一步的工具里真有它
    task = seen["research_task"]
    assert "phone.use" in task and "只读" in task and "未确认" in task and "上次买水的店、规格、间隔" in task and "LL：" + LL in task
    assert "建议的文件格式" not in task and "能直接拿来看、拿来用的成果" not in task
    assert "phone.use.run" in seen["research_tools"] and "phone.use" in seen["research_system"]  # schema_names 按 action 展开
    assert not any(n.startswith(("artifact", "message", "exec", "file.write")) for n in seen["research_tools"]), seen["research_tools"]
    from pam.tools.subagent.subagents import allow_of, session_allow

    sess = json.loads(app.db.one("SELECT context FROM sessions WHERE kind='task' AND title LIKE '主动核实：%'")["context"])
    assert sess["agent_type"] == "researcher" and session_allow(sess) == (allow_of("researcher") - {"skill_install"}) | {"phone.use"}  # 主动核实不给装技能（bg-auth T-043）
    assert "phone.use" not in allow_of("researcher")  # 别处派的 researcher 照旧读不了手机
    [c] = cards(app)
    assert c["exit"] == "one_step" and c["status"] == "new" and not c["held_reason"] and "支付前停下" in c["do"]
    it = app.proactive_exits.get(c["item_id"])
    assert it["button"] == {"label": "好，帮我下单", "action": "confirm"} and it["dismiss"] == {"label": "这周不买"}
    assert "要我下单吗" in it["did"] and it["topic"] == "买桶装水"
    msg = app.db.one("SELECT * FROM messages WHERE message_id=?", (c["message_id"],))
    assert msg["session_id"] == app.session_store.main_session_id() and "要我下单吗" in msg["content"]
    meta = json.loads(msg["meta"])
    assert meta["source"] == "proactive" and meta["category"] == "proactive_card" and meta["item_ids"] == [c["item_id"]]
    card = app.presentations.get(c["presentation_id"])
    assert card["kind"] == "proactive_card" and card["message_id"] == msg["message_id"]
    assert [x["item_id"] for x in card["data"]["items"]] == [c["item_id"]] and card["data"]["items"][0]["button"]["action"] == "confirm"
    # 停在差一步：没有任何审批请求（对外动作要等他点「好」之后在前台走审批）
    assert not app.db.one("SELECT 1 AS x FROM sqlite_master WHERE name='approvals'") or not app.db.one("SELECT 1 AS x FROM approvals LIMIT 1")
    assert app.db.one("SELECT outcome FROM proactive_log WHERE item_key=?", (f"msg:card:{c['item_id']}",))["outcome"] == "delivered"


async def test_system_ui_and_backfill_do_not_trigger_but_replay_does(phone, fake_llm):
    app, seen = phone, {}
    fake_llm.responder = chain(seen, worth=False)
    await publish(app, {"key": "0|com.android.systemui|1", "package": "com.android.systemui", "app_name": "系统界面", "title": "", "text": "", "messages": [],
                        "ongoing": False, "posted_at": "2026-11-11T01:09:00+08:00"},
                  notif(text="三小时前的旧消息", posted=time.time() - 3 * 3600))
    assert [r["text"] for r in app.db.all("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id")] == ["通知 微信 · LL：三小时前的旧消息"]
    assert not app.db.one("SELECT 1 AS x FROM proactive_triggers WHERE kind='event'")  # 回填的旧通知不触发
    oid = app.db.one("SELECT id FROM observations")["id"]
    app.inbox.replay(oid)  # 重放：当成刚到的事件
    r = await app.proactive.run_now()
    assert [x["outcome"] for x in r["results"]] == ["quiet"] and seen["event"]
    app.inbox.replay(oid)  # 再重放一次：另起一条触发，照样判
    r = await app.proactive.run_now()
    assert len(seen["event"]) == 2
    assert not cards(app)


async def test_other_app_notice_reaches_the_judge_contentless_does_not(phone, fake_llm):
    """T-13：不是聊天、也不带「订单 / 快递」字样的 App 通知（银行、医院、学校）照样进判断；看不出内容的「你收到了一条消息」不进。"""
    app, seen = phone, {}
    fake_llm.responder = chain(seen, worth=False)
    bank = {"key": "0|com.example.bank|1", "package": "com.example.bank", "app_name": "示例银行", "title": "还款提醒", "text": "本期账单 3200 元，11-20 到期",
            "messages": [], "ongoing": False, "posted_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "actions": [], "can_reply": False}
    hidden = {**notif(), "key": "0|com.tencent.mm|x", "title": "微信", "conversation": "", "messages": [], "text": "你收到了一条消息", "category": ""}
    await publish(app, bank, hidden)
    rows = app.db.all("SELECT payload FROM proactive_triggers WHERE kind='event'")
    assert [json.loads(r["payload"])["cls"] for r in rows] == ["notice"]
    r = await app.proactive.run_now()
    assert [x["outcome"] for x in r["results"]] == ["quiet"] and "本期账单 3200 元" in seen["event"][0]
    ps.update(app, {"sources": [{"key": "message", "enabled": False}]})  # 没有单独的开关：跟「别人发来的消息」一起关
    assert "关着" in app.proactive._pre_quiet({"kind": "event", "payload": json.dumps({"cls": "notice"})})


async def test_same_conversation_messages_merge_into_one_trigger(phone, fake_llm):
    app = phone
    await publish(app, notif(text="在吗"))
    await publish(app, notif(text=LL, key="0|com.tencent.mm|LL2"))
    [t] = app.db.all("SELECT * FROM proactive_triggers WHERE kind='event'")
    assert t["detail"].splitlines()[0] == f"- LL：{LL}" and json.loads(t["payload"])["count"] == 2


async def test_earlier_lines_reach_the_judge(phone, fake_llm):
    # T3：通知里带着前文（朋友约 21 号去杭州，他回「行」）→ 判断这一步看得到前文，不是只看到「我：行」
    app, seen = phone, {}
    fake_llm.responder = chain(seen, worth=False)
    inv = "11月21号周五下午来杭州吧，22号中午一起吃饭，晚上回"
    await publish(app, notif(text="行", who="小林", messages=[{"sender": "小林", "text": inv}, {"sender": "我", "text": "行"}]))
    t = app.db.one("SELECT * FROM proactive_triggers WHERE kind='event'")
    assert t["detail"].splitlines() == ["- 我：行", f"- 小林：{inv}"]
    await app.proactive.run_now()
    assert f"小林：{inv}" in seen["event"][0]


async def _boundary(app) -> dict:
    for _ in range(100):  # 记忆是后台任务写的
        if b := app.db.one("SELECT * FROM memory_claims WHERE kind='boundary'"):
            return b
        await asyncio.sleep(0.05)
    raise AssertionError("没记下 boundary")


async def test_not_now_only_closes_that_card_same_thing_is_judged_again(phone, fake_llm, monkeypatch):
    # 点「这周不买」只收起这一张（用户 11-13）：不记成说过不要、不记记忆；LL 再发同一句照常交给判断；LL 发别的事照常
    from pam.initiative import proactive_dont

    app, seen = phone, {}
    fake_llm.responder = chain(seen, research="")
    await publish(app, notif())
    await app.proactive.run_now(wait=20)
    [c] = cards(app)
    out = await app.proactive_exits.act(c["item_id"], "no")
    assert out["item"]["status"] == "declined"
    await asyncio.sleep(0.1)
    assert proactive_dont.active(app.db) == [] and app.db.one("SELECT 1 FROM memory_claims WHERE kind='boundary'") is None
    n_event = len(seen["event"])
    at(app, monkeypatch, 15, day=1)
    await publish(app, notif(posted=time.time() + 3600, key="0|com.tencent.mm|LL3"))  # 隔了一阵再说同一句
    r = await app.proactive.run_now(wait=20)
    ev = [x for x in r["results"] if x["kind"] == "event"]
    assert len(seen["event"]) == n_event + 1 and [x["outcome"] for x in ev] == ["enqueued"]  # 没有在判断前被拦掉
    await publish(app, notif(text="周六一起去看电影吗", posted=time.time() + 3700, key="0|com.tencent.mm|LL4"))
    r = await app.proactive.run_now(wait=20)
    assert [x["outcome"] for x in r["results"] if x["kind"] == "event"] == ["enqueued"]
    last = cards(app)[-1]
    assert last["topic"] == "周六看电影" and last["exit"] == "one_step" and last["status"] == "new"


@pytest.mark.parametrize("said, tool, status, action", [("下", "card_accept", "acted", "accepted"), ("这周不买", "card_decline", "declined", "declined")])
async def test_reply_in_chat_counts_as_button(phone, fake_llm, said, tool, status, action):
    # 没点按钮、在主聊天紧跟着回一句：是同意还是拒绝由主模型判断、调 proactivity.card_accept / card_decline（程序不认字）。
    # 「下」= 确认（带着要做的事交给前台）；「这周不买」= 不要（他亲口说的：原话记进记忆给判断看，程序不拦）
    app, seen = phone, {}
    fake_llm.responder = chain(seen, research="")
    acted = []
    app.bus.observe(lambda e: e["event"] == "proactive.offer.acted" and acted.append(e["payload"]))
    await publish(app, notif())
    await app.proactive.run_now(wait=20)
    [c] = cards(app)
    fake_llm.push(tool_call("proactivity", action=tool, item_id=c["item_id"], reason=said), "好的。")
    await app.agent.run_turn(said, session_id=app.session_store.main_session_id())
    c = app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (c["item_id"],))
    assert c["status"] == status and c["said"] == said
    assert acted and acted[0]["action"] == action and acted[0]["item_id"] == c["item_id"]
    if action == "accepted":
        assert "支付前停下" in acted[0]["do"]
    else:
        b = await _boundary(app)
        assert b["quote"] == "这周不买" and "近期不要再提" not in b["text"]
        from pam.initiative import proactive_dont

        assert proactive_dont.active(app.db) == []
        # 记一笔后台还要重建检索索引（起子进程）：它登记在 jobs.bg，关停时收得掉，不是没人管的裸任务（xdist 并发下挂死的根因之一，见 test_heavy_teardown）
        from pam.jobs import bg

        assert await asyncio.wait_for(app.job_manager.stop_all(5), 15) == [] and not bg.pending("proactive_exits.decline_note")


async def test_card_goes_into_chat_in_quiet_hours(phone, fake_llm, monkeypatch):
    """安静时段只管往外的通知（用户 11-12）：卡照常进对话，他打开就能看到；不存着等时段结束。"""
    app, seen = phone, {}
    fake_llm.responder = chain(seen, research="")
    at(app, monkeypatch, 23, 30)
    await publish(app, notif())
    await app.proactive.run_now(wait=20)
    [c] = cards(app)
    assert ps.quiet_window() == (23 * 60, 8 * 60) and ps.in_quiet(ps.now_local(app))
    assert c["presentation_id"] and c["message_id"] and not c["held_reason"]
    assert app.presentations.get(c["presentation_id"])["kind"] == "proactive_card"
    at(app, monkeypatch, 8, 5, day=1)
    assert (await app.proactive.run_now())["cards_flushed"] == 0  # 没有存着的


def _user_msgs(app, hours: list[int], days: int = 10) -> None:
    sid, base = app.session_store.main_session_id(), ps.now_local(app).replace(minute=10, second=0, microsecond=0)
    with app.db.write() as c:
        for d in range(1, days + 1):
            for h in hours:
                t = (base - timedelta(days=d)).replace(hour=h).timestamp()
                c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                          (f"m{d}_{h}", sid, "user", "hi", "{}", t))


async def test_quiet_hours_one_source_settings_and_gate_agree_without_settings_first(app, monkeypatch):
    # 0.3.9.3 A5：设置页写 05:00–10:00（按作息学的），Core 却按 23:00–08:00 压——拦截在没人打开设置页的进程里读不到学到的时段
    policy(app, "[quiet_hours]\nlearn = true\n")
    _user_msgs(app, [h for h in range(24) if not 5 <= h < 10])
    ps._learned.clear()  # 新进程：还没有谁算过
    at(app, monkeypatch, 6)
    six = ps.now_local(app)  # 先问是不是安静时段，不先打开设置页
    assert ps.in_quiet(six) and ps.quiet_end_after(six).hour == 10
    s = ps.settings(app)
    assert s["quiet_hours"]["start"] == "05:00" and s["quiet_hours"]["end"] == "10:00" and s["quiet_hours"]["learned"]
    assert not ps.in_quiet(at(app, monkeypatch, 23, 30))  # 23:30 不在学到的时段里
    # 用户在设置里改了起止：两边同时换成他选的
    ps.update(app, {"quiet_hours": {"start": "22:00", "end": "07:00"}})
    s = ps.settings(app)
    assert (s["quiet_hours"]["start"], s["quiet_hours"]["end"], s["quiet_hours"]["learned"]) == ("22:00", "07:00", False)
    late = ps.now_local(app)
    assert ps.in_quiet(late) and ps.quiet_end_after(late).hour == 7


async def test_failed_offer_work_does_not_block_same_topic(phone, fake_llm):
    # 0.3.9.4 临时 Core 实测：判完值得、做提议时上游断了 → 工作单 failed；LL 再说一句，同一件事照样能提
    app, seen = phone, {}
    fake_llm.responder = chain(seen, research="")
    await publish(app, notif())
    await app.proactive.run_now(wait=20)
    w = app.db.one("SELECT work_id FROM proactive_work")
    with app.db.write() as c:
        c.execute("UPDATE proactive_work SET status='failed', error='relay 连不上' WHERE work_id=?", (w["work_id"],))
        c.execute("DELETE FROM proactive_exits WHERE work_id=?", (w["work_id"],))  # 没做成就没有出口卡
    await publish(app, notif(text="水真的没了，今天能买吗", key="0|com.tencent.mm|LL5"))
    r = await app.proactive.run_now(wait=20)
    assert [x["outcome"] for x in r["results"] if x["kind"] == "event"] == ["enqueued"]
    prior = next(p for p in app.proactive.priors("event") if p["work"] == w["work_id"])
    assert prior["code"] == "failed" and prior["state"] == "void"
    assert prior["topic"] in seen["event"][-1] and prior["id"] in seen["event"][-1]


async def test_held_card_goes_out_when_he_resumes(phone, fake_llm, monkeypatch):
    # 暂停着的时候做完的卡先存着；他在设置里取消暂停 → 立刻发，不等下一次判断
    app, seen = phone, {}
    fake_llm.responder = chain(seen, research="")
    await publish(app, notif())
    await app.proactive.run_now(wait=20)
    c = cards(app)[0]
    with app.db.write() as cx:  # 当成暂停时做完、还没发的
        cx.execute("UPDATE proactive_exits SET presentation_id=NULL, message_id=NULL, delivered_at=NULL, held_reason='暂停中' WHERE item_id=?", (c["item_id"],))
    ps.update(app, {"quiet_hours": {"enabled": False}})
    c = cards(app)[0]
    assert c["message_id"] and c["presentation_id"] and not c["held_reason"]


async def test_work_failed_on_model_timeout_leaves_a_visible_retry_card(phone, fake_llm):
    """11-15 sunny 第二轮：主动工作单因模型超时失败，用户完全不知道漏了一条消息。现在主聊天留一条「没处理成」带「重试」；
    点重试把原事件再送进主动链路（模型好了就照常出卡）；同一条不重复出。"""
    from pam.model.llm import LLMError

    app, seen = phone, {}
    good = chain(seen)
    state = {"down": True}

    def r(m, role, tools):
        if step_of(m) != "proactive/judge" and state["down"]:
            raise LLMError("所有模型/provider 均失败：TimeoutError")
        return good(m, role, tools)

    fake_llm.responder = r
    await publish(app, notif())
    res = await app.proactive.run_now(wait=20)
    assert res["results"][0]["outcome"] == "enqueued"
    await app.proactive_work.wait_idle()
    w = app.db.one("SELECT * FROM proactive_work ORDER BY created_at DESC LIMIT 1")
    assert w["status"] == "failed" and "LLMError" in w["error"]
    miss = app.db.all("SELECT * FROM proactive_exits WHERE kind='work_failed'")
    assert len(miss) == 1 and miss[0]["exit"] == "notice" and miss[0]["button_action"] == "retry" and miss[0]["status"] == "new"
    text = app.proactive_exits.text_of(miss[0]["item_id"])
    assert "没处理成" in text and miss[0]["button_label"] == "重试" and not any(w in text for w in ("Core", "中继", "同步", "token", "LLMError", "provider"))
    # 同一条再失败：不重复出卡
    assert app.proactive_exits.missed(w["work_id"], True) is None and len(app.db.all("SELECT 1 FROM proactive_exits WHERE kind='work_failed'")) == 1
    # 不是模型的问题（取消、文件打不开…）不说
    assert app.proactive_exits.missed(w["work_id"], False) is None
    # 模型恢复后点「重试」：原事件重新判一次，办成了照常出差一步的卡；这张「没处理成」收成已处理
    state["down"] = False
    before = len(cards(app))
    out = await app.proactive_exits.act(miss[0]["item_id"], "retry")
    assert out["item"]["status"] == "acted"
    for _ in range(100):
        await asyncio.sleep(0.1)
        if len(cards(app)) > before:
            break
    assert [c["exit"] for c in cards(app) if c["kind"] != "work_failed"], "重试后出了正常的卡"


async def test_one_step_decision_is_not_a_confirmation_draft(phone, fake_llm):
    """C1 的真实响应形状：前三项合法，后续字段名已损坏。工作单从原始信号起草，不能从坏键猜动作。"""
    seen = []
    def respond(m, role, tools):
        step = step_of(m)
        seen.append(step)
        if step == "proactive/judge":
            return finish(exit="one_step", topic="周五签字", reason="签字需要备齐资料", **{"button我": "发给对方", "do我": "直接发送"})
        assert step == "proactive_work/offer"
        assert "带两份纸质材料" in prompt_of(m) and "周五签字" in prompt_of(m)
        assert "直接发送" not in prompt_of(m)
        return finish(text="周五签字需要两份纸质材料。要我列清单吗？", yes="列出清单", do="列出周五签字要带的两份纸质材料")

    fake_llm.responder = respond
    await publish(phone, notif(text="周五签字，带两份纸质材料"))
    [result] = (await phone.proactive.run_now(wait=20))["results"]
    assert result["outcome"] == "enqueued" and seen == ["proactive/judge", "proactive_work/offer"]
    [card] = cards(phone)
    assert card["exit"] == "one_step" and card["button_action"] == "confirm" and card["status"] == "new"
    assert card["button_label"] == "列出清单" and card["do"] == "列出周五签字要带的两份纸质材料"
    assert json.loads(card["action_snapshot"])["instruction"] == card["do"]
    assert phone.proactive.get_work(result["work_id"])["message_id"] == card["message_id"]
    assert phone.presentations.get(card["presentation_id"])["message_id"] == card["message_id"]
    assert phone.db.one("SELECT message_id FROM messages WHERE message_id=?", (card["message_id"],))
    assert not phone.db.one("SELECT 1 FROM proactive_action_attempts")


@pytest.mark.parametrize("empty", ["text", "yes", "do"])
async def test_invalid_confirmation_is_failed_without_borrowing_draft_fields(phone, fake_llm, empty):
    def respond(m, role, tools):
        if step_of(m) == "proactive/judge":
            return finish(exit="one_step", reason="需要他确认", topic="约会", say="要查时间吗？", button="查时间", do="")
        return finish(**{"text": "需要我核实吗？", "yes": "查看时间", "do": "查看日历", empty: "   "})
    fake_llm.responder = respond
    await publish(phone, notif(text="周六有时间吗？"))
    [result] = (await phone.proactive.run_now(wait=20))["results"]
    work = phone.proactive.get_work(result["work_id"])
    assert work["status"] == "failed" and work["reason_code"] == "invalid_offer"
    assert not cards(phone) and not work["message_id"]
    assert not phone.db.one("SELECT 1 FROM proactive_log WHERE outcome IN ('quiet','delivered','work_done')")


async def test_suggestion_receipt_follows_actual_delivery(phone, fake_llm, monkeypatch):
    at(phone, monkeypatch, 23, 30)
    fake_llm.responder = lambda *_: finish(exit="suggest", topic="聚会邀约", reason="对方还没定", say="有空可以去聚会。", weight="interesting")
    await publish(phone, notif(text="周六有空可以来聚会"))
    [result] = (await phone.proactive.run_now(wait=20))["results"]
    [c] = cards(phone)
    assert result["outcome"] == "held" and result["reason"] == c["held_reason"]
    assert phone.proactive._prior(None, c)["code"] == "held"
    assert not c["message_id"] and not phone.db.one("SELECT 1 FROM proactive_log WHERE outcome IN ('suggested','delivered')")
    at(phone, monkeypatch, 10, day=1)
    phone.proactive_exits.flush()
    [c] = cards(phone)
    assert phone.proactive._prior(None, c)["code"] == "asked"
    assert phone.proactive_exits.receipt(c["item_id"])["message_id"] == c["message_id"]
    assert phone.db.all("SELECT message_id FROM proactive_log WHERE outcome='delivered'") == [{"message_id": c["message_id"]}]


async def test_missing_suggestion_text_does_not_publish_empty_card(phone, fake_llm):
    fake_llm.responder = lambda *_: finish(exit="suggest", topic="聚会邀约", reason="有人邀请", **{"say ": "坏键"})
    await publish(phone, notif(text="周六有空可以来聚会"))
    [result] = (await phone.proactive.run_now(wait=20))["results"]
    assert result["outcome"] == "failed" and not cards(phone)
    assert phone.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (result["trigger_id"],))["status"] == "failed"


async def test_prepared_offer_without_a_message_is_not_a_past_delivery(phone, fake_llm, monkeypatch):
    fake_llm.responder = chain({}, research="")
    monkeypatch.setattr(phone.proactive_exits, "_from_offer", lambda payload: None)
    await publish(phone, notif())
    [result] = (await phone.proactive.run_now(wait=20))["results"]
    [prior] = [p for p in phone.proactive.priors("event") if p["work"] == result["work_id"]]
    assert prior["code"] == "unseen"
    assert not phone.db.one("SELECT 1 FROM proactive_log WHERE outcome='delivered'")
