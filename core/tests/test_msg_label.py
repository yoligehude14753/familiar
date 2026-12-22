# Familiar 自己发进聊天的消息顶上的标签（msg_label.py；用户 11-12 23:36：「没有状态，或者说分类…醒目的告诉我背景信息」）：
# 哪一类 + 哪一件 + 状态 + 来路 + 点了去哪，程序按消息 meta 和库里的记录拼。chat.history 每条现算，发出去那一刻 bot_message 也带一份（通知标题）。
# 目标推进的话、主动卡、定时任务 / 跟进 / 提醒的结果各一组；普通回复、系统提示、meta 不够的旧消息没有标签。
# 假模型；时间只用 now()。跑：cd core && uv run pytest tests/test_msg_label.py -q
from __future__ import annotations
from task_run_helpers import run_task

import asyncio

import pytest
from conftest import tool_call

from pam.chat import msg_label
from pam.initiative import proactive_dont, proactive_settings
from pam.store.db import now
from pam.store.events import BOT_MESSAGE
from pam.mem.history_loop import ORIGIN
from pam.entry.rpc import Rpc


@pytest.fixture(autouse=True)
def no_presets(app):
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    return app


@pytest.fixture
def idle(app, monkeypatch):
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    return app


async def one_round(app, fake_llm, gid, *steps) -> None:
    fake_llm.push(*steps)
    app.loops.run_now(gid)
    await app.loops.tick(now())
    while ts := [t for t in app.loops.running if not t.done()]:  # 只等还没结束的：刚结束还没拿掉的再 gather 会当场返回、原地空转
        await asyncio.gather(*ts, return_exceptions=True)


async def labels(app) -> list[dict | None]:
    """主聊天里助手消息的标签，旧的在前；没有标签的是 None。"""
    msgs = (await Rpc(app, background=lambda c: None).call("chat.history", {"session_id": "main"}, None))["messages"]
    return [m.get("label") for m in msgs if m["role"] == "assistant"]


def pushed(app) -> list[dict]:
    return [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == BOT_MESSAGE]


# ---------- 目标推进时发的话 ----------
async def test_goal_message_says_which_goal_and_what_state_it_was_in(idle, fake_llm):
    app = idle
    gid = app.goals.create("盯快递到签收")["goal_id"]
    app.loops.start(gid, done_when="物流显示已签收", first="7d")
    await one_round(app, fake_llm, gid, tool_call("goal.loop_save", progress="派送中"), tool_call("goal.loop_tell", text="快递今天派送，下午到。"), "说了。")
    app.session_store.post_agent_message("main", "别处来的一条", meta={"source": "system"})
    got = await labels(app)
    assert got[0] == {"kind": "goal", "cat": "目标", "title": "盯快递到签收", "status": "进行中", "tone": "accent",
                      "open": {"type": "goal", "id": gid}, "text": "目标 · 盯快递到签收 · 进行中",
                      "mute": {"label": "不再提醒", "done": False}}  # Familiar 自己来说的话下面的选项（11-13，test_mute_this.py）
    assert got[1] is None  # 系统提示、普通回复不标
    assert pushed(app)[0]["label"] == got[0] and "label" not in pushed(app)[1]  # 发出去那一刻通知也带同一份

    app.goals.update(gid, title="盯猫抓板的快递")  # 标题现查：改了名旧消息跟着变
    assert (await labels(app))[0]["title"] == "盯猫抓板的快递"

    # 停下等他定的那一条、做完的那一条各标各的；之前那条还是它当时的状态
    await one_round(app, fake_llm, gid, tool_call("goal.loop_save", progress="派送中", blocked="快递员问放门口还是丰巢"),
                    tool_call("goal.loop_tell", text="快递员问放门口还是丰巢，你定一下。"), "问了。")
    app.loops.resume(gid)
    await one_round(app, fake_llm, gid, tool_call("goal.loop_finish", result="猫抓板到了，放在丰巢。"), "签收了。")
    got = [x for x in await labels(app) if x]
    assert [(x["status"], x["tone"]) for x in got] == [("进行中", "accent"), ("等你定", "warn"), ("做完了", "ok")]

    app.goals.delete(gid)  # 目标删了：说清楚删了，不能点，不写「未知」
    got = [x for x in await labels(app) if x]
    assert got[0] == {"kind": "goal", "cat": "目标", "status": "已删除", "tone": "", "text": "目标 · 已删除"}


