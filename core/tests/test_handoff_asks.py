# 接过来的目标发进聊天、要他回应的消息最多挂 loop.handoff_asks_max 条（默认 10，用户 11-20 由 3 改成 10；下面的机制用例固定成 3 好数；last_step.asks_open / room / release）：
# 挂满时后面的最后一步卡先攒着（目标照常停在「等你定」、目标页能点），他点了 / 说了不要 / 紧跟着回了话 / 那条消息不在了，才按交出的先后放下一张；
# loop 停下来问他的那一条（卡住了 / 一直出错）同样先存着，存着的时候他续上了就不发了。自己开的目标不受这条限。
# 按项目说（用户 11-13 10:18）：归在同一个项目下面的不一件一张，把整个项目的情况摆给模型，它定说不说；说就一个项目一条，上限按这种一条算。
# 先弄清楚再推进（用户 11-13 10:23）：每圈输入里摆着工作文件里四项写了没有。
# 假模型、不跑真 loop 圈（直接调 _decide / _deliver），时间只用 now()。
from __future__ import annotations

import asyncio
import json

import pytest
from test_last_step import FOUR, card_of, finish, goal, handoff_goal, view
from test_proactive_exits import daytime  # noqa: F401  白天：卡直接进主聊天

from pam.mem import last_step as L
from pam.chat import sessions
from pam.store.db import now
from pam.tasking.loops import HELD_KV


@pytest.fixture(autouse=True)
def three(monkeypatch):
    """下面这些用例验的是「挂满 → 攒着 → 按先后放」这套机制，用 3 条当上限好数；默认值 10 见文末 test_default_is_ten_*。"""
    monkeypatch.setattr(L, "asks_max", lambda: 3)


def hand_over(app, n, start=0):
    gids = [handoff_goal(app, title=f"接过来的第 {i + 1} 件事") for i in range(start, start + n)]
    for gid in gids:
        finish(app, gid, **FOUR)
    return gids


def tick(app):
    for f in app.loops.refill:  # Loops.tick 每拍先调的那一遍
        f()


def test_at_most_three_cards_wait_and_the_rest_follow_his_answers(app):
    gids = hand_over(app, 5)
    assert [bool(card_of(app, g)) for g in gids] == [True, True, True, False, False]
    assert L.asks_open(app) == 3 and L.room(app) == 0
    for g in gids[3:]:  # 攒着的：目标照常停在「等你定」，目标页看得到
        assert (goal(app, g)["loop"], goal(app, g)["loop_reason"], goal(app, g)["status"]) == ("finished", "last_step", "active")
        assert view(app, g)["last_step"]["state"] == "waiting" and not view(app, g)["last_step"]["item_id"]
    tick(app)
    assert not card_of(app, gids[3])  # 他没回应：一直不发
    main = app.session_store.main_session_id()
    app.session_store.add_message(main, "user", "先放着")  # 紧跟着最新那张卡回了话：算理了那一张
    assert L.asks_open(app) == 2
    tick(app)
    assert card_of(app, gids[3]) and not card_of(app, gids[4])  # 按交出的先后，一次只补到挂满
    tick(app)
    assert not card_of(app, gids[4])
    sessions.delete_message(app, card_of(app, gids[0])["message_id"])  # 那条消息已经不在他的对话里
    tick(app)
    assert card_of(app, gids[4]) and card_of(app, gids[4])["message_id"]
    assert L.asks_open(app) == 3


async def test_buttons_free_a_place_and_goal_page_still_works(app):
    gids = hand_over(app, 5)
    await app.proactive_exits.act(card_of(app, gids[1])["item_id"], "no")  # 卡上点「不要」
    tick(app)
    assert card_of(app, gids[3]) and not card_of(app, gids[4])
    await L.act(app, gids[4], "no")  # 攒着的那件在目标页点「不要」：照常能定
    assert goal(app, gids[4])["status"] == "retired" and view(app, gids[4])["last_step"]["state"] == "declined"
    tick(app)
    assert L.asks_open(app) == 3  # 定过的不再放出来占位子


