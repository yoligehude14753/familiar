# 主动性设计 2026-11-11 §3–§5 的端到端：MVP 测试样例 T1 / T2 / T3 / T4 / T6 各一条事件，走真上报路径（device.data.publish → inbox → event.in）
# 或相册观察 → 触发 → judge → 出口（做完的 / 差一步的 / 建议 / 通知）→ 主聊天 proactive_card。假模型、注入时钟（at）、inbox.replay。
# 每条断言出口类型和克制规则：证据分级、只推一步、同一件事只出一次、拒绝覆盖范围、他没定的不接、节制只挡通知、自建跟进有结束条件且能撤销。
from __future__ import annotations
from card_click import click, retry_click  # noqa: F401

import asyncio
import json
import time
from datetime import date, timedelta

import pytest
from conftest import chat_rows, finish, prompt_of, step_of, tool_call
from test_proactive_pipeline import _companion_defaults, _restore_design_state, at, policy  # noqa: F401

from pam.initiative import proactive_work as pw
from pam.tasking import tasks as tk
from pam.entry.rpc import Rpc

LL = "家里水快喝完了，是不是要买水了"
TRIP_DAY = (date.today() + timedelta(days=10)).isoformat()


class Conn:
    node_ids = {"phone-1"}


def notif(text, who, package="com.tencent.mm", app_name="微信", context=(), **kw):
    t = time.time()
    iso = time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime(t))
    msgs = [{"sender": s, "text": x, "timestamp_local": iso} for s, x in context] + [{"sender": who, "text": text, "timestamp_local": iso}]
    chat = package == "com.tencent.mm" or package == "com.ss.android.lark"
    return {"key": f"0|{package}|{who}|{text[:6]}", "package": package, "app_name": app_name, "title": who, "text": text,
            "conversation": who if chat else "", "is_group": False, "messages": msgs if chat else [], "category": "msg" if chat else "",
            "ongoing": False, "posted_at": iso, "actions": [], "can_reply": chat, **kw}


async def publish(app, *items):
    return await Rpc(app, background=lambda c: None).call("device.data.publish", {"device_id": "phone-1", "source": "notifications", "items": list(items)}, Conn())


def judge_of(task: str) -> dict:
    """假 judge：按信号正文给出口；代码之后的硬改（拒过不提）由被测代码做，这里不替它做。"""
    if "猫抓板" in task:
        return dict(exit="done", reason="订单状态变了，跟到签收", topic="猫抓板快递", seen="拼多多：猫抓板已发货", plan="查猫抓板物流到哪了，跟到签收",
                    research="猫抓板这单的物流状态", standing="open")
    if "是不是要买水" in task:
        return dict(exit="one_step", reason="LL 在问要不要买水", topic="买桶装水", seen="LL 在微信问：是不是要买水了",
                    plan="LL 问要不要买水。要我在美团下单吗？", button="好，帮我下单", no="这周不买", do="在美团找上次买的桶装水，下单到支付前停下等他确认",
                    research="上次买水的店、规格、几点前下单当天到", standing="open", timely=True)
    if "杭州" in task:
        return dict(exit="one_step", reason="他答应了 21 号去杭州", topic="杭州之行", seen="朋友约你 21 号去杭州，你回了「行」", plan="要我看看去杭州的车票吗？",
                    button="帮我看票", no="不用了", do="在 12306 查去杭州的车次，选定后停在支付前", standing="agreed", when="11 月 21 日", until=TRIP_DAY,
                    goal="11 月 21 日杭州之行")
    if "苏州" in task:
        return dict(exit="quiet", reason="他回的是看情况，还没定", topic="苏州开会", standing="undecided", when="下周三")
    if "好评返现" in task:
        return dict(exit="one_step", reason="有几单好评返现能领", topic="好评返现", seen="拼多多：3 笔订单可领好评返现", plan="有 3 单能领好评返现，要我去写评价领吗？",
                    button="帮我领", no="不用了", do="在拼多多逐单写好评、按要求配图、把凭证发给商家，第一单提交前先给他看", research="哪几单能领、各返多少、要不要带图")
    if "相册" in task:
        return dict(exit="done", reason="同一地点连拍一批视频", topic="海边火舞短片", seen="相册多了 3 段海边视频", plan="剪成一条短片草稿，放进相册")
    if "外部信息" in task or "新材料" in task:
        return dict(exit="one_step", reason="材料刚到", topic="季度报表", seen="新到一份季度报表", plan="要我把季度报表整理成要点吗？", button="整理一下", do="整理季度报表")
    return dict(exit="quiet", reason="和他无关", topic="其他")


