# 事情属于哪件更大的事（pam.work_graph，docs/design/work-graph.md）：两张表、理会话时顺带问、闲时分批补、程序只核引的东西在不在、
# 他改过的不再动、接过来的目标跟着目录、接口里的整条链。假模型，中性假数据，不依赖钟点。
import asyncio
import json
import re

import pytest

from pam.store import db as pdb
from pam.base import design
from pam.mem import history_loop, work_graph as wg
from pam.store.db import new_id, now
from pam.mem.history_loop import ORIGIN, PRESET
from pam.tasking.loops import Round
from pam.entry.rpc import Rpc
from test_history_loop import add_session


def proj(app, key, name, last_at=None, goal=""):
    t = last_at or now()
    with app.db.write() as c:
        c.execute("INSERT INTO history_projects(project,name,goal,last_at,updated_at,device) VALUES(?,?,?,?,?,?)", (key, name, goal, t, t, wg._split(key)[0]))


def names(chain):
    return [n["name"] for n in chain]


def chain_of(app, kind, cid):
    return [names(c) for c in wg.snap(app).chains(kind, cid)]


def pulled(app, title, path, device=""):
    gid = app.goals.create(title)["goal_id"]
    app.loops.start(gid, done_when="做完", origin=ORIGIN, meta={"project": path, "device": device}, first="7d")
    return gid


@pytest.fixture
def seg(app, monkeypatch):
    """闲时归一小批单独跑：系统预设目标建好，拿一圈的句柄直接调 belong_step。"""
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    add_session(app, "/h/.tool/projects/a/s0.jsonl", "s0", "/p/seed", now() - 86400, "起个头", "做了一点。")
    app.loops.ensure_presets()
    g = app.db.one("SELECT * FROM goals WHERE preset=?", (PRESET,))
    assert g

    def rnd():
        return Round(app.loops, g["goal_id"], new_id("run"), "schedule", segment=wg.SEGMENT)

    return app, rnd


def batch_answer(name="记账应用", from_item="1"):
    """假模型：这一批全归到同一件新起的大事（名字出自第 from_item 项）。"""
    def fn(messages, role, tools):
        nums = re.findall(r"^### (\d+)（", messages[-1]["content"], re.M)
        return json.dumps({"new": [{"ref": "n1", "name": name, "what": "记每天花销的手机应用", "name_from": from_item}],
                           "items": [{"item": n, "belongs_to": ["n1"]} for n in nums], "same": []}, ensure_ascii=False)
    return fn


# ---------- 表 ----------
def test_tables_can_be_created_again_and_db_version_stays(app):
    nid = wg.add_node(app, "记账应用")
    wg.install(app)
    wg.install(app)
    assert wg.snap(app).nodes[nid]["name"] == "记账应用"
    assert app.db.one("PRAGMA user_version")["user_version"] == pdb.SCHEMA_VERSION  # 新表不升库版本
    assert wg.dir_key("mac1", "/p/x") == "node:mac1:/p/x" and wg.dir_key("", "/p/x") == "/p/x"