def test_stopped_to_ask_waits_too_and_drops_when_he_resumes(app):
    hand_over(app, 3)
    a, b = handoff_goal(app, title="卡住的甲"), handoff_goal(app, title="卡住的乙")
    main = app.session_store.main_session_id()
    before = app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=?", (main,))["n"]
    for gid, text in ((a, "甲卡住了：要你给个账号"), (b, "乙卡住了：要你定用哪版")):
        app.loops._set(gid, emit=False, loop="stalled", loop_reason="no_progress", loop_next_at=None)
        assert app.loops._deliver(goal(app, gid), text, now(), force=True, end="failed", state="waiting")
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=?", (main,))["n"] == before  # 挂满了：先存着
    assert [m["goal_id"] for m in json.loads(app.db.kv_get(HELD_KV))] == [a, b]
    app.loops._flush_tells(now())
    assert len(json.loads(app.db.kv_get(HELD_KV))) == 2
    app.loops.resume(b)  # 存着的时候他把乙续上了：那一条不发了
    app.session_store.add_message(main, "user", "知道了")
    app.loops._flush_tells(now())
    assert not app.db.kv_get(HELD_KV)
    m = app.db.one("SELECT content, meta FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at DESC, rowid DESC LIMIT 1", (main,))
    assert m["content"] == "甲卡住了：要你给个账号" and json.loads(m["meta"])["tell_state"] == "waiting"
    assert L.asks_open(app) == 3  # 两张卡 + 这一条


def test_his_own_goals_are_not_limited(app):
    hand_over(app, 3)
    mine = app.goals.create("学会做菜")["goal_id"]
    app.loops.start(mine, done_when="会做 5 道", first="7d")
    app.loops._set(mine, emit=False, loop="stalled", loop_reason="no_progress", loop_next_at=None)
    assert app.loops._deliver(goal(app, mine), "买不到食材，要你定换哪道", now(), force=True, end="failed", state="waiting")
    assert not app.db.kv_get(HELD_KV)  # 他自己开的目标：照常发


# ---------- 按项目说：归在同一个项目下面的不一件一张，理解清楚整个项目再出一条（last_step.project_say） ----------
def in_project(app, name, path, n, what=""):
    """一个项目（大事）下面 n 件接过来的事，都做到只差最后一步。"""
    from pam.mem import work_graph as wg

    nid = wg.add_node(app, name, what=what)
    wg.link(app, "dir", path, [nid])
    gids = [handoff_goal(app, title=f"{name}的第 {i + 1} 件事", project=path) for i in range(n)]
    for gid in gids:
        finish(app, gid, **FOUR)
    return nid, gids


def main_msgs(app):
    rows = app.db.all("SELECT message_id, content, meta FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at, rowid", (app.session_store.main_session_id(),))
    return [{**r, "meta": json.loads(r["meta"] or "{}")} for r in rows]


async def test_one_message_per_project_after_reading_the_whole_project(app, fake_llm):
    from pam.chat import msg_label

    nid, gids = in_project(app, "记账应用", "/p/ledger", 3, what="给家里做的记账小应用")
    assert not any(card_of(app, g) for g in gids) and not main_msgs(app)  # 不一件一张
    assert all(view(app, g)["last_step"]["state"] == "waiting" for g in gids) and L.asks_open(app) == 0  # 目标页照常是「等你定」
    fake_llm.push(json.dumps({"send": True, "text": "记账应用这边导出已经能用了，还差三件事等你定。"}, ensure_ascii=False))
    mid = await L.project_say(app, nid)
    task = fake_llm.calls[-1]["messages"][0]["content"]
    assert "记账应用：给家里做的记账小应用" in task and all(f"记账应用的第 {i} 件事" in task for i in (1, 2, 3))
    assert task.count("（还没跟他说过）") == 3 and FOUR["step"] in task and "（还没发过）" in task and "{{" not in task
    (m,) = main_msgs(app)
    assert m["message_id"] == mid and m["content"].startswith("记账应用这边") and m["meta"]["work_node"] == nid and m["meta"]["goal_ids"] == gids
    lab = msg_label.for_meta(app, m["meta"], mid)
    assert (lab["title"], lab["status"], lab["open"], lab["text"]) == ("记账应用", "等你定", {"type": "goals"}, "目标 · 记账应用 · 等你定")
    assert lab["from"] == "来自：跟上你在做的事"
    assert L.asks_open(app) == 1  # 一个项目算一条
    tick(app)
    assert len(fake_llm.calls) == 1  # 说过了：不再为同样的事调模型
    # 同一个项目又有一件停下来：把上次发的摆给它，它说没有新东西就不发
    more = handoff_goal(app, title="记账应用的第 4 件事", project="/p/ledger")
    finish(app, more, **FOUR)
    fake_llm.push(json.dumps({"send": False, "text": ""}))
    assert await L.project_say(app, nid) is None
    task = fake_llm.calls[-1]["messages"][0]["content"]
    assert "记账应用这边导出已经能用了" in task and task.count("（还没跟他说过）") == 1
    assert len(main_msgs(app)) == 1 and not card_of(app, more)
    tick(app)
    assert len(fake_llm.calls) == 2  # 看过了：不再攒着，不反复问
    await L.act(app, more, "no")  # 没发的那件在目标页照常能定
    assert goal(app, more)["status"] == "retired"


