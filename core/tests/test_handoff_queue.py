# 接过来的事（T-078 + 用户 11-12 11:53 返工）：从别的 AI 工具会话里理出来的事先进后台候选（history_candidates），不进目标页；
# 同时在做的最多 loop.handoff_running_max 个，按项目最近有动静的先、从候选里取项目已停够 idle_hours 的建成目标开做，做完 / 交出 / 停下就补下一个；
# 只看真停下的顶层会话（子会话、程序派出去的归父会话），同一项目合成一个候选；会话、项目、候选、目标都记设备，移除设备一起收起；
# 升级迁移把没开工的、超出名额的接过来的目标收回候选（幂等，数据不删，轮到时原样重开）。假模型 / 不跑真回合；时间都从同一个 now() 往前挪。
import asyncio
import json

import pytest

from pam.mem import history_loop as H
from pam.agent_ingest import parse
from pam.store.db import new_id, now
from pam.mem.history_loop import ORIGIN, install
from pam.entry.rpc import Rpc

DAY = 86400


@pytest.fixture
def hist(app, monkeypatch):
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    install(app)
    return app


def add_session(app, path, sid, cwd, ts, closed=1, **extra):
    st = {"sid": sid, "cwd": cwd, "title": f"会话 {sid}", "turns": 2, "last_ts": ts, **extra}
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (path, "claude", "claude", 10, ts, 10, json.dumps(st, ensure_ascii=False), closed, ts, ts))


def src(sid="s1", device="", ts=None):
    return {"tool": "Claude Code", "ts": ts or now() - 2 * DAY, "sid": sid, "project": "", "device": device, "files": []}


def todo(title, **kw):
    return {"title": title, "missing": f"{title}还差一点", "done_when": f"{title}做完", **kw}


def handoffs(app):
    return [g["goal_id"] for g in app.loops.handoffs()]


def row(app, gid):
    return app.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))


def cfg(app, gid):
    return json.loads(row(app, gid)["loop_cfg"] or "{}")


def test_candidates_not_goals_same_project_merges_and_device_kept(hist):
    app = hist
    t0 = now()
    H.enqueue(app, "", "/p/a", "a", todo("补测试"), src(), t0 - 2 * DAY)
    H.enqueue(app, "", "/p/a", "a", todo("写文档"), src(), t0 - 2 * DAY)
    H.enqueue(app, "", "/p/a", "a", todo("补测试"), src(), t0 - 2 * DAY)  # 同一件事不重复记
    H.enqueue(app, "mac2", "/p/a", "a", todo("补测试"), src(device="mac2"), t0 - 2 * DAY)  # 别的设备上同名目录：另一个项目
    assert not [g for g in app.goals.list("active") if g["title"] in ("补测试", "写文档")]  # 不进目标页
    rows = app.db.all("SELECT * FROM history_candidates ORDER BY device")
    assert [(r["project"], r["device"]) for r in rows] == [("/p/a", ""), ("node:mac2:/p/a", "mac2")]
    assert [x["title"] for x in json.loads(rows[0]["items"])] == ["写文档", "补测试"]
    assert H.candidates(app) == 2