async def test_picked_up_goal_label_says_where_it_came_from(idle, fake_llm):
    app = idle
    gid = app.goals.create("给记账小工具补导出")["goal_id"]
    app.loops.start(gid, done_when="只差最后一步", origin=ORIGIN, first="7d", meta={"project": "/p/bookkeeping", "tool": "Claude Code"})
    await one_round(app, fake_llm, gid, tool_call("goal.loop_save", progress="导出写了一半"), tool_call("goal.loop_tell", text="导出功能写了一半，今晚接着做。"), "说了。")
    lab = (await labels(app))[0]
    assert lab["title"] == "给记账小工具补导出" and lab["from"].startswith("来自：") and "Claude Code" in lab["from"]
    assert "bookkeeping" not in lab["from"]  # 同主动卡：只到工具，不带项目和会话名


def test_messages_without_usable_meta_get_no_label(app):
    for meta in (None, {}, {"source": "reply"}, {"source": "goal_loop"}, {"source": "proactive"}, {"source": "proactive", "category": "proactive_card"},
                 {"source": "goal_loop", "goal_id": "g_x", "segment": 1}):
        assert msg_label.for_meta(app, meta) is None


# ---------- 主动卡 ----------
async def test_proposal_key_stays_out_of_labels_push_and_card_copy(app, monkeypatch):
    monkeypatch.setattr(app.proactive_exits, "_gate", lambda timely: None)
    key = "staged sip_1d3ac883de8d"
    title = "调整定时任务「周报」"
    it = app.proactive_exits.post(exit="one_step", kind="staged_effect", own=True, topic=key, seen=title,
                                  did="什么时候：每周一 09:00\n为什么先问：这一轮没有你的话作依据，先不建",
                                  why="你点了我才做；先不给也行", button=("确认修改", "confirm"))
    rpc = Rpc(app, background=lambda c: None)
    history = (await rpc.call("chat.history", {"session_id": "main"}, None))["messages"]
    msg = next(m for m in history if m.get("label"))
    note = pushed(app)[-1]
    assert msg["label"] == note["label"]
    assert msg["label"]["text"] == f"主动发现 · {title} · 等你定"
    assert "from" not in msg["label"] and note["notify_title"] == title
    assert "为什么先问" not in note["notify_body"]
    live = next(e["payload"]["data"] for e in app.bus.since(0, 100000)
                if e["event"] == "delta.presentation" and e["payload"]["kind"] == "proactive_card")
    discovery = await rpc.call("proactive.discover.list", {}, None)
    for data in (live, discovery, msg["presentations"][0]["data"]):
        row = next(r for r in data["items"] if r["item_id"] == it["item_id"])
        assert (row["topic"], row["did"], row["why"]) == (title, "每周一 09:00", "")
        assert row["action_snapshot"] == it["action_snapshot"]
    assert app.proactive_exits.get(it["item_id"])["topic"] == key


@pytest.mark.parametrize(("kind", "topic", "seen", "did", "expected"), [
    ("staged_effect", "staged sip_1d3ac883de8d", "改定时任务「（这个任务）」", "", "改定时任务"),
    ("goal_loop_proposal", "loop glp_1d3ac883de8d", "我想一直跟着做", "目标：周报\n做到：交付", "周报"),
    ("agents_proposal", "AGENTS.md agp_1d3ac883de8d", "工作习惯", "汇总时写日期", "更新做事偏好"),
    ("im_hint", "contentless:com.example", "微信没有显示消息详情", "", "微信没有显示消息详情"),
])
def test_programmatic_topics_are_not_titles(app, kind, topic, seen, did, expected):
    item = {"kind": kind, "topic": topic, "seen": seen, "did": did}
    assert msg_label.card_copy(app, item)["topic"] == expected
    assert item["topic"] == topic