def responder(seen: dict):
    def r(m, role, tools):
        st = step_of(m)
        seen.setdefault("steps", []).append(st)
        if st == "proactive/judge":
            task = prompt_of(m)
            seen.setdefault("judge", []).append(task)
            sig = task.split("信号（", 1)[1].split("来路（", 1)[0]
            return finish(**(seen["album_judge"] if "相册" in sig and seen.get("album_judge") else judge_of(sig)))
        if st == "proactive_work/offer":
            body = prompt_of(m)
            if "海边短片" in body:
                return finish(text="要我把这批视频剪成短片吗？", yes="帮我剪片", do="把这批视频剪成一条短片")
            if "好评返现" in body:
                return finish(text="拼多多有 3 单好评返现能领，共 9 元（2 单要带图）。要我去写评价领吗？第一单提交前先给你看。", yes="帮我领", no="不用了",
                              do="拼多多 3 单好评返现：逐单写好评、按要求配图、凭证发给商家；第一单提交前停下给他看")
            if "杭州" in body:
                return finish(text="朋友约你 21 号周五下午去杭州、22 号晚上回，你回了「行」。要我看看去程和回程的车票吗？", yes="帮我看票", no="不用了",
                              do="在 12306 查 21 号下午去杭州、22 号晚上回的车次，选定后停在支付前")
            return finish(text="LL 在微信说家里水快喝完了。上次 11 月 1 日在美团「清泉送水」买的 20L 桶装水，19 点前下单当天到。要我下单吗？",
                          yes="好，帮我下单", no="这周不买", do="在美团「清泉送水」下单 20L 桶装水一桶，到支付前停下等他确认")
        if st == "proactive_work/make":
            if "猫抓板" in json.dumps(m, ensure_ascii=False):
                return finish(outcome="no_change", reason="还没签收，先跟着", follow={
                    "title": "跟进猫抓板快递", "prompt": "去拼多多看猫抓板这单的物流", "schedule_key": "interval@4h", "done_when": "物流显示已签收", "object_key": "猫抓板"})
            return finish(outcome="no_change", reason="查过")
        if st:
            return finish(outcome="no_change", reason="查过")
        text = json.dumps(m, ensure_ascii=False)
        if "只读核实" in text:
            seen.setdefault("checked", []).append(next(x["content"] for x in chat_rows(m) if x["role"] == "user"))
            if "猫抓板" in text:
                return "拼多多「猫抓板」一单：已发货，中通 7731…，预计后天到。"
            if "好评返现" in text:
                return "可领 3 单：猫抓板 3 元、收纳盒 3 元（要带图）、数据线 3 元（要带图）。"
            return "上次 11 月 1 日在美团「清泉送水」买的 20L 桶装水；店铺写 19 点前下单当天达。"
        return "好的，记下了。"
    return r


@pytest.fixture
def phone(app, monkeypatch, fake_llm):
    app.modules.set("phone", True)
    policy(app, "[triggers]\nevent_debounce_seconds = 3600\ndebounce_seconds = 3600\n[quiet_hours]\nlearn = false\n")  # 手动「立即运行」
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    at(app, monkeypatch, 15)
    app.proactive_work.attach()
    seen: dict = {}
    fake_llm.responder = responder(seen)
    app._seen = seen
    return app


def items(app, exit=None):
    q = "SELECT * FROM proactive_exits" + (" WHERE exit=?" if exit else "") + " ORDER BY created_at, rowid"
    return app.db.all(q, (exit,) if exit else ())


def card_msg(app, it: dict) -> dict:
    m = app.db.one("SELECT * FROM messages WHERE message_id=?", (it["message_id"],))
    assert m and m["session_id"] == app.session_store.main_session_id()
    meta = json.loads(m["meta"])
    assert meta["source"] == "proactive" and meta["category"] == "proactive_card" and it["item_id"] in meta["item_ids"]
    assert app.presentations.get(it["presentation_id"])["kind"] == "proactive_card"
    return m


def no_external_action(app) -> None:
    assert not app.db.one("SELECT 1 AS x FROM sqlite_master WHERE name='approvals'") or not app.db.one("SELECT 1 AS x FROM approvals LIMIT 1")