async def test_three_waiting_counts_projects_and_release_writes_in_background(app, fake_llm):
    hand_over(app, 2)  # 归不到项目的两件：照旧一件一张
    fake_llm.responder = lambda messages, role, tools: json.dumps({"send": True, "text": "这个项目有事等你定。"}, ensure_ascii=False)
    a, _ = in_project(app, "记账应用", "/p/ledger", 2)
    b, gb = in_project(app, "家庭相册", "/p/album", 2)
    tick(app)  # 有一个空位：后台起一次，写最早停下的那个项目
    await asyncio.gather(*list(app.loops.running))
    assert [m["meta"].get("work_node") for m in main_msgs(app) if m["meta"].get("work_node")] == [a]
    assert L.asks_open(app) == 3
    tick(app)
    await asyncio.gather(*list(app.loops.running))
    assert len(fake_llm.calls) == 1  # 挂满了：另一个项目先不写、不调模型
    app.session_store.add_message(app.session_store.main_session_id(), "user", "记账的晚点看")  # 紧跟着项目那一条回了话
    tick(app)
    await asyncio.gather(*list(app.loops.running))
    assert [m["meta"].get("work_node") for m in main_msgs(app) if m["meta"].get("work_node")] == [a, b]
    assert main_msgs(app)[-1]["meta"]["goal_ids"] == gb and L.asks_open(app) == 3


async def test_stopped_to_ask_joins_its_project(app, fake_llm):
    nid, gids = in_project(app, "记账应用", "/p/ledger", 1)
    stuck = handoff_goal(app, title="记账应用的报表", project="/p/ledger")
    app.loops._set(stuck, emit=False, loop="stalled", loop_reason="no_progress", loop_next_at=None)
    assert app.loops._deliver(goal(app, stuck), "报表卡住了：要你定按月还是按周", now(), force=True, end="failed", state="waiting")
    assert not main_msgs(app) and not app.db.kv_get(HELD_KV)  # 不单发，也不进安静时段那一堆
    fake_llm.push(json.dumps({"send": True, "text": "记账应用：导出只差最后一步，报表要你定按月还是按周。"}, ensure_ascii=False))
    await L.project_say(app, nid)
    task = fake_llm.calls[-1]["messages"][0]["content"]
    assert "要问他的：报表卡住了：要你定按月还是按周" in task
    assert main_msgs(app)[-1]["meta"]["goal_ids"] == [*gids, stuck]
    assert "ask_held" not in json.loads(goal(app, stuck)["loop_state"])