@pytest.mark.parametrize(("kind", "topic", "source", "expected_from"), [
    ("", "  muted:  staged   sip_1d3ac883de8d ", "来自： muted: staged sip_1d3ac883de8d", ""),
    ("material", "muted:loop glp_01a123456789", " From:  muted: AGENTS.md agp_012345678… ", ""),
    ("material", "muted: AGENTS.md agp_0123456789ab", "来自：飞书 · muted:job_0123456789ab · 09:30", "来自：飞书 · 09:30"),
    ("staged_effect", "muted: staged sip_1d3ac883…", "From: Calendar · 09:30", "From: Calendar · 09:30"),
    ("material", "muted: staged sip_1d3ac…", "来自： 你点了我才做；先不给也行", ""),
])
async def test_old_muted_card_keys_are_not_titles_or_sources(app, monkeypatch, kind, topic, source, expected_from):
    monkeypatch.setattr(app.proactive_exits, "_gate", lambda timely: None)
    it = app.proactive_exits.post(exit="one_step", own=True, kind=kind, topic=topic, seen="确认周报", did="周一 09:00",
                                  why=source, button=("确认", "confirm"))
    note = pushed(app)[-1]
    label = (await labels(app))[0]
    assert label == note["label"]
    assert label["title"] == note["notify_title"] == "确认周报"
    assert label["text"] == "主动发现 · 确认周报 · 等你定"
    assert label.get("from", "") == expected_from
    assert app.proactive_exits.get(it["item_id"])["topic"] == topic


@pytest.mark.parametrize("title", ["photos_20261210.mp4", "staged sip_1d3ac883de8d 说明", "AGENTS.md 文档", "跟进 G2551"])
def test_real_titles_and_card_body_survive_projection(app, title):
    body = "为什么先问：记录里提到了 muted:staged sip_1d3ac883de8d"
    item = {"kind": "staged_effect", "topic": title, "seen": "检查记录", "did": body, "why": "来自：飞书", "action_snapshot": {"instruction": body}}
    shown = msg_label.card_copy(app, item)
    assert shown == item
    assert shown["action_snapshot"] is item["action_snapshot"]


def test_legacy_card_without_kind_and_goal_chain_hide_only_whole_keys(app):
    item = {"topic": " muted: 物料确认 ", "seen": "看看 muted:staged sip_1d3ac883de8d", "why": "来自： 你点了我才做；先不给也行"}
    shown = msg_label.card_copy(app, item)
    assert (shown["topic"], shown["seen"], shown["why"]) == ("物料确认", item["seen"], "")
    chain = [{"name": "muted: staged sip_1d3ac883de8d", "node_id": "n1"}, {"name": "周报", "goal_id": "g2"}]
    label = msg_label._make(app, "task", title="收集反馈", chain=chain, open={"type": "task", "id": "job_0123456789ab"})
    assert label["text"] == "定时任务 · 周报 › 收集反馈" and label["chain"] == [chain[1]]
    assert label["open"]["id"] == "job_0123456789ab"


def test_muted_settings_and_card_status_keep_the_original_restore_key(app):
    key = "  muted:   staged sip_1d3ac883de8d"
    row = proactive_dont.add(app.db, "muted", "pci_0123456789ab", label=key, scope="kind", extra={"seen": "确认周报"})
    visible = next(r for r in proactive_dont.view(app.db, False) if r["id"] == row["id"])
    assert visible["what"] == proactive_dont.muted_title(row) == "确认周报"
    assert proactive_dont.find(app.db, "muted", row["key"])["label"] == key