# ---------- T1 快递：做完的（跟住一单），不先问 ----------
async def test_t1_order_shipped_is_done_with_a_tracking_task_and_undo(phone, fake_llm):
    app = phone
    await publish(app, notif("您购买的猫抓板已发货，中通快递 7731…", "拼多多", package="com.xunmeng.pinduoduo", app_name="拼多多"))
    assert app.db.one("SELECT event_class FROM observations")["event_class"] == "order"
    r = await app.proactive.run_now(wait=20)
    assert [x["outcome"] for x in r["results"]] == ["enqueued"] and r["results"][0]["exit"] == "done"
    assert "proactive_work/offer" not in app._seen["steps"]  # 做完直接给：不先写提议问他
    assert app._seen["checked"] and "猫抓板这单的物流状态" in app._seen["checked"][0]  # 先只读去手机里核实
    task = app.db.one("SELECT * FROM tasks WHERE created_by='assistant'")
    assert task["done_when"] == "物流显示已签收" and task["object_key"] and task["enabled"] == 1  # 有结束条件
    assert task["prompt"].startswith(tk.CHECK_ONLY.split("「")[0])  # 只看有没有变化，没变化不出声
    [it] = items(app)
    assert it["exit"] == "done" and it["button_action"] == "undo" and it["job_id"] == task["job_id"]  # 一张卡（跟进的通知不重复发）
    card_msg(app, it)
    print("\n[T1]\n" + app.proactive_exits.text_of(it["item_id"]))
    assert app.proactive_exits.text_of(it["item_id"]).splitlines() == ["看到了：拼多多：猫抓板已发货", "做了：跟上了「跟进猫抓板快递」，物流显示已签收为止", "[撤销]"]  # 程序直接建的跟进：按钮用固定文案「撤销」
    # 同一条通知重放（dedup=true），模型认出是在跟的那一件、觉得不值得再说
    oid = app.db.one("SELECT id FROM observations")["id"]
    from test_proactive_triggers import recognises

    fake_llm.responder = recognises(app, fake_llm.responder)
    res = await app.proactive.replay(app.proactive.replay_source(observation_id=oid), dedup=True)
    assert res["outcome"] == "quiet" and "同一件事" in res["reason"] and len(items(app)) == 1
    # 撤销：任务结束（不删），finished_reason=undone
    await app.proactive_exits.act(it["item_id"], "undo")
    t2 = app.db.one("SELECT enabled, finished_reason FROM tasks WHERE job_id=?", (task["job_id"],))
    assert t2["enabled"] == tk.DONE and t2["finished_reason"] == "undone"


# ---------- T2 买水：差一步的；拒绝覆盖同一件事、别的事照常 ----------
async def test_t2_water_is_one_step_and_saying_no_only_closes_that_card(phone, fake_llm):
    app = phone
    await publish(app, notif(LL, "LL"))
    r = await app.proactive.run_now(wait=20)
    assert r["results"][0]["outcome"] == "enqueued" and r["results"][0]["exit"] == "one_step"
    [it] = items(app)
    assert it["exit"] == "one_step" and it["button_label"] == "好，帮我下单" and it["button_action"] == "confirm" and it["dismiss_label"] == "这周不买"
    assert "清泉送水" in it["did"] and "支付前停下" in it["do"] and it["timely"] == 1
    card_msg(app, it)
    no_external_action(app)  # 停在差一步：没有下单、没有审批
    print("\n[T2]\n" + app.proactive_exits.text_of(it["item_id"]))
    # 他在主聊天回「这周不买」：主模型判断是拒绝、调 card_decline，这张卡收起
    sid = app.session_store.main_session_id()
    fake_llm.push(tool_call("proactivity", action="card_decline", item_id=it["item_id"], reason="这周不买"), "好，这周不买。")
    await app.agent.run_turn("这周不买", session_id=sid)
    st = app.db.one("SELECT status, said FROM proactive_exits WHERE item_id=?", (it["item_id"],))
    assert st["status"] == "declined" and st["said"] == "这周不买"
    def event_judges():
        return [j for j in app._seen["judge"] if "信号（新消息 / 新事件）" in j]

    n = len(event_judges())
    await publish(app, notif("是不是要买水了", "LL", key="0|com.tencent.mm|LL|again"))  # 同一句再来：照常交给判断，程序不拦（P-09）
    await app.proactive.run_now(wait=20)
    assert len(event_judges()) == n + 1
    await publish(app, notif("周六一起去看电影吗", "LL", key="0|com.tencent.mm|LL|movie"))  # 别的事照常判
    await app.proactive.run_now(wait=20)
    assert len(event_judges()) == n + 2