# ---------- 理会话时顺带问 ----------
async def test_reading_sessions_also_asks_where_it_belongs_in_the_same_call(app, fake_llm):
    t0 = now()
    add_session(app, "/h/.tool/projects/a/s1.jsonl", "s1", "/p/ledger", t0 - 3 * 86400, "加一个月度汇总页", "汇总页做了一半。")
    add_session(app, "/h/.tool/projects/b/s2.jsonl", "s2", "/p/ledger/wt-fix", t0 - 2.5 * 86400, "修导出的乱码", "改好了，还没测。")
    seen = []

    def first(messages, role, tools):
        seen.append(messages[-1]["content"])
        return json.dumps({"project": {"name": "ledger", "goal": "记账"}, "todos": [],
                           "belongs": {"to": ["n1"], "new": [{"ref": "n1", "name": "记账应用", "what": "记每天花销", "name_from": "会话 1"}]}}, ensure_ascii=False)

    fake_llm.responder = first

    class Rnd:
        stop = asyncio.Event()

    await history_loop._one_project(app, Rnd(), ("", "/p/ledger"), history_loop.sessions(app, project=("", "/p/ledger")), history_loop.Pull())
    assert len(fake_llm.calls) == 1 and "这个项目属于哪件更大的事" in seen[0]  # 同一次调用里问的，没多调
    assert chain_of(app, "dir", "/p/ledger") == [["记账应用"]]
    nid = wg.snap(app).by_name("记账应用")

    def second(messages, role, tools):
        seen.append(messages[-1]["content"])
        return json.dumps({"project": {"name": "wt-fix"}, "todos": [], "belongs": {"to": [nid, "wn_没有这件"], "new": []}}, ensure_ascii=False)

    fake_llm.responder = second
    await history_loop._one_project(app, Rnd(), ("", "/p/ledger/wt-fix"), history_loop.sessions(app, project=("", "/p/ledger/wt-fix")), history_loop.Pull())
    assert f"- {nid}：记账应用" in seen[1]  # 现有的大事给了它
    assert "它在这个目录里面：/p/ledger" in seen[1] and "那个目录已经归在：记账应用" in seen[1]  # 程序查到的事实给了它
    assert chain_of(app, "dir", "/p/ledger/wt-fix") == [["记账应用"]]  # 引的编号在的归上，不在的丢掉
    assert len(wg.snap(app).nodes) == 1

    # 已经归好的目录：下次理它的会话不再问
    add_session(app, "/h/.tool/projects/a/s3.jsonl", "s3", "/p/ledger", t0 - 2 * 86400, "接着做汇总页", "图表画好了。")
    await history_loop._one_project(app, Rnd(), ("", "/p/ledger"), history_loop.sessions(app, project=("", "/p/ledger")), history_loop.Pull())
    assert "这个项目属于哪件更大的事" not in seen[2]


async def test_answer_without_belongs_leaves_it_unsorted_and_asks_again_next_time(app, fake_llm):
    t0 = now()
    add_session(app, "/h/.tool/projects/a/s1.jsonl", "s1", "/p/notes", t0 - 86400, "整理读书笔记", "整理了三篇。")
    asked = []

    def fn(messages, role, tools):
        asked.append("这个项目属于哪件更大的事" in messages[-1]["content"])
        return json.dumps({"project": {"name": "notes"}, "todos": []}, ensure_ascii=False)

    fake_llm.responder = fn

    class Rnd:
        stop = asyncio.Event()

    for _ in range(2):
        await history_loop._one_project(app, Rnd(), ("", "/p/notes"), history_loop.sessions(app, project=("", "/p/notes")), history_loop.Pull())
    assert asked == [True, True] and not wg.snap(app).nodes
    assert wg.snap(app).looked("dir", "/p/notes") and chain_of(app, "dir", "/p/notes") == []


# ---------- 程序只核引的东西在不在 ----------
def test_settle_checks_only_that_references_exist(app):
    for k in ("/p/a", "/p/b", "/p/c", "/p/d"):
        proj(app, k, k[-1])
    items = {"1": ("dir", "/p/a"), "2": ("dir", "/p/b"), "3": ("dir", "/p/c"), "4": ("dir", "/p/d")}
    got = wg.settle(app, items, {
        "new": [{"ref": "x", "name": "记账应用", "what": "记花销", "name_from": "1"},
                {"ref": "y", "name": "凭空起的名字", "name_from": "9"},  # 出处不在这次输入里：不建
                {"ref": "z", "name": "", "name_from": "2"},  # 没名字：不建
                {"ref": "w", "name": "记账 应用", "name_from": "2"}],  # 和上面那件同名：并成一件
        "items": [{"item": "1", "belongs_to": ["x"]}, {"item": "2", "belongs_to": ["w", "y"]}, {"item": "3", "belongs_to": ["wn_没有"]}, {"item": "7", "belongs_to": ["x"]}],
    })
    sn = wg.snap(app)
    assert names(sn.nodes.values()) == ["记账应用"] and got == {"nodes": 1, "linked": 2, "left": 2, "merged": 0}
    assert chain_of(app, "dir", "/p/a") == chain_of(app, "dir", "/p/b") == [["记账应用"]]
    assert sn.looked("dir", "/p/c") and not sn.parents("dir", "/p/c")  # 引的大事不在：记下看过了，没归
    assert sn.looked("dir", "/p/d") and not sn.parents("dir", "/p/d")  # 回答里没提到的那一项也记下看过了