def test_refill_cap_rank_idle_and_release(hist, monkeypatch):
    app = hist
    t0 = now()
    for i in range(5):
        add_session(app, f"/h/{i}.jsonl", f"s{i}", f"/p/{i}", t0 - (5 - i) * DAY)  # /p/4 最近有动静
        H.enqueue(app, "", f"/p/{i}", f"p{i}", todo(f"事 {i}"), src(f"s{i}"), t0 - (5 - i) * DAY)
    add_session(app, "/h/live.jsonl", "live", "/p/live", t0 - 3600, closed=0)  # 还在跑的项目
    H.enqueue(app, "", "/p/live", "live", todo("正在做的事"), src("live"), t0 + 3600)  # 打分最高，但项目刚有动静
    for i in range(5):
        app.loops.start(app.goals.create(f"他自己的 {i}")["goal_id"], done_when="x", first="7d")  # 他自己开的不挡接过来的

    up = H.refill(app)
    assert [row(app, g)["title"] for g in up] == ["事 4", "事 3", "事 2"]  # 同时最多 3 件，项目最近有动静的先；还在动的项目不接
    assert H.refill(app) == [] and H.candidates(app) == 3
    c = cfg(app, up[0])
    assert c["origin"] == ORIGIN and c["project"] == "/p/4" and c["device"] == "" and "事 4做完" in c["done_when"]
    told = app.db.one("SELECT * FROM proactive_exits WHERE goal_id=? AND kind='handoff_goal'", (up[0],))
    assert told and told["button_action"] == "undo" and "排在第" not in told["did"]

    app.loops.pause(up[0], "user")  # 停下：让出名额，补下一个
    assert [row(app, g)["title"] for g in H.refill(app)] == ["事 1"]
    app.goals.update(up[1], status="completed")  # 做完：同样补
    assert [row(app, g)["title"] for g in H.refill(app)] == ["事 0"]
    assert H.refill(app) == [] and H.candidates(app) == 1  # 只剩还在动的那个

    with app.db.write() as c:  # pull=false（止血开关）时一件都不开
        c.execute("UPDATE goals SET status='completed' WHERE goal_id IN (%s)" % ",".join("?" * len(handoffs(app))), handoffs(app))
    real = H.hpol
    monkeypatch.setattr(H, "hpol", lambda k, d: False if k == "pull" else real(k, d))
    assert H.refill(app) == []


async def test_tick_refills_and_undo_never_pulls_again(hist, fake_llm, monkeypatch):
    app = hist
    import pam.initiative.proactive_settings as ps
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)

    async def turn(text, **kw):
        return {"status": "nothing_to_do", "text": "", "reason": "没变"}

    monkeypatch.setattr(app.agent, "run_turn", turn)
    t0 = now()
    H.enqueue(app, "", "/p/app", "app", todo("补上登录页的测试"), src(), t0 - 2 * DAY)
    await app.loops.tick(t0 + 1)
    while ts := [t for t in app.loops.running if not t.done()]:  # 只等还没结束的：刚结束还没拿掉的再 gather 会当场返回、原地空转
        await asyncio.gather(*ts, return_exceptions=True)
    gid = handoffs(app)[0]
    assert row(app, gid)["title"] == "补上登录页的测试"
    item = app.db.one("SELECT * FROM proactive_exits WHERE goal_id=? AND kind='handoff_goal'", (gid,))
    await app.proactive_exits.act(item["item_id"], "undo")
    assert row(app, gid)["status"] == "retired" and row(app, gid)["loop"] == "finished"
    assert H._norm("补上登录页的测试") in H._dropped(app)

    add_session(app, "/h/s1.jsonl", "s1", "/p/app", t0 - 2 * DAY)
    fake_llm.responder = lambda m, r, t: json.dumps({"project": {"name": "app"}, "todos": [{"title": "补上登录页的测试", "session": "1", "still_cares": True}]},
                                                    ensure_ascii=False)
    tally = H.Pull()

    class Rnd:
        stop = asyncio.Event()

    await H._one_project(app, Rnd(), ("", "/p/app"), H.sessions(app, project=("", "/p/app")), tally)
    assert tally.pulled == 0 and tally.noted == 1 and H.candidates(app) == 0  # 撤销过的同一件事不再拉，只记进项目现状