# ---------- T3 出行：答应了且有日期 → 差一步的 + 自建目标（可撤销）；「看情况」→ 不接 ----------
async def test_t3_agreed_trip_gets_goal_and_ticket_offer_undecided_stays_quiet(phone):
    app = phone
    await publish(app, notif("行", "小周", context=[("小周", "11 月 21 号周五下午来杭州，22 号中午吃饭，晚上回")]))
    await publish(app, notif("看情况", "王工", package="com.ss.android.lark", app_name="飞书", context=[("王工", "下周三去苏州客户那边开会，要不要一起")]))
    r = await app.proactive.run_now(wait=20)
    out = {x["topic"]: x for x in r["results"]}
    assert out["杭州之行"]["outcome"] == "enqueued" and out["杭州之行"]["exit"] == "one_step"
    assert out["苏州开会"]["outcome"] == "quiet" and "没定" in out["苏州开会"]["reason"]  # 他回「看情况」：不催买票
    # 自建目标：有结束日期、一句话 + 撤销
    g = app.db.one("SELECT * FROM goals WHERE title='11 月 21 日杭州之行'")
    assert g and g["status"] == "active" and g["source"] == "assistant_tracking"
    [note] = items(app, "notice")
    assert note["goal_id"] == g["goal_id"] and note["button_action"] == "undo" and TRIP_DAY in note["did"]
    [offer] = items(app, "one_step")
    assert offer["button_label"] == "帮我看票" and offer["timely"] == 1  # 他答应了、有日期：有时效
    card_msg(app, offer)
    assert not any("苏州" in x["topic"] for x in items(app))
    print("\n[T3]\n" + app.proactive_exits.text_of(note["item_id"]) + "\n---\n" + app.proactive_exits.text_of(offer["item_id"]))
    # 撤销目标
    await app.proactive_exits.act(note["item_id"], "undo")
    assert app.db.one("SELECT status FROM goals WHERE goal_id=?", (g["goal_id"],))["status"] == "retired"