# ---------- 先弄清楚再推进：每圈输入里摆着工作文件里四项写了没有 ----------
def test_round_input_says_which_of_the_four_are_written(app):
    from pam.tasking.loops import Round

    gid = handoff_goal(app)
    g = goal(app, gid)
    text = app.loops._round_text(g, Round(app.loops, gid, "lrun_k", "manual"))
    assert "先弄清楚再推进" in text and all(f"- {k}：还没写" in text for k in ("项目是干什么的", "已经做了什么", "还缺什么", "之前为什么停了"))
    rel = app.goals.ensure_goal_file(g)
    app.ws.write(rel, app.ws.path(rel).read_text(encoding="utf-8").replace(
        "## 了解到的情况\n", "## 了解到的情况\n### 项目是干什么的\n给家里记账的小工具\n- **还缺什么**：导出\n### 之前为什么停了\n\n"), commit_msg="t")
    assert L.known(app, g) == {"项目是干什么的": "给家里记账的小工具", "还缺什么": "导出"}  # 只有小标题、下面没字的不算写了
    text = app.loops._round_text(g, Round(app.loops, gid, "lrun_k", "manual"))
    assert "- 项目是干什么的：写了" in text and "- 已经做了什么：还没写" in text and "- 还缺什么：写了" in text and "- 之前为什么停了：还没写" in text
    mine = app.goals.create("学会做菜")["goal_id"]
    app.loops.start(mine, done_when="会做 5 道", first="7d")
    assert "先弄清楚再推进" not in app.loops._round_text(goal(app, mine), Round(app.loops, mine, "lrun_m", "manual"))  # 他自己开的目标不带这一段


# ---------- 安静时段：按项目的汇报照常起（只是不推通知，用户 11-12）；总暂停照旧不起 ----------
async def test_project_say_starts_in_quiet_hours_but_not_when_paused(app, monkeypatch):
    import pam.initiative.proactive_settings as ps

    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: True)
    said = []

    async def fake_say(app_, node_id):
        said.append(node_id)

    monkeypatch.setattr(L, "project_say", fake_say)
    assert L._start(app, "nd_quiet") is True  # 安静时段也起
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert said == ["nd_quiet"]
    monkeypatch.setattr(app.background, "paused", lambda: True)
    assert L._start(app, "nd_paused") is False  # 总暂停：照旧不起


# ---------- 默认只推前 10 个（用户 11-20）：「等你定」不过期，超出的不丢 ----------
def test_default_is_ten_and_the_rest_wait_without_expiring(app, monkeypatch):
    monkeypatch.undo()  # 去掉上面固定的 3：用真实默认值
    assert L.asks_max() == 10
    gids = hand_over(app, 12)
    assert [bool(card_of(app, g)) for g in gids] == [True] * 10 + [False] * 2  # 前 10 张发出，其余攒着
    for g in gids[10:]:  # 超出的不丢：目标照常「等你定」
        assert (goal(app, g)["loop"], goal(app, g)["loop_reason"], goal(app, g)["status"]) == ("finished", "last_step", "active")
    long_ago = now() - 400 * 86400  # 停了一年多也不过期、不被收起
    with app.db.write() as c:
        c.execute("UPDATE goals SET updated_at=? WHERE goal_id IN (%s)" % ",".join("?" * len(gids)), (long_ago, *gids))
    app.loops.retire_idle_imports(now() + 400 * 86400)
    assert all(goal(app, g)["status"] == "active" and goal(app, g)["loop_reason"] == "last_step" for g in gids)
    tick(app)
    assert not card_of(app, gids[10]) and L.asks_open(app) == 10  # 挂满：不再多发


def test_eleventh_goes_out_in_order_when_one_is_handled(app, monkeypatch):
    monkeypatch.undo()
    from pam.initiative import proactive_settings as ps

    from pam.initiative import quiet_hours

    monkeypatch.setattr(ps, "in_quiet", lambda at: False)  # undo 把 daytime 也撤了：补位走推送判定，不能随本机钟点进安静时段
    monkeypatch.setattr(quiet_hours, "in_quiet", lambda at: False)
    ps.update(app, {"budget": "many"})  # 软预算（Q12）也管这些卡：「正常」档 6 条/24 小时装不下 10 张在挂的，这里验的是挂满 10 的先后补位，用「多」档（12）
    gids = hand_over(app, 12)
    app.session_store.add_message(app.session_store.main_session_id(), "user", "这件先放着")  # 理了最新那一张
    assert L.asks_open(app) == 9
    tick(app)
    assert card_of(app, gids[10]) and not card_of(app, gids[11])  # 按停下的先后补一张
    assert L.asks_open(app) == 10