def test_only_settled_top_level_sessions(hist):
    app = hist
    t0 = now()
    add_session(app, "/h/old.jsonl", "old", "/p/a", t0 - 2 * DAY)
    add_session(app, "/h/fresh.jsonl", "fresh", "/p/a", t0 - 3600)  # 刚结束：不看
    add_session(app, "/h/child.jsonl", "child", "/p/a", t0 - 3 * DAY, parent="old")  # 子 agent：归父会话
    add_session(app, "/h/sdk.jsonl", "sdk", "/p/a", t0 - 3 * DAY, spawned="sdk")  # 程序派出去的
    add_session(app, "node:mac1:/h/m.jsonl", "m", "/p/a", t0 - 2 * DAY)
    got = H.sessions(app, limit=10)
    assert sorted(s["sid"] for s in got) == ["m", "old"]
    assert next(s for s in got if s["sid"] == "m")["device"] == "mac1"
    assert [s["sid"] for s in H.sessions(app, project=("mac1", "/p/a"))] == ["m"]
    assert H.last_activity(app, "", "/p/a") == pytest.approx(t0 - 3600)
    assert H._next_settle(app, None) == pytest.approx(t0 - 3600 + DAY + 60)

    st: dict = {}
    parse.parse_line("claude", {"type": "user", "entrypoint": "sdk-cli", "sessionId": "x", "message": {"role": "user", "content": "hi"}}, st)
    assert st["spawned"] == "sdk"
    st = {}
    parse.parse_line("codex", {"type": "session_meta", "payload": {"id": "c", "source": {"subagent": {"thread_spawn": {"parent_thread_id": "p1"}}}}}, st)
    assert st["parent"] == "p1"
    st = {}
    parse.parse_line("codex", {"type": "session_meta", "payload": {"id": "e", "originator": "codex_exec", "source": "exec"}}, st)
    assert st["spawned"] == "exec"
    st = {}
    parse.parse_line("codex", {"type": "session_meta", "payload": {"id": "v", "originator": "Codex Desktop", "source": "vscode"}}, st)
    assert "spawned" not in st and "parent" not in st


def _old_goal(app, title, project, sid, created):
    """升级前的样子：直接建成目标、开着 loop，说明里写着项目路径和会话号，loop_cfg 里没有 project / device。"""
    desc = f"要做什么：{title}\n项目路径：{project}（这是你那份，我只读不改）\n出处：Claude Code · {project} · 2026-11-10 · 会话 {sid}"
    gid = app.goals.create(title, f"{title}还差", desc)["goal_id"]
    app.loops.start(gid, done_when=f"做完{title}", origin=ORIGIN)
    with app.db.write() as c:
        c.execute("UPDATE goals SET created_at=? WHERE goal_id=?", (created, gid))
    return gid


def _ran(app, gid, code="partial"):
    with app.db.write() as c:
        c.execute("INSERT INTO goal_loop_runs(run_id, goal_id, trigger, status, reason_code, started_at, finished_at) VALUES(?,?,?,?,?,?,?)",
                  (new_id("run"), gid, "schedule", "succeeded", code, now() - 3600, now() - 3000))
        c.execute("UPDATE goals SET loop_state=? WHERE goal_id=?", (json.dumps({"progress": f"{gid} 做到一半"}), gid))