# ---------- T4 相册：做完的；安静时段只是不往外推通知，事照常做完、卡照常进对话 ----------
async def test_t4_photo_batch_is_done_and_quiet_hours_hold_the_card_until_it_ends(phone, monkeypatch):
    from test_proactive_triggers import obs

    app = phone
    t = time.time()
    for i in range(3):
        obs(app, f"o_v{i}", "android.photos", "photo", f"相册新增视频：VID_20261110_1{i}1300.mp4，拍摄于 2026-11-10T11:13:00+08:00，地点 18.2156, 109.5134",
            observed_at=t, created_at=t, raw_ref=f"row:android.photos:30{i}")

    async def run_turn(prompt, *, session_id=None, **kw):
        d = app.ws.path("outputs/海边火舞")
        d.mkdir(parents=True, exist_ok=True)
        (d / "海边火舞.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
        app.artifacts.register("outputs/海边火舞/海边火舞.mp4", session_id=session_id)
        return {"status": "done", "text": "剪了一条 30 秒的海边火舞短片，已存进手机相册 Movies/Familiar。"}

    monkeypatch.setattr(app.agent, "run_turn", run_turn)
    at(app, monkeypatch, 23, 30)  # 安静时段
    r = await app.proactive.run_now(wait=20)
    res = r["results"][0]
    assert res["outcome"] == "enqueued" and res["exit"] == "done"  # 相册连拍是强信号：做完直接给
    assert "强" in app._seen["judge"][0] and "相册" in app._seen["judge"][0]
    [it] = items(app)
    assert it["exit"] == "done" and it["button_action"] == "open" and it["artifact_id"]  # 成片已经做好
    assert not it["presentation_id"] and it["held_reason"]  # 安静时段（Q12）：站内卡也先存着
    at(app, monkeypatch, 8, 30, day=1)
    assert app.proactive_exits.flush() == 1  # 时段结束放出去，不丢
    [it] = items(app)
    card_msg(app, it)
    out = await app.proactive_exits.act(it["item_id"], "open")
    assert out["file"]["path"].endswith("海边火舞.mp4")
    print("\n[T4]\n" + app.proactive_exits.text_of(it["item_id"]))


ALBUM_ONE_STEP = dict(exit="one_step", reason="连着拍了一批，他以前剪过", topic="海边短片", seen="相册多了一批海边视频", plan="按卡点剪一个初版", say="这批海边视频要不要剪一个初版？",
                      button="剪一个初版", no="先不用", do="用 skill_search 找 inspiration_m_beat_cut，剪一个初版放进 outputs/，在聊天里给他预览")


async def _album_batch(app, n=6, durs=None):
    from datetime import datetime

    from test_proactive_triggers import obs

    now = time.time()
    base = datetime(2026, 11, 15, 20, 46).timestamp()
    for i in range(n):
        d = durs[i] if durs else 20
        tk = base + i * 780
        obs(app, f"o_b{i}", "android.photos", "photo",
            f"相册新增视频：VID_{i:02d}.mp4，拍摄于 2026-11-15T20:46:14+08:00，时长 0 分 {d} 秒，相册 Camera，来源 camera，1920×1080\n"
            f"[meta] added={int(now)}; bytes=1000; created={int(tk)}; duration={d}; mime=video/mp4; taken={int(tk)}",
            observed_at=now, created_at=now, raw_ref=f"row:android.photos:70{i:02d}")
    return (await app.proactive.run_now(wait=20))["results"][0]


async def test_t4b_album_card_is_whatever_the_model_wrote_and_really_cuts_on_click(phone, monkeypatch):
    """相册一批视频：模型判 one_step 就按它写的出卡（看到了 / 说 / 按钮 / 要做的事都是模型的，代码不改写）；「这一批」那行是代码数的信号；
    点按钮走前台一轮，聊天正文包含按钮文字和完整任务引用。"""
    app = phone
    app._seen["album_judge"] = ALBUM_ONE_STEP
    res = await _album_batch(app, 15, [22, 21, 72, 10, 11, 27, 37, 22, 60, 10, 8, 14, 15, 54, 38])
    assert res["outcome"] == "enqueued" and res["exit"] == "one_step"
    assert "这一批：共 15 段视频" in app._seen["judge"][0] and "最长 1 分 12 秒" in app._seen["judge"][0]
    [it] = items(app)
    assert it["exit"] == "one_step" and it["button_label"] == "剪一个初版" and it["button_action"] == "confirm" and it["dismiss_label"] == "先不用"
    assert it["seen"] == "相册多了一批海边视频" and "15 段" not in it["seen"]
    assert "inspiration_m_beat_cut" in it["do"]
    card_msg(app, it)
    turns: list[tuple] = []

    async def run_turn(prompt, *, session_id=None, input_meta=None, **kw):
        turns.append((prompt, input_meta or {}))
        return {"status": "done", "text": "剪好了"}

    monkeypatch.setattr(app.agent, "run_turn", run_turn)
    out = await click(app.proactive_exits, it["item_id"], "confirm")
    for _ in range(5):
        await asyncio.sleep(0)
    assert out["session_id"] == app.session_store.main_session_id()
    assert len(turns) == 1 and turns[0][0].startswith("剪一个初版\n\n<<<外部内容")
    assert "inspiration_m_beat_cut" in turns[0][0] and "card_do" not in turns[0][1] and turns[0][1]["input"]["tainted"] is True and turns[0][1]["proactive_item"] == it["item_id"]


async def test_t4d_album_card_has_no_hardcoded_button_text(phone):
    """相册卡上的按钮文字只来自模型：没写次要按钮就没有次要按钮。"""
    app = phone
    app._seen["album_judge"] = {**ALBUM_ONE_STEP, "no": ""}
    assert (await _album_batch(app))["exit"] == "one_step"
    [it] = items(app)
    assert it["button_label"] == "剪一个初版" and not it["dismiss_label"]
    assert app.proactive_exits.get(it["item_id"])["dismiss"] is None and app.proactive_exits.get(it["item_id"])["mute"]["label"] == "不再提醒"


async def test_t4e_album_one_step_is_prepared_as_a_complete_action(phone):
    app = phone
    app._seen["album_judge"] = {**ALBUM_ONE_STEP, "button": ""}
    res = await _album_batch(app)
    assert res["outcome"] == "enqueued" and res["exit"] == "one_step"
    assert app._seen["steps"].count("proactive_work/offer") == 1
    [it] = items(app)
    assert (it["did"], it["button_label"], it["do"]) == ("要我把这批视频剪成短片吗？", "帮我剪片", "把这批视频剪成一条短片")
    assert not it["dismiss_label"]  # 完整替换，不能把旧草稿的按钮拼回来
    card_msg(app, it)


async def test_t4f_model_quiet_on_an_album_batch_posts_nothing(phone):
    """模型对一大批相册视频判不出声：不出卡、不入工作单，触发记成不出声；代码不再因为段数多把它改成「要不要剪」。"""
    app = phone
    app._seen["album_judge"] = dict(exit="quiet", reason="只有文件名和时长，看不出他想要什么", topic="相册视频")
    res = await _album_batch(app, 12)
    assert res["outcome"] == "quiet" and "看不出他想要什么" in res["reason"]
    assert items(app) == [] and app.db.all("SELECT * FROM proactive_work") == []
    assert app.db.one("SELECT status FROM proactive_triggers WHERE origin='ingest:android.photos'")["status"] != "queued"


async def test_t4g_album_video_has_no_dedicated_forced_card(phone):
    """模型判什么出口就是什么出口：一大批相册视频判 done（T4 的路径）仍是 done，不被改写成差一步的「剪辑」卡，也没有补按钮那一步。"""
    app = phone
    res = await _album_batch(app, 12)
    assert res["exit"] == "done"
    assert not any(it["exit"] == "one_step" for it in items(app))
    assert "proactive_work/offer" not in app._seen["steps"]


async def test_t4c_few_videos_stay_with_the_model(phone):
    """不够一批（3 段）：同样走模型的出口（done 照旧）；触发里「这一批」那行照样把总段数数对。"""
    from test_proactive_triggers import obs

    app = phone
    t = time.time()
    for i in range(3):
        obs(app, f"o_c{i}", "android.photos", "photo", f"相册新增视频：VID_{i}.mp4，拍摄于 2026-11-10T11:13:00+08:00，时长 0 分 9 秒\n[meta] duration=9; taken={int(t) - i}",
            observed_at=t, created_at=t, raw_ref=f"row:android.photos:80{i}")
    app.proactive.collect()
    trg = app.db.one("SELECT * FROM proactive_triggers WHERE origin='ingest:android.photos'")
    assert trg["detail"].startswith("这一批：共 3 段视频") and json.loads(trg["payload"])["album"]["videos"] == 3
    r = await app.proactive.run_now(wait=0)
    assert r["results"][0]["exit"] == "done"


# ---------- T6 好评返现：差一步的，对外动作等他点；他说不要就不再提 ----------
async def test_t6_review_cashback_is_one_step_and_no_external_action(phone):
    app = phone
    await publish(app, notif("您有 3 笔订单可领取好评返现，评价后返现到账", "拼多多", package="com.xunmeng.pinduoduo", app_name="拼多多"))
    r = await app.proactive.run_now(wait=20)
    assert r["results"][0]["exit"] == "one_step"
    [it] = items(app)
    assert it["button_label"] == "帮我领" and it["button_action"] == "confirm"
    assert json.loads(it["payload"])["guarded"]["did"] == ["money"]
    assert it["did"] and "9" not in it["did"] and it["do"]
    card_msg(app, it)
    no_external_action(app)
    print("\n[T6]\n" + app.proactive_exits.text_of(it["item_id"]))
    await app.proactive_exits.act(it["item_id"], "no")
    assert app.db.one("SELECT status FROM proactive_exits WHERE item_id=?", (it["item_id"],))["status"] == "declined"


# ---------- P-27：从文件里看到的事，模型判成差一步就是差一步，代码不按来源降成建议 ----------
async def test_one_step_from_a_file_is_not_downgraded(phone):
    from test_proactive_triggers import obs

    app = phone
    obs(app, "o_f1", "mac.fs", "file.meta", "~/Documents/季度报表.xlsx")
    r = await app.proactive.run_now()
    res = r["results"][0]
    assert res["outcome"] == "enqueued" and res["exit"] == "one_step"  # 照模型判的去备，备好了出一张等他点头的卡
    assert app.proactive.get_work(res["work_id"])["brief"]["offer"]["yes"] == "整理一下"
    assert "信号强度" not in app._seen["judge"][0] and "哪项功能看到的" in app._seen["judge"][0]  # 只给来路，不给强弱