def test_links_never_loop_and_stop_at_max_depth(app):
    ids = [wg.add_node(app, f"第{i}层") for i in range(6)]
    for a, b in zip(ids[1:], ids):
        wg.link(app, "node", a, [b])
    sn = wg.snap(app)
    cap = int(wg.gpol("max_depth", 4))
    assert len(sn.path(ids[cap - 1])) == cap and not sn.parents("node", ids[cap])  # 超过最大层数的那一层没挂上
    assert not wg.link(app, "node", ids[0], [ids[2]])  # 往自己下面挂：不成环
    assert not wg.snap(app).parents("node", ids[0])
    assert not wg.link(app, "node", ids[1], [ids[1]]) and wg.snap(app).parents("node", ids[1]) == [ids[0]]  # 给的上层不合法：原来挂在哪还在哪


def test_same_pair_is_merged_and_children_follow(app):
    a, b = wg.add_node(app, "记账应用"), wg.add_node(app, "账本")
    proj(app, "/p/a", "a")
    proj(app, "/p/b", "b")
    wg.link(app, "dir", "/p/a", [a])
    wg.link(app, "dir", "/p/b", [b])
    got = wg.settle(app, {}, {"same": [[a, b], [a, "wn_没有"]]})
    sn = wg.snap(app)
    assert got["merged"] == 1 and list(sn.nodes) == [a] and sn.nodes[a]["aliases"] == ["账本"]
    assert chain_of(app, "dir", "/p/b") == [["记账应用"]] and sn.resolve(b) == a  # 并掉的编号还认得
    assert wg.add_node(app, "账本") == a  # 别的叫法也算同名


# ---------- 他改过的不再动 ----------
def test_what_he_renamed_or_moved_stays(app):
    a, b = wg.add_node(app, "记账应用"), wg.add_node(app, "读书笔记")
    gid = app.goals.create("补上导出功能")["goal_id"]
    wg.link(app, "goal", gid, [a])
    assert wg.rename(app, a, "我的小账本") == {"node_id": a, "merged": False}
    n = wg.snap(app).nodes[a]
    assert n["name"] == "我的小账本" and n["made_by"] == "user" and n["aliases"] == ["记账应用"]
    assert not wg.merge(app, a, b)  # 模型不能把他改过名的并掉
    wg.settle(app, {}, {"same": [[a, b]]})
    sn = wg.snap(app)
    assert list(sn.nodes) == [a] and sn.nodes[a]["name"] == "我的小账本"  # 真是同一件时，留下的是他起名的那件

    c = wg.add_node(app, "搬家")
    wg.move(app, gid, node_id=c)
    assert chain_of(app, "goal", gid) == [["搬家"]]
    assert not wg.link(app, "goal", gid, [a])  # 他挪过的，模型再归不动它
    wg.settle(app, {"1": ("goal", gid)}, {"items": [{"item": "1", "belongs_to": [a]}]})
    assert chain_of(app, "goal", gid) == [["搬家"]]

    wg.move(app, gid)  # 哪儿都不属于
    assert chain_of(app, "goal", gid) == [] and wg.snap(app).decided("goal", gid)
    assert not wg.pending(app, wg.snap(app))  # 也不再拿去问

    wg.move(app, gid, name="装修")  # 新起一件：名字是他定的
    sn = wg.snap(app)
    assert chain_of(app, "goal", gid) == [["装修"]] and sn.nodes[sn.by_name("装修")]["made_by"] == "user"
    with pytest.raises(KeyError):
        wg.move(app, gid, node_id="wn_没有")