def test_recall_migration_idempotent_and_reopen(hist, monkeypatch):
    app = hist
    t0 = now()
    app.db.kv_set(H.RECALL_KV, None)
    for i in range(6):
        add_session(app, f"node:mac1:/h/w{i}.jsonl", f"w{i}", f"/p/w{i}", t0 - (10 - i) * DAY)  # /p/w5 最近有动静
    add_session(app, "/h/n.jsonl", "n", "/p/n", t0 - 20 * DAY)
    working = [_old_goal(app, f"在做 {i}", f"/p/w{i}", f"w{i}", t0 - 5 * DAY) for i in range(6)]
    for g in working:
        _ran(app, g)
    idle = [_old_goal(app, f"没开工 {i}", "/p/n", "n", t0 - 5 * DAY) for i in range(3)]  # 同一项目：并成一个候选
    _ran(app, idle[0], code="quiet")  # 只空跑过：不算开工
    spoke = _old_goal(app, "他说过话", "/p/n", "n", t0 - 5 * DAY)
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id, session_id, role, content, meta, created_at) VALUES(?,?,?,?,?,?)",
                  (new_id("m"), row(app, spoke)["thread_session_id"], "user", "这个先别做", json.dumps({"origin": "chat"}), t0))
        c.execute("INSERT INTO messages(message_id, session_id, role, content, meta, created_at) VALUES(?,?,?,?,?,?)",
                  (new_id("m"), row(app, idle[1])["thread_session_id"], "user", "[运行时] 系统插的", json.dumps({"hidden": True}), t0))
    made = _old_goal(app, "有产物", "/p/n", "n", t0 - 5 * DAY)
    app.artifacts.create("草稿", "内容", session_id=row(app, made)["thread_session_id"])
    handed = _old_goal(app, "交给你了", "/p/n", "n", t0 - 5 * DAY)
    app.loops.stop(handed, "done")
    mine = app.goals.create("他自己建的")["goal_id"]
    app.loops.start(mine, done_when="x")

    out = H.recall(app)
    assert out == {"recalled": 6, "kept": 6, "candidates": 4}
    kept = [g for g in working if row(app, g)["status"] == "active"]
    assert kept == working[3:]  # 在做的按项目最近有动静的留前 3 个
    for g in (spoke, made, handed, mine):
        assert row(app, g)["status"] == "active"  # 说过话的、有产物的、已交给他的、他自己的：不动
    for g in working[:3] + idle:
        r = row(app, g)
        assert r["status"] == "retired" and r["loop"] == "finished" and r["loop_reason"] == "recalled" and cfg(app, g)["recalled"]
        assert r["loop_state"] or g in idle  # 工作状态留着
    assert cfg(app, working[5])["device"] == "mac1" and cfg(app, working[5])["project"] == "/p/w5"  # 老目标补记设备和项目
    n = app.db.one("SELECT * FROM history_candidates WHERE path='/p/n'")
    assert [x["goal_id"] for x in json.loads(n["items"])] == idle and n["goal_id"] == idle[0]
    w = app.db.one("SELECT * FROM history_candidates WHERE path='/p/w2'")
    assert w["device"] == "mac1" and "做到一半" in w["progress"]
    assert not H._norm("没开工 0") in H._dropped(app)  # 收回的不算他放弃的
    assert [g["goal_id"] for g in app.goals.list("active") if (g.get("origin") == ORIGIN)].count(idle[0]) == 0

    assert H.recall(app) == {"recalled": 0, "kept": 0, "candidates": 0}  # 再跑不重复
    assert app.db.one("SELECT COUNT(*) AS n FROM history_candidates")["n"] == 4

    assert H.refill(app) == []  # 留着的 5 个（在做的 3 个 + 说过话的、有产物的）都还开着：没有空位
    for g in (working[5], spoke, made):
        app.loops.pause(g, "user")
    up = H.refill(app)
    assert up == [working[2]]  # 轮到了：原样重开收回的那个目标，不另建
    r = row(app, working[2])
    assert r["status"] == "active" and r["loop"] == "active" and not cfg(app, working[2]).get("recalled")
    assert json.loads(r["loop_state"])["progress"].endswith("做到一半")


async def test_drop_device_folds_candidates_and_goals(hist):
    app = hist
    t0 = now()
    with app.db.write() as c:
        c.execute("INSERT INTO devices(node_id, platform, display_name, created_at) VALUES(?,?,?,?)", ("macF", "macos", "朋友的 Mac", t0))
    H.enqueue(app, "macF", "/p/f", "f", todo("朋友的事"), src(device="macF"), t0 - 2 * DAY)
    H.enqueue(app, "macF", "/p/g", "g", todo("朋友的另一件"), src(device="macF"), t0 - 3 * DAY)
    H.enqueue(app, "", "/p/mine", "mine", todo("我的事"), src(), t0 - 4 * DAY)
    up = H.refill(app)
    assert len(up) == 3
    friend = next(g for g in up if row(app, g)["title"] == "朋友的事")
    assert cfg(app, friend)["device"] == "macF" and "朋友的 Mac" in row(app, friend)["description"]
    with app.db.write() as c:
        c.execute("UPDATE history_candidates SET status='queued', goal_id=NULL WHERE path='/p/g'")  # 让一件留在候选里
        c.execute("UPDATE goals SET status='completed' WHERE title='朋友的另一件'")
    app.auth.remove_device("macF")
    assert row(app, friend)["status"] == "retired" and row(app, friend)["loop"] == "finished"
    assert app.db.one("SELECT status FROM history_candidates WHERE path='/p/g'")["status"] == "removed"
    mine = next(g for g in up if row(app, g)["title"] == "我的事")
    assert row(app, mine)["status"] == "active" and H.candidates(app) == 0
    assert H._norm("朋友的事") in H._dropped(app)