async def test_card_label_carries_topic_state_and_where_it_was_seen(app, monkeypatch):
    monkeypatch.setattr(app.proactive_exits, "_gate", lambda timely: None)
    it = app.proactive_exits.post(exit="one_step", seen="短信说耳机已发货", did="填好了退货单", button=("就这么办", "confirm"), topic="耳机退货",
                                  kind="material", why="来自：短信 · 手机短信 · 11-12 09:30")
    lab = (await labels(app))[0]
    assert lab == {"kind": "proactive", "cat": "主动发现", "title": "耳机退货", "status": "等你定", "tone": "warn", "from": "来自：短信 · 手机短信 · 11-12 09:30",
                   "open": {"type": "discovery"}, "text": "主动发现 · 耳机退货 · 等你定"}
    assert pushed(app)[-1]["label"]["title"] == "耳机退货"
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET status='declined' WHERE item_id=?", (it["item_id"],))
    lab = (await labels(app))[0]
    assert lab["status"] == "你说了不要" and "open" not in lab  # 处理过的不在「主动发现」里了，不给点

    # 接过来的目标交出的最后一步是那个目标的事：标目标，点了去目标
    gid = app.goals.create("给记账小工具补导出")["goal_id"]
    app.proactive_exits.post(exit="one_step", seen="导出做完了", did="只差发版", button=("替我做最后一步", "confirm"), topic="给记账小工具补导出",
                             kind="last_step", goal_id=gid, why="来自：跟上你在做的事 · Claude Code · 11-12 01:53", own=True)
    lab = (await labels(app))[1]
    assert (lab["kind"], lab["cat"], lab["title"], lab["status"], lab["open"]) == ("goal", "目标", "给记账小工具补导出", "等你定", {"type": "goal", "id": gid})
    assert lab["from"] == "来自：跟上你在做的事 · Claude Code · 11-12 01:53"


# ---------- 定时任务、跟进、提醒 ----------
async def test_task_results_say_what_kind_of_task_and_which_one(app, fake_llm):
    mine = app.tasks.create("每天看一眼汇率", "查今天美元兑人民币的汇率", "daily@09:00")["job_id"]
    own = app.tasks.track("跟进耳机快递", "去购物 App 的订单页看耳机的物流", "interval@4h", done_when="物流显示已签收", object_key="耳机", announce=False)["job_id"]
    remind = app.tasks.create("明早九点给房东回电话", "明早九点给房东回电话", "daily@09:00", remind="plain")["job_id"]
    for jid, reply in ((mine, "今天 7.12，比昨天低 0.3%。"), (own, "耳机到驿站了，取件码 6-2-1。")):
        fake_llm.push(reply)
        await run_task(app, jid, trigger='scheduled')
    await run_task(app, remind, trigger='scheduled')
    got = await labels(app)
    assert [(x["kind"], x["cat"], x["title"], x.get("status")) for x in got] == [
        ("task", "定时任务", "每天看一眼汇率", None), ("follow", "跟进", "跟进耳机快递", "进行中"), ("reminder", "提醒", "明早九点给房东回电话", None)]
    assert got[0]["open"]["type"] == "task" and got[0]["open"]["id"] == mine and got[0]["open"]["run_id"]
    assert got[0]["text"] == "定时任务 · 每天看一眼汇率" and got[2]["text"] == "提醒"  # 提醒的事就是通知正文，标题不再重复一遍
    assert [p["label"]["text"] for p in pushed(app)] == ["定时任务 · 每天看一眼汇率", "跟进 · 跟进耳机快递 · 进行中", "提醒"]

    assert app.tasks.finish_done(own, "condition_met")  # 跟完了：只标在它最后发的那一条上
    assert (await labels(app))[1]["status"] == "已结束"
    app.tasks.delete(mine)
    assert (await labels(app))[0] == {"kind": "task", "cat": "定时任务", "status": "已删除", "tone": "", "text": "定时任务 · 已删除"}


async def test_follow_label_says_where_familiar_saw_it_and_english_follows_the_language(app, fake_llm):
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id,trigger_id,kind,status,trigger,claim_ids,brief,claims,fp,attempts,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,0,?,?)",
                  ("pw_l1", "tg_l1", "material", "succeeded", "{}", "[]", '{"title":"耳机快递","from":{"feature":"短信","where":"手机短信 · 快递通知","place":"手机短信","when":"11-12 09:30"}}', "{}", "fp_l1", now(), now()))
    own = app.tasks.track("跟进耳机快递", "去购物 App 的订单页看耳机的物流", "interval@4h", done_when="物流显示已签收", object_key="耳机",
                          source={"by": "proactive_work", "work_id": "pw_l1"}, announce=False)["job_id"]
    fake_llm.push("耳机到驿站了。")
    await run_task(app, own, trigger='scheduled')
    assert (await labels(app))[0]["from"] == "来自：短信 · 手机短信 · 11-12 09:30"
    app.cfg.language = "en"
    lab = (await labels(app))[0]
    assert (lab["cat"], lab["status"], lab["from"], lab["text"]) == ("Follow-up", "In progress", "From: 短信 · 手机短信 · 11-12 09:30", "Follow-up · 跟进耳机快递 · In progress")