def test_renaming_to_an_existing_name_merges_the_two(app):
    a, b = wg.add_node(app, "记账应用"), wg.add_node(app, "账本")
    g1, g2 = app.goals.create("补导出")["goal_id"], app.goals.create("修乱码")["goal_id"]
    wg.link(app, "goal", g1, [a])
    wg.link(app, "goal", g2, [b])
    assert wg.rename(app, b, "记账 应用") == {"node_id": a, "merged": True}
    sn = wg.snap(app)
    assert list(sn.nodes) == [a] and sn.nodes[a]["name"] == "记账 应用" and sn.nodes[a]["made_by"] == "user"
    assert chain_of(app, "goal", g1) == chain_of(app, "goal", g2) == [["记账 应用"]]
    with pytest.raises(ValueError):
        wg.rename(app, a, "  ")
    with pytest.raises(KeyError):
        wg.rename(app, "wn_没有", "x")


# ---------- 读：整条链 ----------
def test_pulled_goal_follows_its_directory_and_own_choice_wins(app):
    top, mid = wg.add_node(app, "记账应用", "记每天花销"), wg.add_node(app, "导出功能")
    wg.link(app, "node", mid, [top])
    proj(app, "node:mac1:/p/ledger/wt-fix", "wt-fix")
    wg.link(app, "dir", "node:mac1:/p/ledger/wt-fix", [mid])
    gid = pulled(app, "修导出的乱码", "/p/ledger/wt-fix", "mac1")
    other = app.goals.create("买菜")["goal_id"]
    assert wg.under(app, goal_id=gid) == {"under": [{"node_id": top, "name": "记账应用"}, {"node_id": mid, "name": "导出功能"}]}  # 从大到小
    assert wg.under(app, goal_id=other) == {} and wg.under(app, goal_id="g_没有") == {}

    side = wg.add_node(app, "周末练手")
    wg.link(app, "dir", "node:mac1:/p/ledger/wt-fix", [mid, side])  # 一个目录同时属于两件
    out = wg.under(app, goal_id=gid)
    assert names(out["under"]) == ["记账应用", "导出功能"] and [names(c) for c in out["under_also"]] == [["周末练手"]]

    wg.move(app, gid, node_id=side)  # 他自己挪过：不再跟着目录
    assert names(wg.under(app, goal_id=gid)["under"]) == ["周末练手"]
    wg.move(app, gid)
    assert wg.under(app, goal_id=gid) == {}

    assert [(g["path"], g["mine"]) for g in wg.groups(app)] == [(["周末练手"], False), (["记账应用"], False), (["记账应用", "导出功能"], False)]  # 同一件大事下面的挨着


def test_round_input_lists_each_level_with_whether_he_knows_the_name(app):
    top, mid = wg.add_node(app, "记账应用", "记每天花销的手机应用"), wg.add_node(app, "导出功能")
    wg.link(app, "node", mid, [top])
    gid = app.goals.create("修导出的乱码")["goal_id"]
    app.loops.start(gid, done_when="导出不乱码", first="7d")
    g = app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
    assert "（还没归到哪件更大的事下面）" in app.loops._round_text(g, Round(app.loops, gid, "r0", "schedule"))
    wg.link(app, "goal", gid, [mid])
    wg.rename(app, top, "小账本")
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)", (new_id("m"), "main", "user", "小账本这周能发吗", "{}", now()))
    text = app.loops._round_text(g, Round(app.loops, gid, "r1", "schedule"))
    lines = text.split("它属于哪件更大的事", 1)[1].split("\n")[1:3]
    assert lines[0].startswith("- 小账本：记每天花销的手机应用（名字是他定的；他在对话里提到过这个名字 1 次，最近一次 ")
    assert lines[1] == "- 导出功能（名字是 Familiar 归类时起的；他在对话里没提过这个名字）"