async def test_api_origin_and_candidates(hist):
    app = hist
    mine = app.goals.create("自己的")["goal_id"]
    theirs = app.goals.create("接过来的")["goal_id"]
    app.loops.start(theirs, done_when="做完", origin=ORIGIN, meta={"project": "/p/a", "device": ""})
    H.enqueue(app, "", "/p/b", "b", todo("还没开做"), src(), now() - 2 * DAY)
    out = {g["goal_id"]: g for g in (await Rpc(app, background=lambda c: None).call("goals.list", {}, None))["goals"]}
    assert out[mine]["origin"] is None and out[theirs]["origin"] == ORIGIN
    assert out[theirs]["loop"]["origin"] == ORIGIN and "queue" not in out[theirs]["loop"]
    assert "还没开做" not in [g["title"] for g in out.values()]
    bg = await Rpc(app, background=lambda c: None).call("background.status", {}, None)
    assert next(x for x in bg["loops"] if x["goal_id"] == theirs)["origin"] == ORIGIN and bg["candidates"] == 1


# ---- 11-15 sunny 第二轮：卡片标题里不出现本机路径 ----
QODER = r"C:\Users\anyut\Documents\Qoder\2026-10-06\a5c4c19e"


def test_project_name_never_a_bare_path():
    assert H.project_name(QODER, QODER, "Qoder") == "Qoder 里的项目"  # 日期、哈希目录不是名字
    assert H.project_name(QODER, QODER, "Qoder", "en") == "A Qoder project"
    assert H.project_name(r"C:\Users\a\code\muse", "", "Qoder") == "muse"  # 模型把路径当名字：取最后一段
    assert H.project_name("/Users/a/code/muse/", "", "Claude Code") == "muse"
    assert H.project_name("", "/Users/a/work/pam", "Claude Code") == "pam"  # 没名字：用目录名
    assert H.project_name("Familiar 安装", "/x/y", "Qoder") == "Familiar 安装"  # 正常名字不动
    assert H.project_name("", "", "Codex") == "Codex 里的项目"


def test_project_names_keep_balanced_parentheses():
    for raw, expected in (
        ("Familiar（/tmp/familiar-064-shell）", "Familiar（familiar-064-shell）"),
        ("文档（/tmp/foo）与界面（/tmp/bar）", "文档（foo）与界面（bar）"),
        (r"Site (C:\work\versions)", "Site (versions)"),
        ("/tmp/项目（桌面 (Mac/Linux)）", "项目（桌面 (Mac/Linux)）"),
        ("versions）", "versions"),
        ("ABC (v2)", "ABC (v2)"),
        ("项目（" + "测" * 60 + "）", "项目…"),
    ):
        assert H.project_name(raw, "", "Codex") == expected


def test_project_goal_summary_and_title_are_clipped_at_source(hist):
    name = "Cindy Workspace Maintenance (Unified Memory & Skill Tidy)"
    first = "执行 Cindy Workspace 的记忆与技能整理维护"
    for title, missing in [(first, "通过结论。 ；"), ("补测试", "三处实改；"), ("复核", "均未完成."), ("重跑", "需要改用" + "甲" * 210)]:
        H.enqueue(hist, "", "/p/cindy", name, todo(title, missing=missing), src(), now() - 2 * DAY)
    [gid] = H.refill(hist)
    goal = row(hist, gid)
    assert goal["title"] == (name + "：" + first)[:79] + "…"
    assert goal["summary"].startswith("通过结论；三处实改；均未完成；需要改用")
    assert goal["summary"].endswith("…") and len(goal["summary"]) == 200
    assert "。；" not in goal["description"]