# ---------- 整条链（用户 11-13：标签显示整条链，「Familiar 开发 › … › 这件事」） ----------
async def test_label_shows_the_whole_chain_with_his_names(idle, fake_llm):
    from pam.mem import work_graph as wg

    app = idle
    top, mid = wg.add_node(app, "记账应用"), wg.add_node(app, "导出功能")
    wg.link(app, "node", mid, [top])
    gid = app.goals.create("修导出的乱码")["goal_id"]
    wg.move(app, gid, node_id=mid)
    app.loops.start(gid, done_when="导出的文件打开不乱码", first="7d")
    await one_round(app, fake_llm, gid, tool_call("goal.loop_save", progress="找到原因了"), tool_call("goal.loop_tell", text="乱码的原因找到了。"), "说了。")
    lab = (await labels(app))[0]
    assert lab["chain"] == [{"node_id": top, "name": "记账应用"}, {"node_id": mid, "name": "导出功能"}]  # 从大到小，不含这件事自己
    assert (lab["title"], lab["text"]) == ("修导出的乱码", "目标 · 记账应用 › 修导出的乱码 · 进行中")  # 通知标题：最上层 + 这件事
    assert pushed(app)[-1]["label"] == lab

    wg.rename(app, top, "我的小账本")  # 他改过名：用他的名字
    lab = (await labels(app))[0]
    assert lab["chain"][0] == {"node_id": top, "name": "我的小账本"} and lab["text"].startswith("目标 · 我的小账本 › ")

    # 挂在这个目标下面的任务：目标的链 + 那个目标，再是任务自己
    job = app.tasks.create("每天看导出跑没跑", "看昨晚的导出有没有跑", "daily@09:00", goal_id=gid)["job_id"]
    fake_llm.push("昨晚跑了，没报错。")
    await run_task(app, job, trigger='scheduled')
    lab = (await labels(app))[1]
    assert lab["chain"] == [{"node_id": top, "name": "我的小账本"}, {"node_id": mid, "name": "导出功能"}, {"goal_id": gid, "name": "修导出的乱码"}]
    assert lab["text"] == "定时任务 · 我的小账本 › 每天看导出跑没跑"

    wg.move(app, gid)  # 他说哪儿都不属于：目标的标签回到没有链的样子，任务上面只剩那个目标
    got = await labels(app)
    assert "chain" not in got[0] and got[0]["text"] == "目标 · 修导出的乱码 · 进行中"
    assert got[1]["chain"] == [{"goal_id": gid, "name": "修导出的乱码"}]


async def test_old_merged_cards_get_no_label(app, monkeypatch):
    """现在每件事各发一条。早先几件合成一张的旧卡不标（卡里自己有卡头和每项的来路）。"""
    monkeypatch.setattr(app.proactive_exits, "_gate", lambda timely: None)
    a = app.proactive_exits.post(exit="done", seen="域名快到期", did="续了一年", topic="域名续费", kind="material", button=("打开", "open"), why="来自：邮件 · 注册商通知 · 11-12 08:12")
    b = app.proactive_exits.post(exit="done", seen="发票到了", did="归到报销夹", topic="发票归档", kind="material", button=("打开", "open"), why="来自：邮件 · 11-12 08:30")
    assert [x["title"] for x in await labels(app)] == ["域名续费", "发票归档"]  # 各发各的，各有各的标签
    app.session_store.post_agent_message("main", "旧的合并卡", meta={"source": "proactive", "category": "proactive_card", "item_ids": [a["item_id"], b["item_id"]]})
    assert (await labels(app))[2] is None