# ---------- 闲时分批补 ----------
async def test_backfill_goes_one_small_batch_per_round_with_a_gap(seg, fake_llm):
    app, rnd = seg
    t0 = now()
    for i in range(30):
        proj(app, f"/p/ledger/wt-{i:02d}", f"wt-{i:02d}", last_at=t0 - i)
    proj(app, "?unknown", "不知道在哪")  # 不知道在哪个目录的不问
    fake_llm.responder = batch_answer()
    size = int(wg.gpol("batch", 12))

    r = rnd()
    note = await wg.belong_step(app, r)
    assert len(fake_llm.calls) == 1 and note  # 一圈只调一次
    asked = fake_llm.calls[0]["messages"][-1]["content"]
    assert len(re.findall(r"^### \d+（", asked, re.M)) == size and "/p/ledger/wt-00" in asked and "?unknown" not in asked  # 最近有动静的在前
    assert len([1 for i in range(30) if chain_of(app, "dir", f"/p/ledger/wt-{i:02d}")]) == size
    cur = r.state["cursor"]
    gap = float(wg.gpol("gap_minutes", 10)) * 60
    assert cur["belong_next_at"] >= t0 + gap - 1 and r.wake_req and r.wake_req[0] == "at"  # 下一批至少隔这么久

    wait = rnd()
    assert await wg.belong_step(app, wait) == "" and len(fake_llm.calls) == 1  # 没到时间：不调模型
    assert wait.wake_req and abs(wait.wake_req[1] - cur["belong_next_at"]) < 1  # 到点再来

    for k in (2, 3):
        app.loops.save_state(r.goal_id, {"cursor": {"belong_next_at": 0}}, wg.SEGMENT)
        await wg.belong_step(app, rnd())
        assert len(fake_llm.calls) == k
    assert all(chain_of(app, "dir", f"/p/ledger/wt-{i:02d}") == [["记账应用"]] for i in range(30)) and len(wg.snap(app).nodes) == 1
    last = rnd()
    app.loops.save_state(r.goal_id, {"cursor": {"belong_next_at": 0}}, wg.SEGMENT)
    assert await wg.belong_step(app, last) == "" and len(fake_llm.calls) == 3 and last.wake_req is None  # 补完了：不再调，也不再定醒


async def test_backfill_gives_way_and_failed_batch_writes_nothing(seg, fake_llm, monkeypatch):
    app, rnd = seg
    for i in range(3):
        proj(app, f"/p/x{i}", f"x{i}")
    fake_llm.responder = batch_answer()

    r = rnd()
    r.lazy = True
    monkeypatch.setattr(app.background, "busy_ahead", lambda skip=None: True)  # 他在说话 / 有人在等的事在跑
    assert await wg.belong_step(app, r) == "" and not fake_llm.calls and r.gave_way
    assert not app.db.all("SELECT 1 AS x FROM work_links") and "belong_next_at" not in (r.state.get("cursor") or {})
    monkeypatch.setattr(app.background, "busy_ahead", lambda skip=None: False)

    def boom(messages, role, tools):
        raise RuntimeError("模型没答上")

    fake_llm.responder = boom
    r = rnd()
    assert await wg.belong_step(app, r) == ""  # 没答成：不往外抛，读会话那一段这一圈不记成出错
    assert not app.db.all("SELECT 1 AS x FROM work_links") and not wg.snap(app).nodes  # 什么都不落
    c1 = r.state["cursor"]
    assert c1["belong_fails"] == 1 and c1["belong_next_at"] > now() + 60
    app.loops.save_state(r.goal_id, {"cursor": {"belong_next_at": 0}}, wg.SEGMENT)
    r = rnd()
    await wg.belong_step(app, r)
    assert r.state["cursor"]["belong_fails"] == 2 and r.state["cursor"]["belong_next_at"] - now() > (c1["belong_next_at"] - now()) * 1.5  # 连着没答成：隔得更久

    fake_llm.responder = batch_answer()
    app.loops.save_state(r.goal_id, {"cursor": {"belong_next_at": 0}}, wg.SEGMENT)
    await wg.belong_step(app, rnd())
    assert all(chain_of(app, "dir", f"/p/x{i}") == [["记账应用"]] for i in range(3))