def test_project_goal_does_not_cut_inside_nested_parentheses(hist):
    title = "修复" + "甲" * 70 + "（说明 (Windows/Linux)）后发布"
    H.enqueue(hist, "", "/p/a", "a", todo(title, missing="乙" * 196 + "(说明（示例）)"), src(), now() - 2 * DAY)
    [gid] = H.refill(hist)
    goal = row(hist, gid)
    assert goal["title"] == "修复" + "甲" * 70 + "…"
    assert goal["summary"] == "乙" * 196 + "…"


async def test_project_goal_old_text_is_corrected_only_when_it_matches_candidate(hist):
    name = "versions）"
    first = "确认常见问题区块的删除范围"
    for title, missing in [(first, "均未完成。"), ("复核", "需要改用" + "甲" * 220)]:
        H.enqueue(hist, "", "/p/site", name, todo(title, missing=missing), src(), now() - 2 * DAY)
    [gid] = H.refill(hist)
    old_title = f"{name}：{first} 等 2 件"
    old_summary = ("均未完成。；需要改用" + "甲" * 220)[:200]
    with hist.db.write() as c:
        c.execute("UPDATE goals SET title=?, summary=? WHERE goal_id=?", (old_title, old_summary, gid))
    rpc = Rpc(hist, background=lambda c: None)
    for method, params in [("goals.list", {"view": "lite"}), ("goals.get", {"goal_id": gid})]:
        goal = next(g for g in (await rpc.call(method, params, None))["goals"] if g["goal_id"] == gid)
        assert goal["title"] == f"versions：{first} 等 2 件"
        assert goal["summary"] == ("均未完成；需要改用" + "甲" * 220)[:199] + "…"
    assert row(hist, gid)["title"] == old_title
    hist.goals.update(gid, title="手" * 80, summary="写" * 200)
    assert hist.goals.get(gid)["title"] == "手" * 80
    assert hist.goals.get(gid)["summary"] == "写" * 200


@pytest.mark.parametrize("length", [80, 81])
def test_project_goal_old_title_at_limit_requires_actual_truncation(hist, length):
    name = "Cindy Workspace Maintenance (Unified Memory & Skill Tidy)"
    first = "甲" * (length - len(name + "： 等 2 件"))
    for title in (first, "复核"):
        H.enqueue(hist, "", "/p/test", name, todo(title), src(), now() - 2 * DAY)
    [gid] = H.refill(hist)
    full = f"{name}：{first} 等 2 件"
    with hist.db.write() as c:
        c.execute("UPDATE goals SET title=? WHERE goal_id=?", (full[:80], gid))
    assert hist.goals.get(gid)["title"] == (full if length == 80 else full[:79].rstrip() + "…")


def test_clean_title_strips_embedded_paths_only():
    assert H.clean_title(rf"{QODER}：完成 FM24 加载验证") == "完成 FM24 加载验证"
    assert H.clean_title(r"修 C:\Users\a\code\muse\src\app.ts 的崩溃") == "修 app.ts 的崩溃"
    assert H.clean_title("补测试 / 写文档 a/b/c 都行") == "补测试 / 写文档 a/b/c 都行"  # 不是路径的斜杠不碰
    assert H.clean_title(QODER) == QODER  # 只剩路径：宁可原样也不给空标题


def test_started_goal_and_card_use_project_name_not_path(hist):
    app = hist
    t0 = now()
    add_session(app, "/h/q.jsonl", "q1", QODER, t0 - 3 * DAY)
    for t in ("完成 FM24 加载验证", "补测试"):
        H.enqueue(app, "", QODER, QODER, todo(t), {**src("q1"), "tool": "Qoder"}, t0 - 3 * DAY)
    [gid] = H.refill(app)
    title = row(app, gid)["title"]
    assert QODER not in title and "C:\\" not in title and title.startswith("Qoder 里的项目：")
    told = app.db.one("SELECT * FROM proactive_exits WHERE goal_id=? AND kind='handoff_goal'", (gid,))
    assert told and "C:\\" not in told["seen"] and "Qoder" in told["seen"]