async def test_his_own_goals_are_asked_once_and_again_only_after_a_new_group_appears(seg, fake_llm):
    app, rnd = seg
    gid = app.goals.create("补上导出功能", "导出成表格")["goal_id"]
    sub = app.goals.create("子任务", parent_id=gid)["goal_id"]
    pulled(app, "接过来的事", "/p/ledger")
    assert not wg.pending(app, wg.snap(app))  # 一件大事都没有、也没有目录可归：不为几个目标单开一次调用
    wg.link(app, "goal", sub, [wg.add_node(app, "记账应用")])  # 有了一件大事
    asked = []

    def nothing(messages, role, tools):
        asked.append(messages[-1]["content"])
        return json.dumps({"new": [], "items": [{"item": "1", "belongs_to": []}], "same": []})

    fake_llm.responder = nothing
    await wg.belong_step(app, rnd())
    assert len(asked) == 1 and "补上导出功能" in asked[0] and "子任务" not in asked[0] and "接过来的事" not in asked[0]  # 只问他自己开的、最上面那一层的目标
    assert wg.snap(app).looked("goal", gid) and not wg.pending(app, wg.snap(app))  # 拿不准也算看过：不反复问

    wg.link(app, "goal", sub, [wg.add_node(app, "搬家")])  # 之后又有了新的大事：再看一次
    assert [x["id"] for x in wg.pending(app, wg.snap(app))] == [gid]
    await wg.belong_step(app, rnd())
    assert len(asked) == 2 and not wg.pending(app, wg.snap(app))


# ---------- 收拾 ----------
def test_sweep_and_forget(app):
    a, b = wg.add_node(app, "记账应用"), wg.add_node(app, "搬家")
    wg.rename(app, b, "搬家")  # 他定的名字：下面空了也留着
    proj(app, "/p/a", "a")
    gid = app.goals.create("补导出")["goal_id"]
    wg.link(app, "dir", "/p/a", [a])
    wg.link(app, "goal", gid, [b])
    assert wg.sweep(app) == 0
    with app.db.write() as c:
        c.execute("DELETE FROM history_projects")
        c.execute("DELETE FROM goals WHERE goal_id=?", (gid,))
    assert wg.sweep(app) == 1  # 下面什么都不剩、名字不是他定的那件删了
    assert list(wg.snap(app).nodes) == [b] and not app.db.all("SELECT 1 AS x FROM work_links")

    g2 = app.goals.create("订搬家公司")["goal_id"]
    wg.link(app, "goal", g2, [b])
    assert wg.forget_by(app, lambda text: "搬家" in text) == 1  # 让它忘掉这件事：整组删，下面的目标变回没分组
    assert not wg.snap(app).nodes and wg.under(app, goal_id=g2) == {}


def test_forget_also_looks_at_where_the_name_came_from(app):
    """名字的出处（模型引的那句输入）也是他的内容：写到要忘的事，这件大事和带着这句话的归属行一起删。"""
    top = wg.add_node(app, "记账应用")
    kid = wg.add_node(app, "导出", name_from="把导出的乱码修掉，周末给房东看")
    wg.link(app, "node", kid, [top], evidence={"from": "把导出的乱码修掉，周末给房东看"})
    gid = app.goals.create("修乱码")["goal_id"]
    wg.link(app, "goal", gid, [kid])
    assert wg.forget_by(app, lambda text: "房东" in text) == 1
    assert not wg.snap(app).nodes and not app.db.all("SELECT 1 AS x FROM work_links")  # 上面那件下面空了、名字不是他定的：跟着收拾掉
    proj(app, "/p/a", "a")
    wg.link(app, "dir", "/p/a", [wg.add_node(app, "搬家")])
    with app.db.write() as c:
        c.execute("DELETE FROM history_projects")  # 遗忘在这之前已经删了写到这件事的目录现状
    assert wg.forget_by(app, lambda text: False) == 0 and not wg.snap(app).nodes  # 没有哪件大事写到它，也收拾一遍


def test_deleting_what_a_tool_read_takes_its_groups_along(app):
    """数据源页删掉某个 AI 工具读到的内容（history_loop.forget_tool）：只由它撑着的目录、目标没了，归属行和空了的分组不留。"""
    gone, kept = wg.add_node(app, "记账应用"), wg.add_node(app, "搬家")
    wg.rename(app, kept, "搬家")
    with app.db.write() as c:
        c.execute("INSERT INTO history_projects(project, tools, updated_at) VALUES('/p/ledger', ?, ?)", (json.dumps(["工具甲"]), now()))
    wg.link(app, "dir", "/p/ledger", [gone])
    gid = pulled(app, "修导出的乱码", "/p/ledger")
    app.goals.add_update(gid, "从 工具甲 的会话里接过来", "工具甲 · /p/ledger · 2026-11-01 · 会话 s1", source="proactive")
    assert names(wg.under(app, goal_id=gid)["under"]) == ["记账应用"]
    out = history_loop.forget_tool(app, "工具甲")
    assert out["goals_removed"] == 1 and out["projects_kept"] == 0
    assert list(wg.snap(app).nodes) == [kept] and not app.db.all("SELECT 1 AS x FROM work_links")  # 他自己起名的那组留着


def test_groups_go_with_export_and_restore_and_are_removed_on_reset(app, tmp_path):
    """归类是从他的内容归纳出来的，还带着他改过的名字和归属：导出带上、恢复照包里的换、重置删干净（data_controls 按用户数据处理）。"""
    import sqlite3
    import zipfile

    import pam.datalife.data_controls as dc

    app.session_store.main_session_id()
    top = wg.add_node(app, "记账应用")
    wg.rename(app, top, "小账本")  # 他改过的名字
    gid = app.goals.create("修导出的乱码")["goal_id"]
    wg.move(app, gid, node_id=top)  # 他挪过的归属
    out = tmp_path / "e.zip"
    dc.build_archive(app, out)
    with zipfile.ZipFile(out) as z:
        (tmp_path / "p.db").write_bytes(z.read("pam.db"))
    c = sqlite3.connect(tmp_path / "p.db")
    try:
        assert c.execute("SELECT name, made_by FROM work_nodes").fetchall() == [("小账本", "user")]
        assert c.execute("SELECT child_kind, child_id, parent_id, basis FROM work_links").fetchall() == [("goal", gid, top, "user")]
    finally:
        c.close()
    dc.wipe(app)
    assert not app.db.all("SELECT 1 AS x FROM work_nodes") and not app.db.all("SELECT 1 AS x FROM work_links")
    assert wg.groups(app) == []
    dc.apply_archive(app, out)
    assert names(wg.under(app, goal_id=gid)["under"]) == ["小账本"] and [g["mine"] for g in wg.groups(app)] == [True]


# ---------- 接口 ----------
async def test_rpc_goals_carry_chain_and_group_rename_move(app):
    rpc = Rpc(app, background=lambda c: None)
    top = wg.add_node(app, "记账应用", "记每天花销")
    proj(app, "/p/ledger", "ledger")
    wg.link(app, "dir", "/p/ledger", [top])
    g1 = pulled(app, "修导出的乱码", "/p/ledger")
    g2 = app.goals.create("买菜")["goal_id"]
    out = await rpc.call("goals.list", {}, None)
    by = {g["goal_id"]: g for g in out["goals"]}
    assert by[g1]["under"] == [{"node_id": top, "name": "记账应用"}] and "under" not in by[g2]
    assert out["groups"] == [{"node_id": top, "name": "记账应用", "what": "记每天花销", "path": ["记账应用"], "mine": False}]
    assert (await rpc.call("goals.get", {"goal_id": g1}, None))["goals"][0]["under"] == by[g1]["under"]  # 接过来的目标跟着它的目录

    got = await rpc.call("goals.group.rename", {"node_id": top, "name": "小账本"}, None)
    assert got["node_id"] == top and got["merged"] is False and got["groups"][0]["name"] == "小账本" and got["groups"][0]["mine"] is True

    got = await rpc.call("goals.group.move", {"goal_id": g2, "node_id": top}, None)
    assert got["goals"][0]["goal_id"] == g2 and names(got["goals"][0]["under"]) == ["小账本"]
    got = await rpc.call("goals.group.move", {"goal_id": g2, "name": "家里的事"}, None)
    assert names(got["goals"][0]["under"]) == ["家里的事"] and sorted(g["name"] for g in got["groups"]) == ["家里的事", "小账本"]
    got = await rpc.call("goals.group.move", {"goal_id": g2}, None)
    assert "under" not in got["goals"][0]

    from pam.base.rpc_base import RpcError

    with pytest.raises(RpcError):
        await rpc.call("goals.group.move", {"goal_id": g2, "node_id": "wn_没有"}, None)
    with pytest.raises(RpcError):
        await rpc.call("goals.group.rename", {"node_id": "wn_没有", "name": "x"}, None)
    with pytest.raises(RpcError):
        await rpc.call("goals.group.rename", {"node_id": top, "name": " "}, None)
    add_session(app, "/h/.tool/projects/a/s0.jsonl", "s0", "/p/seed", now() - 86400, "起个头", "做了一点。")
    app.loops.ensure_presets()
    sysg = app.db.one("SELECT goal_id FROM goals WHERE preset=?", (PRESET,))
    with pytest.raises(RpcError):  # Familiar 自己在做的事不放进分组
        await rpc.call("goals.group.move", {"goal_id": sysg["goal_id"], "node_id": top}, None)
    with pytest.raises(RpcError) as ei:  # 没有这个目标：和别的 goals.* 一样由分发处回 not_found
        await rpc.call("goals.group.move", {"goal_id": "g_没有", "node_id": top}, None)
    assert ei.value.code == "not_found"
    assert rpc.has("goals.group.rename") and rpc.has("goals.group.move")


async def test_chat_history_messages_of_a_goal_carry_the_chain(app):
    rpc = Rpc(app, background=lambda c: None)
    top, mid = wg.add_node(app, "记账应用"), wg.add_node(app, "导出功能")
    wg.link(app, "node", mid, [top])
    gid, plain = app.goals.create("修导出的乱码")["goal_id"], app.goals.create("买菜")["goal_id"]
    wg.link(app, "goal", gid, [mid])
    t = now()
    with app.db.write() as c:
        for i, (text, meta) in enumerate([("乱码修好了。", {"source": "goal_loop", "goal_id": gid}), ("菜买了。", {"source": "goal_loop", "goal_id": plain}), ("好的。", {})]):
            c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                      (new_id("m"), "main", "assistant", text, json.dumps(meta), t + i))
    msgs = {m["text"]: m for m in (await rpc.call("chat.history", {"session_id": "main"}, None))["messages"] if m["role"] == "assistant"}
    assert msgs["乱码修好了。"]["under"] == [{"node_id": top, "name": "记账应用"}, {"node_id": mid, "name": "导出功能"}]
    assert "under" not in msgs["菜买了。"] and "under" not in msgs["好的。"]

    p = design.design_dir() / "policies" / "features.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("work_graph = false\n", encoding="utf-8")
    design._cache.pop(p, None)
    msgs = {m["text"]: m for m in (await rpc.call("chat.history", {"session_id": "main"}, None))["messages"] if m["role"] == "assistant"}
    assert "under" not in msgs["乱码修好了。"]  # 总开关关着：接口回到没有这一层的样子
    out = await rpc.call("goals.list", {}, None)
    assert out["groups"] == [] and all("under" not in g for g in out["goals"])
