# 系统预设目标「跟上你在做的事」（pam.history_loop）：其他 AI 工具的会话 → 项目现状 + 没做完的事；模型判断还在乎的进后台候选（项目多久没动由它看，G-06），轮到了才建成目标开 loop，
# 同一件事并到已有目标，后来做完的不拉，早就不动的项目只记现状；没有会话的用户看不到这一段；读完了不空跑。假模型，不依赖钟点。
import asyncio
import json
import sqlite3
import threading
from datetime import datetime
from types import SimpleNamespace

import pytest

from pam.base import design
from pam.mem import history_loop
from pam.model import model_gate
from pam.store.db import now
from pam.mem.history_loop import ORIGIN, PRESET, install, projects, refill
from pam.tasking.loops import Round


@pytest.fixture
def hist(app, monkeypatch):
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    install(app)
    return app


def _split_node(path):
    """node:<device>:<本机路径> → (设备, 本机路径)；不带 node: 前缀是本机记录，设备为 None。"""
    if path.startswith("node:"):
        parts = path.split(":", 2)
        if len(parts) == 3 and parts[1]:
            return parts[1], parts[2]
    return None, path


def add_session(app, path, sid, cwd, ts, title, tail):
    device, bare = _split_node(path)
    st = {"sid": sid, "cwd": cwd, "title": title, "turns": 2, "last_ts": ts, "files": [f"{cwd}/login.tsx"]}
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (path, "claude", "claude", 10, ts, 10, json.dumps(st, ensure_ascii=False), 1, ts, ts))
    obs = {"source": "agent:claude", "kind": "agent.transcript", "observed_at": ts,
           # sink._item 会给裸路径补 file://，raw_ref 按本机路径写，避免重复协议头
           "raw_ref": f"{bare}#seg0.0",
           "text": f"Claude Code · {cwd} · 会话 {sid}\n\n[user] {title}\n\n[assistant] {tail}", "content_hash": f"h-{sid}"}
    if device:  # 本机记录不带 device_id（None 即本机语义）
        obs["device_id"] = device
    app.agent_ingest.sink([obs])


def answer(messages, role, tools):
    text = messages[-1]["content"]
    if "/p/app" in text:
        gid = text.split("- ", 1)[1].split("：", 1)[0]  # 现有目标「写 README」的 id
        return json.dumps({"project": {"name": "app", "goal": "做登录页", "progress": "按钮改好了", "blocker": "测试没过", "next": "补测试"},
                           "todos": [{"title": "补上登录页的测试", "what": "给 login.tsx 写测试", "done": "按钮改好了", "missing": "测试",
                                      "done_when": "测试通过", "files": ["/p/app/login.tsx"], "session": "1", "still_cares": True},
                                     {"title": "把旧接口删掉", "session": "1", "done_elsewhere": True, "still_cares": True},
                                     {"title": "写 README", "session": "1", "same_as": gid, "still_cares": True, "missing": "安装说明"}]},
                          ensure_ascii=False)
    # 项目两个月没动：还值不值得接由这一步的模型看「最后一次有动静」判断（G-06），这里它判断不在乎了
    return json.dumps({"project": {"name": "old", "goal": "迁库"}, "todos": [{"title": "迁移数据库", "session": "1", "still_cares": False}]}, ensure_ascii=False)


async def spin(app, at):
    n = await app.loops.tick(at)
    while ts := [t for t in app.loops.running if not t.done()]:  # 只等还没结束的：刚结束还没拿掉的再 gather 会当场返回、原地空转
        await asyncio.gather(*ts, return_exceptions=True)
    return n


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_goal_description_omits_empty_fields(hist, lang):
    hist.cfg.language = lang
    candidate = {"name": "Notes", "items": json.dumps([{"title": "Finish draft"}]), "path": "", "device": "",
                 "cand_id": "empty-fields", "goal_id": None}
    gid = history_loop._start(hist, candidate)
    goal = hist.goals._row(gid)
    desc = goal["description"]
    assert "Finish draft" in desc and "—" not in desc
    assert all(label not in desc for label in ("项目路径", "Project path", "相关文件", "Related files", "出处：", "From:"))
    assert history_loop._where(hist, goal, {}) == ("", "")


async def test_no_sessions_no_preset(hist):
    hist.loops.ensure_presets()
    assert not hist.db.one("SELECT 1 AS x FROM goals WHERE preset=?", (PRESET,))


async def test_sessions_become_goals_once(hist, fake_llm):
    app = hist
    readme = app.goals.create("写 README", "安装和用法")
    t0 = now()
    add_session(app, "/h/.claude/projects/app/s1.jsonl", "s1", "/p/app", t0 - 86400, "改登录页按钮", "按钮改好了。下一步：补上登录页的测试。")
    add_session(app, "node:mac1:/h/.claude/projects/old/s2.jsonl", "s2", "/p/old", t0 - 60 * 86400, "迁移数据库", "迁了一半，报错了。")
    fake_llm.responder = answer
    app.loops.ensure_presets()
    g = app.db.one("SELECT * FROM goals WHERE preset=?", (PRESET,))
    assert g and "agent." in app.loops.view(g)["on_new"]
    assert await spin(app, t0 + 61) == 1
    prompts = [c["messages"][-1]["content"] for c in fake_llm.calls]
    assert len(prompts) == 2 and any("下一步：补上登录页的测试" in p for p in prompts) and any("报错了" in p for p in prompts)
    day = datetime.fromtimestamp(t0 - 60 * 86400, tz=app.tasks.tz).strftime("%Y-%m-%d")
    assert any(f"这个项目最后一次有动静：{day}" in p for p in prompts)  # 事实给了模型

    assert not [x for x in app.goals.list("active", source="user_goal") if x["title"] == "补上登录页的测试"]  # 理出来先进后台候选，不建目标
    cand = app.db.one("SELECT * FROM history_candidates WHERE status='queued'")
    assert cand and cand["path"] == "/p/app" and json.loads(cand["items"])[0]["title"] == "补上登录页的测试"
    assert refill(app)  # 有空位、项目停够了：这时才建成目标开做
    pulled = [x for x in app.goals.list("active", source="user_goal") if x["title"] == "补上登录页的测试"]
    assert len(pulled) == 1
    row = app.db.one("SELECT * FROM goals WHERE goal_id=?", (pulled[0]["goal_id"],))
    cfg = json.loads(row["loop_cfg"])
    assert row["loop"] == "active" and cfg["origin"] == ORIGIN and cfg["done_when"].endswith("测试通过") and "最后一步" in cfg["done_when"]
    assert "/p/app" in row["description"] and "Claude Code" in row["description"] and "会话 s1" in row["description"]
    titles = [x["title"] for x in app.goals.list("active")]
    assert "把旧接口删掉" not in titles and "迁移数据库" not in titles and titles.count("写 README") == 1  # 做完的不拉、旧项目只记、同一件事不另建
    assert any("安装说明" in (u["summary"] or "") for u in app.db.all("SELECT summary FROM goal_updates WHERE goal_id=?", (readme["goal_id"],)))
    old = next(p for p in projects(app) if p["project"] == "node:mac1:/p/old")  # 项目按设备 + 路径分
    assert old["open"][0]["title"] == "迁移数据库" and old["goal"] == "迁库" and old["device"] == "mac1"

    st = app.loops.segment_state(PRESET, "agent_sessions")
    assert st["cursor"]["seen"] == 2
    g = app.db.one("SELECT * FROM goals WHERE preset=?", (PRESET,))
    assert g["loop_next_at"] is None  # 读完了：等新会话

    n_calls = len(fake_llm.calls)
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop_wake_at=?, loop_wake_why='new_data:agent.claude_code' WHERE goal_id=?", (t0 + 100, g["goal_id"]))
        c.execute("UPDATE goals SET loop='paused' WHERE goal_id=?", (pulled[0]["goal_id"],))  # 只看预设这一圈
    await spin(app, t0 + 200)
    assert len(fake_llm.calls) == n_calls  # 没有新会话：不调模型
    assert (app.loops.runs(g["goal_id"])[0]["status"], app.loops.runs(g["goal_id"])[0]["reason_code"]) == ("succeeded", "quiet")
    assert len([x for x in app.goals.list("active") if x["title"] == "补上登录页的测试"]) == 1


async def test_long_quiet_project_is_the_models_call_and_round_sees_last_activity(hist, fake_llm, monkeypatch):
    """G-06：项目超过 14 天没动不再由程序挡掉——模型说他还在乎就进候选、轮到了照常开做；接过来的目标每一圈的输入里带着项目最后一次有动静的时间。
    旧覆盖文件里留着 fresh_days 不报错。"""
    app = hist
    (design.design_dir() / "policies").mkdir(parents=True, exist_ok=True)
    (design.design_dir() / "policies" / "goals.toml").write_text("[history]\nfresh_days = 14\n", encoding="utf-8")
    t0 = now()
    add_session(app, "/h/.claude/projects/old/s2.jsonl", "s2", "/p/old", t0 - 60 * 86400, "迁移数据库", "迁了一半，报错了。")
    fake_llm.responder = lambda m, r, t: json.dumps({"project": {"name": "old"}, "todos": [{"title": "迁移数据库", "session": "1", "still_cares": True, "done_when": "迁完"}]},
                                                    ensure_ascii=False)
    tally = history_loop.Pull()

    class Rnd:
        stop = asyncio.Event()

    await history_loop._one_project(app, Rnd(), ("", "/p/old"), history_loop.sessions(app, project=("", "/p/old")), tally)
    assert tally.pulled == 1
    up = refill(app)
    assert len(up) == 1 and app.db.one("SELECT status FROM history_candidates")["status"] == "started"
    g = app.db.one("SELECT * FROM goals WHERE goal_id=?", (up[0],))
    text = app.loops._round_text(g, Round(app.loops, up[0], "r1", "schedule"))
    day = datetime.fromtimestamp(t0 - 60 * 86400, tz=app.tasks.tz).strftime("%Y-%m-%d")
    assert f"- 项目最后一次有动静：{day}" in text


def test_pulled_goal_rounds_are_background_and_uncapped(hist):
    assert model_gate.turn_priority("schedule", background="low") == model_gate.IDLE
    assert not model_gate.ModelGate().busy_above(model_gate.IDLE)
    assert model_gate.turn_priority("schedule", background=True) == model_gate.GOAL
    for i in range(6):  # 他自己开几个都行（G-03）
        hist.loops.start(hist.goals.create(f"用户的事 {i}")["goal_id"], done_when="做完")
    hist.loops.start(hist.goals.create("接过来的事")["goal_id"], done_when="做完", origin=ORIGIN)


async def test_pulled_goal_runs_only_when_idle_and_stops_before_last_step(hist, monkeypatch):
    app = hist
    texts = []

    async def turn(text, **kw):
        texts.append((text, kw.get("background")))
        return {"status": "nothing_to_do", "text": "", "reason": "没变"}

    monkeypatch.setattr(app.agent, "run_turn", turn)
    mine = app.goals.create("接过来的事")["goal_id"]
    app.loops.start(mine, done_when="做完", origin=ORIGIN)
    other = app.goals.create("他自己的事")["goal_id"]
    app.loops.start(other, done_when="做完")
    at = now() + 10 * 86400

    async def round_(at):
        n = await app.loops.tick(at)
        while ts := [t for t in app.loops.running if not t.done()]:  # 只等还没结束的：刚结束还没拿掉的再 gather 会当场返回、原地空转
            await asyncio.gather(*ts, return_exceptions=True)
        return n

    assert await round_(at) == 1 and app.loops.runs(other) and not app.loops.runs(mine)  # 同一拍还有别的目标：它先跑，接过来的让路
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop_next_at=? WHERE goal_id=?", (at + 10 * 86400, other))
    for busy in ("background", "turn", "model"):
        delegated_turn = None
        if busy == "background":
            app.background.enter("proactive", "w1", "别的后台活")
        elif busy == "turn":
            from conftest import hold_turn

            delegated_turn = hold_turn(app.agent, "s-task", run={"origin": "task", "tier": model_gate.DELEGATED, "started_at": 0})
        else:
            monkeypatch.setattr(app.llm, "gate", SimpleNamespace(busy_above=lambda tier: tier == model_gate.IDLE), raising=False)
        assert app.background.not_idle() and await round_(at + 1) == 0 and not app.loops.runs(mine)
        app.background.leave("w1")
        if delegated_turn is not None:
            app.agent.turns.finish(delegated_turn, "done")
        monkeypatch.undo() if busy == "model" else None
        monkeypatch.setattr(app.agent, "run_turn", turn)
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    assert app.background.not_idle() is None and await round_(at + 2) == 1 and app.loops.runs(mine)
    text, bg = texts[-1]
    assert bg == "low" and "只差最后一步" in text and "loop_finish" in text and "产物在哪" in text
    assert "只差最后一步" not in texts[0][0]  # 他自己的目标不加这条


async def test_many_pulled_goals_ask_idle_once_per_tick(hist, monkeypatch):
    """几百个接过来的目标同时到点：一拍里只问一次闲不闲（以前逐个问，每个查一次库，900 个卡住事件循环约 1 s）。"""
    app = hist
    ids = [app.goals.create(f"接过来的事 {i}")["goal_id"] for i in range(30)]
    for gid in ids:
        app.loops.start(gid, done_when="做完", origin=ORIGIN)
    asked = []
    real = app.background.busy_ahead
    monkeypatch.setattr(app.background, "busy_ahead", lambda skip=None: asked.append(1) or real(skip))
    app.background.enter("proactive", "w1", "别的后台活")
    at = now() + 10 * 86400
    assert await app.loops.tick(at) == 0 and len(asked) == 1
    assert not any(app.loops.runs(g) for g in ids)
    app.background.leave("w1")

    async def turn(text, **kw):
        return {"status": "nothing_to_do", "text": "", "reason": "没变"}

    monkeypatch.setattr(app.agent, "run_turn", turn)
    asked.clear()
    idle_cap = max(1, app.background.capacity() - 1)  # 闲时的活最多占「总位数 − 1」圈（容量随当前模型配置派生）
    assert await spin(app, at + 1) == idle_cap and len(asked) == idle_cap + 1
    # 闲着：闲时的活开到「总位数 − 1」圈，满了其余的不再逐个问


# ---------- 已开工目标的时间线：一次调用一条、和最近的重样的不记；模型返回不是 JSON 对象要看得见 ----------
def _started(app, path="/p/pile"):
    goal = app.goals.create("接着做 pile", "x")
    key = history_loop.work_graph.dir_key("", path)
    with app.db.write() as c:
        c.execute("INSERT INTO history_candidates(cand_id,project,path,device,name,items,status,goal_id,last_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  ("hc_pile", key, path, "", "pile", "[]", "started", goal["goal_id"], 1, 1, 1))
    return goal["goal_id"], path


def _src(path):
    return {"tool": "Cursor", "sid": "s1", "ts": now(), "files": [], "project": path, "device": "", "agent": None}


def _proactive(app, gid):
    return [r["summary"] for r in app.db.all("SELECT summary FROM goal_updates WHERE goal_id=? AND source='proactive' ORDER BY effective_at", (gid,))]


def test_history_loop_goal_and_attempts_clean_on_write_and_read(hist):
    raw = "DSH 会话 session-d7e3b115 的评审意见"
    src = {**_src("/p/app"), "sid": "session-d7e3b115", "tool": "DSH"}
    history_loop.enqueue(hist, "", "/p/app", "工具", {"title": "Puse设备接入", "missing": raw}, src, now() - 86400)
    [gid] = refill(hist)
    assert "session-d7e3b115" in hist.db.one("SELECT items FROM history_candidates")["items"]
    g = hist.db.one("SELECT * FROM goals WHERE goal_id=?", (gid,))
    assert g["title"] == "Familiar设备接入" and g["summary"] == "DSH 对话的评审意见"
    assert "session-" not in g["description"] and "session-" not in _proactive(hist, gid)[0]
    tried = ["context.agent_sessions 未找到记录", "memory.search 未命中", "exec.run（device_id=mac-c060d1e0）被守卫拦下，没执行"]
    expected = ["查询历史对话 未找到记录", "搜索记忆 未命中", "执行命令因权限限制未执行"]
    hist.loops.save_state(gid, {"tried": tried, "cursor": {"sid": src["sid"]}})
    assert hist.loops.state(gid)["tried"] == expected
    assert hist.loops.state(gid)["cursor"] == {"sid": src["sid"]}
    with hist.db.write() as db:
        db.execute("UPDATE goals SET summary=?, loop_state=? WHERE goal_id=?", (raw, json.dumps({"tried": tried}), gid))
    assert hist.goals.get(gid)["summary"] == "DSH 对话的评审意见"
    assert hist.loops.view(g)["tried"] == expected
    assert hist.db.one("SELECT summary FROM goals WHERE goal_id=?", (gid,))["summary"] == raw


def test_history_loop_clip_keeps_whole_english_words():
    assert history_loop._clip("核对 " + "甲" * 70 + " launchd Core", 80) == "核对 " + "甲" * 70 + "…"
    assert history_loop._clip("检查状态机与 Kill/Restart", 14) == "检查状态机与…"
    assert history_loop._clip("（" + "重要确认" * 22 + "）", 80).startswith("重要确认")


def test_history_loop_keeps_source_identity_for_merging_and_dismissal(hist):
    path = "/p/source"
    titles = ["检查 DSH 会话 session-d7e3b115", "检查 DSH 会话 session-deadbeef"]
    for title in titles:
        cid = history_loop.enqueue(hist, "", path, "例行核对", {"title": title}, _src(path), now())
    candidate = history_loop.overview(hist)["candidates"][0]
    assert candidate["count"] == 2
    assert [item["title"] for item in candidate["items"]] == ["检查 DSH 对话", "检查 DSH 对话"]
    assert history_loop.drop_candidate(hist, cid)
    assert {history_loop._norm(t) for t in titles} <= history_loop._dropped(hist)
    history_loop._record(hist, "", path, {"blocker": "exec.run 被守卫拦下，没执行"}, [], [_src(path)], now())
    assert history_loop.overview(hist)["projects"][0]["blocker"] == "执行命令 因权限限制未执行"


def _enqueue_all(app, path, titles, missing="还差测试"):
    posts = history_loop.Posts()
    for t in titles:
        history_loop.enqueue(app, "", path, "pile", {"title": t, "missing": missing}, _src(path), now(), posts)
    posts.flush(app)


def test_one_call_many_todos_make_one_timeline_update(hist):
    gid, path = _started(hist)
    _enqueue_all(hist, path, ["补测试", "改接口", "写文档"])
    ups = _proactive(hist, gid)
    assert len(ups) == 1  # 三件待办一条更新，不是三条
    assert all(f"• {t}" in ups[0] for t in ("补测试", "改接口", "写文档"))


def test_titles_equal_to_recent_updates_are_skipped(hist):
    gid, path = _started(hist)
    _enqueue_all(hist, path, ["补测试", "改接口"])
    _enqueue_all(hist, path, ["补测试", "改接口"])  # 全是最近记过的：不再记
    assert len(_proactive(hist, gid)) == 1
    _enqueue_all(hist, path, ["补 测试！", "写文档", "写文档"])  # 规范化后相同的跳过；同一次里重样的只留一件
    ups = _proactive(hist, gid)
    assert len(ups) == 2 and "• 写文档" in ups[1] and ups[1].count("• ") == 1 and "补" not in ups[1].split("\n")[0]


def test_dedup_window_is_configurable(hist):
    from pam.runtime import vars as runtime_vars

    gid, path = _started(hist)
    _enqueue_all(hist, path, ["补测试"])
    _enqueue_all(hist, path, ["写文档"])  # 第二条更新，最近一条里没有「补测试」
    (runtime_vars.data_dir(hist) / "familiar.env").write_text("PAM_HISTORY_TIMELINE_DEDUP=1\n")
    runtime_vars.reset()
    _enqueue_all(hist, path, ["补测试"], missing="换个说法")  # 窗口只看最近 1 条：「补测试」在 2 条之前，不在窗口里，要记
    assert len(_proactive(hist, gid)) == 3


async def test_non_dict_reply_is_logged_and_counted(hist, fake_llm, caplog):
    app = hist
    t0 = now()
    add_session(app, "/h/.claude/projects/app/s1.jsonl", "s1", "/p/app", t0 - 86400, "改登录页按钮", "按钮改好了。")
    fake_llm.responder = lambda messages, role, tools: json.dumps(["不是", "对象"], ensure_ascii=False)
    app.loops.ensure_presets()
    caplog.set_level("WARNING", logger="pam.history_loop")
    await spin(app, t0 + 61)
    g = app.db.one("SELECT * FROM goals WHERE preset=?", (PRESET,))
    assert any("不是 JSON 对象" in r.getMessage() for r in caplog.records)
    assert "没按格式回" in (app.loops.runs(g["goal_id"])[0].get("note") or app.loops.runs(g["goal_id"])[0].get("summary") or str(app.loops.runs(g["goal_id"])[0]))
    assert app.loops.segment_state(PRESET, "agent_sessions")["cursor"]["seen"] == 1  # 行为不变：游标照走


# ---------- 根因组：没有工作目录的会话按会话归属 / 停滞目标不吞新候选 / 被叫停不白做 / 产出有出口 ----------
def _add_cursor_db_session(app, sid, ts, title="聊天库里的一段"):
    """Cursor 聊天库（state.vscdb）里的会话：库里没有工作目录，cwd 为空。"""
    st = {"sid": sid, "cwd": "", "title": title, "turns": 2, "last_ts": ts, "files": []}
    path = f"/h/Cursor/state.vscdb#{sid}"
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (path, "cursor_db", "cursor", 10, ts, 10, json.dumps(st, ensure_ascii=False), 1, ts, ts))
    app.agent_ingest.sink([{"source": "agent:cursor", "kind": "agent.transcript", "observed_at": ts, "raw_ref": f"{path}#seg0.0",
                            "text": f"Cursor · 会话 {sid}\n\n[user] {title}\n\n[assistant] 做了一半", "content_hash": f"h-{sid}"}])


async def test_sessions_without_cwd_are_owned_by_session_not_one_bucket(hist, fake_llm):
    app = hist
    t0 = now()
    for i in range(3):
        _add_cursor_db_session(app, f"c{i}", t0 - 86400 - i * 60, f"事{i}")
    fake_llm.responder = lambda m, r, t: json.dumps({"project": {"name": "x"}, "todos": [{"title": f"补 {len(fake_llm.calls)}", "session": "1", "still_cares": True}]}, ensure_ascii=False)
    app.loops.ensure_presets()
    await spin(app, t0 + 61)
    assert len(fake_llm.calls) == 3  # 三段不相干的会话各一次，不并成一个「?Cursor」桶
    keys = {r["project"] for r in app.db.all("SELECT project FROM history_candidates")}
    assert len(keys) == 3 and not any(k == "?Cursor" for k in keys)
    assert len(projects(app)) == 3


def test_owner_keeps_directory_when_there_is_one():
    assert history_loop.owner({"project": "/p/app", "tool": "Cursor", "sid": "s1", "key": "k"}) == "/p/app"
    assert history_loop.owner({"project": "", "tool": "Cursor", "sid": "s1", "key": "k"}) == "?Cursor:s1"
    assert history_loop.owner({"project": "", "tool": "Cursor", "sid": "", "key": "k"}) == "?Cursor:k"


@pytest.mark.parametrize("loop", ["stalled", "failing", "finished"])
def test_stopped_goal_does_not_swallow_new_todos(hist, loop):
    gid, path = _started(hist)
    with hist.db.write() as c:
        c.execute("UPDATE goals SET loop=? WHERE goal_id=?", (loop, gid))
    _enqueue_all(hist, path, ["补测试"])
    assert _proactive(hist, gid) == []  # 没人在看的目标不收
    q = hist.db.one("SELECT items FROM history_candidates WHERE status='queued'")
    assert q and json.loads(q["items"])[0]["title"] == "补测试"  # 重新排队等开工


def test_running_goal_still_takes_todos_on_its_timeline(hist):
    gid, path = _started(hist)
    with hist.db.write() as c:
        c.execute("UPDATE goals SET loop='active' WHERE goal_id=?", (gid,))
    _enqueue_all(hist, path, ["补测试"])
    assert len(_proactive(hist, gid)) == 1
    assert not hist.db.one("SELECT 1 AS x FROM history_candidates WHERE status='queued'")


async def test_stopped_batch_resumes_without_redoing_finished_projects(hist, fake_llm, monkeypatch):
    app = hist
    t0 = now()
    add_session(app, "/h/.claude/projects/a/s1.jsonl", "s1", "/p/a", t0 - 86400 * 2, "甲", "做了一半")
    add_session(app, "/h/.claude/projects/b/s2.jsonl", "s2", "/p/b", t0 - 86400, "乙", "做了一半")
    fake_llm.responder = lambda m, r, t: json.dumps({"project": {"name": "x"}, "todos": []}, ensure_ascii=False)
    app.loops.ensure_presets()
    orig = Round.pause_point

    async def pause(self):
        return not fake_llm.calls  # 第一个项目理完，第二个项目开始前被叫停
    monkeypatch.setattr(Round, "pause_point", pause)
    await spin(app, t0 + 61)
    assert len(fake_llm.calls) == 1
    cur = app.loops.segment_state(PRESET, "agent_sessions")["cursor"]
    assert cur.get("new_at") is None and cur["done"]  # 游标没动，但记着理完了哪些
    monkeypatch.setattr(Round, "pause_point", orig)
    g = app.db.one("SELECT * FROM goals WHERE preset=?", (PRESET,))
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop_wake_at=? WHERE goal_id=?", (t0 + 100, g["goal_id"]))
    await spin(app, t0 + 200)
    assert len(fake_llm.calls) == 2  # 只补上没理的那一个，不重做第一个
    assert app.loops.segment_state(PRESET, "agent_sessions")["cursor"]["done"] == []


def test_overview_lists_queued_candidates_and_projects_and_drop_is_final(hist):
    app = hist
    path = "/p/app"
    history_loop.enqueue(app, "", path, "app", {"title": "补上登录页的测试", "missing": "测试"}, _src(path), now())
    history_loop._record(app, "", path, {"name": "app", "goal": "做登录页", "next": "补测试"}, [], [_src(path)], now())
    ov = history_loop.overview(app)
    assert [i["title"] for i in ov["candidates"][0]["items"]] == ["补上登录页的测试"] and ov["projects"][0]["goal"] == "做登录页"
    assert "/p/app" not in json.dumps(ov, ensure_ascii=False)  # 本机路径不原样给界面
    assert history_loop.drop_candidate(app, ov["candidates"][0]["cand_id"]) and not history_loop.overview(app)["candidates"]
    assert not history_loop.drop_candidate(app, ov["candidates"][0]["cand_id"])  # 已收起的再收：没有
    assert "补上登录页的测试" and history_loop._norm("补上登录页的测试") in history_loop._dropped(app)  # 之后同一件事不再拉


async def test_background_status_shows_handoff_and_candidate_drop_route(hist):
    from pam.entry.rpc import Rpc  # noqa: E402
    from pam.base.rpc_base import RpcError  # noqa: E402

    class Conn:
        node_ids, who = set(), {}

    app = hist
    r = Rpc(app, background=lambda c: None)
    path = "/p/app"
    cid = history_loop.enqueue(app, "", path, "app", {"title": "补上登录页的测试", "missing": "测试"}, _src(path), now())
    st = await r.call("background.status", {}, Conn())
    assert st["candidates"] == 1 and st["handoff"]["candidates"][0]["cand_id"] == cid  # 候选不只是个数，用户能看到是哪些
    assert (await r.call("background.candidate_drop", {"cand_id": cid}, Conn()))["candidates"] == 0
    with pytest.raises(RpcError):
        await r.call("background.candidate_drop", {"cand_id": cid}, Conn())
    with pytest.raises(RpcError):
        await r.call("background.candidate_drop", {}, Conn())


async def test_truncated_project_is_skipped_and_cursor_moves_on(hist, fake_llm, caplog):
    """某个项目的输出被上游截断且解析不了（JsonTruncated）：这一组跳过并记日志，另一个照常处理，游标前进，下一圈不再把同一批重读一遍。"""
    from pam.model import llm_json

    app = hist
    t0 = now()
    add_session(app, "/h/.claude/projects/app/s1.jsonl", "s1", "/p/app", t0 - 86400, "改登录页按钮", "按钮改好了。下一步：补上登录页的测试。")
    add_session(app, "/h/.claude/projects/old/s2.jsonl", "s2", "/p/old", t0 - 60 * 86400, "迁移数据库", "迁了一半，报错了。")

    def responder(messages, role, tools):
        if "/p/app" in messages[-1]["content"]:
            raise llm_json.JsonTruncated("goal.history 输出写到上限（上游截断）仍没写完")
        return answer(messages, role, tools)

    fake_llm.responder = responder
    llm_json.COUNTS.clear()
    app.loops.ensure_presets()
    assert await spin(app, t0 + 61) == 1
    assert llm_json.COUNTS[("goal.history", "skipped")] == 1
    st = app.loops.segment_state(PRESET, "agent_sessions")
    assert st["cursor"]["seen"] == 2  # 两段都算看过了：游标没因为那一组停住
    assert not hist.db.one("SELECT 1 AS x FROM history_candidates WHERE path='/p/app'")  # 被跳过的没有产出
    assert any(p["project"] == "/p/old" for p in projects(app))  # 另一个照常
    n = len(fake_llm.calls)
    g = hist.db.one("SELECT * FROM goals WHERE preset=?", (PRESET,))
    with hist.db.write() as c:
        c.execute("UPDATE goals SET loop_wake_at=?, loop_wake_why='new_data:agent.claude_code' WHERE goal_id=?", (t0 + 100, g["goal_id"]))
    await spin(app, t0 + 200)
    assert len(fake_llm.calls) == n  # 没有把同一批再读一遍


async def test_repeated_timeouts_skip_the_group_after_cap_and_success_resets(hist, fake_llm, caplog):
    """同一组连续超时：前几次照旧抛出（游标不动、下一圈重读），到上限（默认 3）就跳过这一组、游标前进、记日志、累计 skipped；成功一次计数清零；不留常驻字典。"""
    from pam.model import llm_json
    from pam.model.llm import LLMError

    app = hist
    t0 = now()
    add_session(app, "/h/.claude/projects/app/s1.jsonl", "s1", "/p/app", t0 - 86400, "改登录页按钮", "按钮改好了。下一步：补上登录页的测试。")
    mode = {"slow": True}

    def responder(messages, role, tools):
        if mode["slow"]:
            raise LLMError("TimeoutError: ", None, "timeout")
        return answer(messages, role, tools)

    def kick(at):
        g = hist.db.one("SELECT * FROM goals WHERE preset=?", (PRESET,))
        with hist.db.write() as c:
            c.execute("UPDATE goals SET loop_wake_at=?, loop_wake_why='new_data:agent.claude_code' WHERE goal_id=?", (at - 1, g["goal_id"]))

    fake_llm.responder = responder
    llm_json.COUNTS.clear()
    app.loops.ensure_presets()
    seen = lambda: (app.loops.segment_state(PRESET, "agent_sessions").get("cursor") or {})  # noqa: E731
    await spin(app, t0 + 61)
    assert not seen().get("seen") and list(seen()["timeouts"].values()) == [1]  # 第 1 次：游标不动，记一次
    kick(t0 + 200)
    await spin(app, t0 + 200)
    assert not seen().get("seen") and list(seen()["timeouts"].values()) == [2]
    kick(t0 + 400)
    await spin(app, t0 + 400)
    assert seen()["seen"] == 1 and not seen()["timeouts"]  # 第 3 次：跳过这一组、游标前进、计数清掉
    assert llm_json.COUNTS[("goal.history", "timeout_skipped")] == 1
    # 成功一次就清：先超时一次，再成功，计数回到空
    mode["slow"] = False
    from pam.mem import history_loop as hl
    rnd = SimpleNamespace(state={"cursor": {"timeouts": {"d|/p/x": 2}}}, save=lambda **p: rnd.state["cursor"].update(p["cursor"]))
    hl._clear_timeouts(rnd, ("d", "/p/x"))
    assert rnd.state["cursor"]["timeouts"] == {}


def add_slice(app, path, sid, cwd, ts, piece, text):
    """同一段会话再入一片原文（raw_ref 片号不同）。"""
    app.agent_ingest.sink([{"source": "agent:claude", "kind": "agent.transcript", "observed_at": ts, "raw_ref": f"{path}#seg{piece}.0",
                            "text": f"Claude Code · {cwd} · 会话 {sid}\n\n{text}", "content_hash": f"h-{sid}-{piece}"}])


class _Rnd:
    stop = asyncio.Event()


async def test_long_session_is_not_cut(hist, fake_llm):
    """历史回读不再只取最后 3 片、只留末尾 4000 字：一段会话的全部片段原文都进提示词（放得下时一次调用）。"""
    app = hist
    t0 = now()
    path = "/h/.claude/projects/long/s9.jsonl"
    add_session(app, path, "s9", "/p/long", t0 - 86400, "长会话", "第一片的结尾")
    for piece in range(1, 6):
        add_slice(app, path, "s9", "/p/long", t0 - 86400 + piece, piece, f"[assistant] 第 {piece} 片开头标记 " + "长" * 3000)
    fake_llm.responder = lambda m, r, t: json.dumps({"project": {"name": "long"}, "todos": []}, ensure_ascii=False)
    await history_loop._one_project(app, _Rnd(), ("", "/p/long"), history_loop.sessions(app, project=("", "/p/long")), history_loop.Pull())
    assert len(fake_llm.calls) == 1
    prompt = fake_llm.calls[0]["messages"][-1]["content"]
    assert "第一片的结尾" in prompt and all(f"第 {piece} 片开头标记" in prompt for piece in range(1, 6))
    assert prompt.count("长") >= 5 * 3000
    text = history_loop.session_text(app, history_loop.sessions(app, project=("", "/p/long"))[0])
    assert text.index("第一片的结尾") < text.index("第 1 片开头标记") < text.index("第 5 片开头标记")  # 按时间顺序


async def test_sessions_over_budget_are_segmented_and_merged(hist, fake_llm, monkeypatch):
    """会话原文放不下 tasks 模型的 input_max：按会话分段、每段一次 goal.history，结果合并（todos 拼接按标题去重，project 字段先取含最新会话那一段）。"""
    app = hist
    t0 = now()
    add_session(app, "/h/.claude/projects/big/new.jsonl", "snew", "/p/big", t0 - 86400, "新会话", "新的内容 " + "n" * 2000)
    add_session(app, "/h/.claude/projects/big/old.jsonl", "sold", "/p/big", t0 - 3 * 86400, "旧会话", "旧的内容 " + "o" * 2000)
    monkeypatch.setattr(history_loop, "_sessions_budget", lambda llm, prompt: 800)

    def responder(messages, role, tools):
        text = messages[-1]["content"]
        if "### 会话 1：" in text:
            assert "### 会话 2：" not in text and "新的内容" in text
            return json.dumps({"project": {"name": "big", "goal": "新目标", "progress": ""},
                               "todos": [{"title": "新会话的事", "session": "1"}, {"title": "两段都提到的事", "session": "1"}]}, ensure_ascii=False)
        assert "### 会话 2：" in text and "旧的内容" in text
        return json.dumps({"project": {"name": "big", "goal": "旧目标", "progress": "旧进展"},
                           "todos": [{"title": "两段都提到的事 ", "session": "2"}, {"title": "旧会话的事", "session": "2"}]}, ensure_ascii=False)

    fake_llm.responder = responder
    tally = history_loop.Pull()
    await history_loop._one_project(app, _Rnd(), ("", "/p/big"), history_loop.sessions(app, project=("", "/p/big")), tally)
    assert len(fake_llm.calls) == 2 and all(c.get("kind", "goal.history") == "goal.history" for c in fake_llm.calls)
    assert tally.projects == 1 and tally.bad == 0
    big = next(p for p in projects(app) if p["project"] == "/p/big")
    assert [x["title"] for x in big["open"]] == ["新会话的事", "两段都提到的事", "旧会话的事"]
    assert big["goal"] == "新目标" and big["progress"] == "旧进展"


def test_merge_history_outputs_rules():
    ss = [{"ts": 300.0}, {"ts": 100.0}, {"ts": 200.0}]
    segments = [["### 会话 1：a\nx"], ["### 会话 2：b\ny", "续片"], ["### 会话 3：c\nz"]]
    results = [
        {"project": {"goal": "一", "next": ""}, "todos": [{"title": "A"}], "belongs": {"to": ["1"], "new": [{"ref": "r1", "name": "大事"}]}},
        "不是对象",
        {"project": {"goal": "三", "next": "下一步"}, "todos": [{"title": "a"}, {"title": "C"}], "belongs": {"to": ["1", "2"], "new": [{"ref": "R1"}, {"ref": "r2"}]}},
    ]
    out = history_loop.merge_history_outputs(segments, results, ss)
    assert out["project"] == {"goal": "一", "next": "下一步"}
    assert [t["title"] for t in out["todos"]] == ["A", "C"]
    assert out["belongs"] == {"to": ["1", "2"], "new": [{"ref": "r1", "name": "大事"}, {"ref": "r2"}]}
    assert history_loop._segment_sessions(segments) == [{0}, {1}, {2}]
    assert history_loop.merge_history_outputs(segments, ["x", "y", "z"], ss) == "z"


def test_sessions_budget_from_tasks_model_window(app, fake_llm):
    """预算 = tasks 模型生效 input_max（档位 / 引擎自报 / learned_ctx 取最小）− 提示词其余部分 − 512 余量；
    其余部分已占满时不倒加正 floor 撑爆窗口，只留最小可分段值并记日志；模型客户端没有配置（测试替身）时不分段。"""
    from pam.model import context_budget

    input_max = context_budget.budget_for(app.cfg, app.cfg.model_for("tasks")).input_max
    client = SimpleNamespace(cfg=app.cfg)
    assert history_loop._sessions_budget(client, "a" * 400) == input_max - 100 - 512
    assert history_loop._sessions_budget(client, "a" * (input_max * 4)) == 256
    assert history_loop._sessions_budget(fake_llm, "x") == 0


def test_late_synced_old_session_is_not_skipped(hist):
    """往新读的游标按入库时间推进：游标推过以后，新设备才同步来一段活动时间更早的会话，下一圈照样读到它。"""
    app = hist
    t0 = now()
    add_session(app, "/h/a.jsonl", "a", "/p/a", t0 - 3 * 86400, "改 a", "改好了")
    first = history_loop.sessions(app, limit=10)
    assert [s["sid"] for s in first] == ["a"]
    new_at = max(s["ready"] for s in first)
    add_session(app, "node:mac2:/h/b.jsonl", "b", "/p/b", t0 - 5 * 86400, "改 b", "也改好了")
    with app.agent_db.write() as c:
        c.execute("UPDATE agent_ingest_files SET seen_at=? WHERE path=?", (t0, "node:mac2:/h/b.jsonl"))
    assert [s["sid"] for s in history_loop.sessions(app, after=new_at, limit=10)] == ["b"]


def test_other_device_observation_never_enters_mac1_session(hist):
    """同路径同 sid 的观察也必须设备一致：本机 / mac2 的观察不能串进 mac1 会话。"""
    app = hist
    t0 = now() - 2 * 86400
    sid = "s1"
    bare = "/h/.claude/projects/app/s1.jsonl"
    add_session(app, f"node:mac1:{bare}", sid, "/p/app", t0, "改登录页按钮", "mac1 自己的记录。")
    wrong_rows = []
    for device, marker, meta_dev in ((None, "本机", ""), ("mac2", "mac2", "mac2")):
        row = {"source": "agent:claude", "kind": "agent.transcript", "observed_at": t0 + 1,
               "raw_ref": f"{bare}#seg0.0",
               "text": f"Claude Code · /p/app · 会话 {sid}\n\n[user] 改登录页按钮\n\n[assistant] {marker}的错误设备记录。",
               "content_hash": f"h-wrong-{marker}",
               "entities": [{"type": "privacy_session", "value": sid, "agent": "claude", "sid": sid, "cwd": "/p/app",
                             "device_id": meta_dev, "session_file": f"file://{bare}", "files": []}]}
        if device:
            row["device_id"] = device
        wrong_rows.append(row)
    for row in wrong_rows:  # 每台设备各自成批（一批只能有一个 device_id）
        app.agent_ingest.sink([row])
    devs = sorted((r["device_id"] or "") for r in app.agent_db.all(
        "SELECT device_id FROM agent_observations WHERE raw_ref=?", (f"file://{bare}#seg0.0",)))
    assert devs == ["", "mac1", "mac2"]  # 三条同路径同 sid 的观察都已入库，只有 mac1 能进会话
    s = next(s for s in history_loop.sessions(app, project=("mac1", "/p/app")) if s["sid"] == sid)
    text = history_loop.session_text(app, s)
    assert "mac1 自己的记录" in text
    assert "本机的错误设备记录" not in text and "mac2的错误设备记录" not in text


@pytest.mark.parametrize('has_time', [True, False])
async def test_first_sync_records_history_until_real_activity(hist, fake_llm, has_time):
    """旧消息同步时被 touch，或消息没带时间：可以回读，不能靠文件时间、收尾时间开工。"""
    from pam.agent_ingest.scanner import Scanner
    from pam.agent_ingest.sources import BY_ID

    app = hist
    day = 86400
    t = now() - 6 * day
    scan = Scanner(app.agent_db, app.agent_ingest.accept, prefix='node:mac2:', device_id='mac2', now=lambda: t)
    path = '/h/.claude/projects/ledger/s1.jsonl'
    project = ('mac2', '/p/ledger')

    def append(text, ts):
        row = {'sessionId': 's1', 'cwd': project[1], 'type': 'user', 'message': {'role': 'user', 'content': text}, 'timestamp': ts}
        buf = (json.dumps(row) + '\n').encode()
        cp = scan.checkpoint(path)
        end = cp['offset'] + len(buf)
        assert scan.consume_lines(BY_ID['claude'], path, buf, end, end, t, cp).committed

    append('去年导出做到一半', t - 365 * day if has_time else None)
    t += 2 * day
    scan.close_idle()
    fake_llm.responder = lambda m, r, t: json.dumps({'project': {'name': 'ledger'}, 'todos': [
        {'title': '补上导出测试', 'session': '1', 'still_cares': True}]})
    old = history_loop.sessions(app, project=project)
    assert len(old) == 1 and '去年导出' in history_loop.session_text(app, old[0])
    await history_loop._one_project(app, _Rnd(), project, old, history_loop.Pull())
    assert not history_loop.candidates(app) and not refill(app)
    assert projects(app)[0]['open'][0]['title'] == '补上导出测试'
    assert not app.db.one("SELECT 1 FROM proactive_exits WHERE kind='handoff_goal'")
    append('今天接着补导出测试', t)
    t += 2 * day  # 收尾延后，首次采集的时间不能随 seen_at 往后走
    scan.close_idle()
    fresh = history_loop.sessions(app, project=project, after=old[0]['ready'])
    assert len(fresh) == 1 and fresh[0]['ts'] == t - 2 * day
    await history_loop._one_project(app, _Rnd(), project, fresh, history_loop.Pull())
    assert len(refill(app)) == 1
    assert app.db.one("SELECT 1 FROM proactive_exits WHERE kind='handoff_goal'")


@pytest.mark.parametrize('mixed', [False, True])
def test_queued_import_is_rechecked_by_source_before_handoff(hist, mixed):
    """升级前已经排队的历史待办，不能借同项目另一段新会话开工。"""
    app = hist
    old, fresh = now() - 365 * 86400, now() - 2 * 86400
    add_session(app, 'node:mac2:/h/b.jsonl', 'old', '/p/a', old, '旧任务', '旧任务未完')
    with app.agent_db.write() as c:
        c.execute('UPDATE agent_ingest_files SET seen_at=? WHERE path=?', (now(), 'node:mac2:/h/b.jsonl'))
    add_session(app, 'node:mac2:/h/a.jsonl', 'live', '/p/a', fresh, '新任务', '任务未完')
    items = [{'title': '旧任务', 'ts': old, 'agent': 'claude', 'source': 'Claude Code · /p/a · 2025-01-01 · 会话 old'}]
    if mixed:
        items.append({'title': '新任务', 'ts': fresh, 'agent': 'claude', 'source': 'Claude Code · /p/a · 2026-12-15 · 会话 live'})
    with app.db.write() as c:
        c.execute("INSERT INTO history_candidates(cand_id,project,path,device,items,status,last_at,created_at,updated_at) "
                  "VALUES('legacy','node:mac2:/p/a','/p/a','mac2',?,'queued',?,?,?)", (json.dumps(items), fresh, now(), now()))
    started = refill(app)
    assert len(started) == int(mixed)
    assert not history_loop.candidates(app)
    if mixed:
        assert app.goals._row(started[0])['title'] == '新任务'
        assert '旧任务' not in app.goals._row(started[0])['description']
    else:
        assert not app.db.one("SELECT 1 FROM proactive_exits WHERE kind='handoff_goal'")

# ---------- history 读库都走登记线程（history_read 资源），读序 / 取消 / 唤醒时点不变 ----------
class _SegRound:
    def __init__(self, cursor=None):
        self.state = {"cursor": dict(cursor or {})}
        self.saved = []
        self.woken = []

    async def pause_point(self):
        return True

    def save(self, **patch):
        self.saved.append(patch)
        if patch.get("cursor"):
            self.state.setdefault("cursor", {}).update(patch["cursor"])

    def wake(self, when, reason=""):
        self.woken.append((when, reason))


def _session(key="k1", ts=40.0, ready=70.0):
    return {"key": key, "device": "", "project": "/p/a", "tool": "X", "sid": "s1", "ts": ts, "ready": ready}


async def _threads_drained(bg):
    for _ in range(200):
        if bg.count(kind="thread") == 0:
            return
        await asyncio.sleep(0.01)
    assert bg.count(kind="thread") == 0


async def test_one_project_reads_dropped_goals_and_candidates_off_loop(hist, fake_llm, monkeypatch):
    key = ("", "/p/old")
    add_session(hist, "/h/.claude/projects/old/s1.jsonl", "s1", key[1], now() - 86400, "迁移数据库", "还没迁完")
    fake_llm.responder = answer
    main = threading.get_ident()
    reads = []
    real_all = hist.db.all

    def track(sql, args=()):
        if "FROM goals WHERE status='retired'" in sql or "FROM history_candidates WHERE status IN ('dropped','removed')" in sql:
            reads.append(threading.get_ident())
        return real_all(sql, args)

    monkeypatch.setattr(hist.db, "all", track)
    await history_loop._one_project(hist, _Rnd(), key, history_loop.sessions(hist, project=key), history_loop.Pull())
    assert len(reads) == 2 and reads[0] == reads[1] != main


async def test_segment_initial_read_and_wake_are_registered_history_read_threads(hist, monkeypatch):
    app = hist
    bg = app.job_manager.bg
    main = threading.get_ident()
    reads, thread_calls = [], []
    real_thread = bg.thread

    async def spy(fn, *args, **kw):
        thread_calls.append((kw.get("kind"), kw.get("name")))
        return await real_thread(fn, *args, **kw)

    def fake_sessions(app_, **kw):
        reads.append(("sessions", threading.get_ident(), kw))
        return []

    def fake_next(app_, after):
        reads.append(("next_settle", threading.get_ident(), {"after": after}))
        return None

    async def belong(app_, rnd):
        reads.append(("belong", threading.get_ident(), {}))
        return ""

    monkeypatch.setattr(bg, "thread", spy)
    monkeypatch.setattr(history_loop, "sessions", fake_sessions)
    monkeypatch.setattr(history_loop, "_next_settle", fake_next)
    monkeypatch.setattr(history_loop.work_graph, "belong_step", belong)
    rnd = _SegRound()
    batch = int(history_loop.hpol("batch", 6))
    assert await history_loop.agent_sessions_segment(app, rnd) == ""
    assert rnd.woken == [("new_data", "")]
    assert [(kind, kw) for kind, _tid, kw in reads[:2]] == [("sessions", {"limit": batch}), ("next_settle", {"after": None})]
    assert reads[0][1] != main and reads[1][1] != main and reads[2] == ("belong", main, {})
    assert thread_calls == [("history_read", "history.sessions"), ("history_read", "history.next_settle")]
    await _threads_drained(bg)


async def test_segment_fallback_more_and_wake_keep_read_order(hist, monkeypatch):
    app = hist
    bg = app.job_manager.bg
    main = threading.get_ident()
    reads, thread_calls = [], []
    real_thread = bg.thread

    async def spy(fn, *args, **kw):
        thread_calls.append((kw.get("kind"), kw.get("name")))
        return await real_thread(fn, *args, **kw)

    outcomes = [[], [_session()], [], []]

    def fake_sessions(app_, **kw):
        reads.append(("sessions", threading.get_ident(), kw))
        return outcomes.pop(0)

    def fake_next(app_, after):
        reads.append(("next_settle", threading.get_ident(), {"after": after}))
        return 123456.0

    async def noop_project(*args, **kw):
        return None

    monkeypatch.setattr(bg, "thread", spy)
    monkeypatch.setattr(history_loop, "sessions", fake_sessions)
    monkeypatch.setattr(history_loop, "_next_settle", fake_next)
    monkeypatch.setattr(history_loop, "_one_project", noop_project)
    rnd = _SegRound({"new_at": 100.0, "old_at": 50.0})
    batch = int(history_loop.hpol("batch", 6))
    await history_loop.agent_sessions_segment(app, rnd)
    assert [(kind, kw) for kind, _tid, kw in reads] == [
        ("sessions", {"after": 100.0, "limit": batch}),
        ("sessions", {"before": 50.0, "limit": batch}),
        ("sessions", {"after": 100.0, "limit": 1}),
        ("sessions", {"before": 40.0, "limit": 1}),
        ("next_settle", {"after": 100.0}),
    ]
    assert all(tid != main for _kind, tid, _kw in reads)
    assert thread_calls == [("history_read", "history.sessions"), ("history_read", "history.sessions"),
                            ("history_read", "history.more"), ("history_read", "history.more"),
                            ("history_read", "history.next_settle")]
    assert rnd.woken == [(datetime.fromtimestamp(123456.0, tz=app.tasks.tz).isoformat(), "")]
    await _threads_drained(bg)


async def test_segment_more_short_circuits_and_wakes_now(hist, monkeypatch):
    app = hist
    bg = app.job_manager.bg
    main = threading.get_ident()
    reads, thread_calls = [], []
    real_thread = bg.thread

    async def spy(fn, *args, **kw):
        thread_calls.append((kw.get("kind"), kw.get("name")))
        return await real_thread(fn, *args, **kw)

    outcomes = [[_session()], [_session("other")]]

    def fake_sessions(app_, **kw):
        reads.append(("sessions", threading.get_ident(), kw))
        return outcomes.pop(0)

    def fail_next(*args, **kw):
        raise AssertionError("还有会话时不该算下次醒来时点")

    async def noop_project(*args, **kw):
        return None

    monkeypatch.setattr(bg, "thread", spy)
    monkeypatch.setattr(history_loop, "sessions", fake_sessions)
    monkeypatch.setattr(history_loop, "_next_settle", fail_next)
    monkeypatch.setattr(history_loop, "_one_project", noop_project)
    rnd = _SegRound({"new_at": 100.0, "old_at": 50.0})
    batch = int(history_loop.hpol("batch", 6))
    await history_loop.agent_sessions_segment(app, rnd)
    assert [(kind, kw) for kind, _tid, kw in reads] == [
        ("sessions", {"after": 100.0, "limit": batch}),
        ("sessions", {"after": 100.0, "limit": 1}),
    ]
    assert all(tid != main for _kind, tid, _kw in reads)
    assert thread_calls == [("history_read", "history.sessions"), ("history_read", "history.more")]
    assert rnd.woken == [("now", "")]
    await _threads_drained(bg)


async def test_history_read_queue_and_cancel_release_without_deadlock(hist, monkeypatch):
    from pam.jobs import policy, resources

    app = hist
    bg = app.job_manager.bg
    policy.override_resource("history_read", 1)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()

    def blocker():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)
        return "ok"

    def fake_next(app_, after):
        return 123456.0

    monkeypatch.setattr(history_loop, "_next_settle", fake_next)
    hold = asyncio.create_task(bg.thread(blocker, kind="history_read", name="history.blocker"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        rnd = _SegRound()
        task = asyncio.create_task(history_loop._wake_later(app, rnd, None))
        await asyncio.sleep(0.05)
        assert not task.done() and not rnd.woken  # 名额被占：排队等，不死锁也不抢跑
        usage = resources.shared().usage("history_read")
        assert usage.occupied == 1 and usage.waiting == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not rnd.woken
        usage = resources.shared().usage("history_read")
        assert usage.occupied == 1 and usage.waiting == 0
    finally:
        release.set()
        await hold
        await _threads_drained(bg)
    usage = resources.shared().usage("history_read")
    assert usage.occupied == 0 and usage.waiting == 0
    rnd = _SegRound()
    await history_loop._wake_later(app, rnd, None)
    assert rnd.woken == [(datetime.fromtimestamp(123456.0, tz=app.tasks.tz).isoformat(), "")]
    await _threads_drained(bg)


async def test_cancelling_running_history_read_abandons_worker_and_frees_quota(hist, monkeypatch):
    from pam.jobs import resources

    app = hist
    assert app.db.fts_settle()  # 开库的 db.fts_scrub 也登记在下方检查的线程列表里。
    bg = app.job_manager.bg
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()

    def slow_sessions(app_, **kw):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)
        return []

    monkeypatch.setattr(history_loop, "sessions", slow_sessions)
    rnd = _SegRound()
    task = asyncio.create_task(history_loop.agent_sessions_segment(app, rnd))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        rows = bg.status()["threads"]
        assert [(r["thread_kind"], r["name"], r["state"]) for r in rows] == [("history_read", "history.sessions", "abandoned")]
        assert not rnd.woken
    finally:
        release.set()
        await _threads_drained(bg)
    usage = resources.shared().usage("history_read")
    assert usage.occupied == 0 and usage.waiting == 0


def _seed_recent_session(app, path, sid, cwd, ts):
    st = {"sid": sid, "cwd": cwd, "title": "最近", "turns": 2, "last_ts": ts, "files": []}
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, size, mtime, offset, state, closed, seen_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (path, "claude", "claude", 10, ts, 10, json.dumps(st, ensure_ascii=False), 1, ts, ts))


def _insert_transcript(app, obs_id, *, raw_ref, ts, text, device="", sid=None, agent="claude", entities=None, body=True, created_at=None):
    from pam.agent_ingest import source_id

    ents = list(entities or [])
    if sid is not None:
        ents.insert(0, {"type": "privacy_session", "value": sid, "agent": agent, "sid": sid, "cwd": "/p/app",
                        "device_id": device or "", "session_file": raw_ref.split("#", 1)[0], "files": []})
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,raw_ref,device_id,content_hash,created_at)"
                  " VALUES(?,?,?,?,?,?,?,?,?)",
                  (obs_id, source_id(f"agent:{agent}"), "agent.transcript", ts, json.dumps(ents, ensure_ascii=False), raw_ref,
                   device or None, f"h-{obs_id}", ts if created_at is None else created_at))
        if body:
            c.execute("INSERT INTO agent_observation_bodies(obs_id,text) VALUES(?,?)", (obs_id, text))


async def test_recent_session_text_scans_hot_metadata_and_fetches_only_three_bodies(hist, monkeypatch):
    """chars 给的最近路径先分批查热元数据，收满 3 个合规 ID 才取对应正文；不再 JOIN 读整段正文；完整回读仍不截断。"""
    app = hist
    t0 = now() - 2 * 86400
    _seed_recent_session(app, "node:mac1:/h/app/s1.jsonl", "s1", "/p/app", t0)
    ref = "file:///h/app/s1.jsonl"
    for i in range(5):
        _insert_transcript(app, f"m{i}", raw_ref=f"{ref}#seg{i}.0", ts=t0 + i, device="mac1", sid="s1",
                           text=f"Claude Code · /p/app · 会话 s1\n\nMARK{i} " + "长" * (400 + i))
    s = history_loop.sessions(app, project=("mac1", "/p/app"))[0]

    calls = []
    real_all, real_one = app.agent_db.all, app.agent_db.one

    def spy_all(sql, args=()):
        calls.append(("all", sql, tuple(args)))
        return real_all(sql, args)

    def spy_one(sql, args=()):
        calls.append(("one", sql, tuple(args)))
        return real_one(sql, args)

    monkeypatch.setattr(app.agent_db, "all", spy_all)
    monkeypatch.setattr(app.agent_db, "one", spy_one)
    recent = history_loop.session_text(app, s, chars=10000)
    assert [m for m in ("MARK0", "MARK1", "MARK2", "MARK3", "MARK4") if m in recent] == ["MARK2", "MARK3", "MARK4"]
    assert recent.index("MARK2") < recent.index("MARK3") < recent.index("MARK4")
    assert all("JOIN observation_bodies" not in sql for _k, sql, _a in calls)  # noqa: E501
    meta = [sql for _k, sql, _a in calls if "FROM agent_observations o" in sql and "observation_bodies" not in sql]
    assert any("ORDER BY o.observed_at DESC, o.rowid DESC" in sql and "LIMIT ?" in sql for sql in meta)
    fetch = [args for _k, sql, args in calls if "SELECT obs_id, text FROM agent_observation_bodies WHERE obs_id IN" in sql]
    assert len(fetch) == 1 and set(fetch[0]) == {"m2", "m3", "m4"}

    calls.clear()
    full = history_loop.session_text(app, s)
    assert full.index("MARK0") < full.index("MARK1") < full.index("MARK2") < full.index("MARK3") < full.index("MARK4")
    assert all(f"MARK{i}" in full for i in range(5)) and full.count("长") == sum(400 + i for i in range(5))


async def test_recent_session_text_invalid_and_bodyless_rows_do_not_crowd_out(hist):
    """同 ref 异设备 / 异 sid、晚到无效行、缺正文都不能挤掉合法行；同时间戳保留原 rowid 顺序。"""
    app = hist
    t0 = now() - 2 * 86400
    _seed_recent_session(app, "node:mac1:/h/app/s1.jsonl", "s1", "/p/app", t0)
    ref = "file:///h/app/s1.jsonl"
    for i in range(35):
        _insert_transcript(app, f"bad{i}", raw_ref=f"{ref}#seg{i}.0", ts=t0 + 1900 - i, device="mac1", sid="other",
                           text=f"Claude Code · /p/app · 会话 other\n\nWRONG_SID_{i}")
    _insert_transcript(app, "wrongdev", raw_ref=f"{ref}#seg90.0", ts=t0 + 1800, device="mac2", sid="s1",
                       text="Claude Code · /p/app · 会话 s1\n\nWRONG_DEV")
    _insert_transcript(app, "nobody", raw_ref=f"{ref}#seg91.0", ts=t0 + 1790, device="mac1", sid="s1",
                       text="Claude Code · /p/app · 会话 s1\n\nNOBODY", body=False)
    _insert_transcript(app, "oldbad", raw_ref=f"{ref}#seg92.0", ts=t0 + 1780, device="mac1", entities=[],
                       text="Claude Code · /p/app · 会话 other\n\nWRONG_OLD")
    _insert_transcript(app, "a", raw_ref=f"{ref}#seg93.0", ts=t0 + 1500, device="mac1", sid="s1",
                       text="Claude Code · /p/app · 会话 s1\n\nMARK_A")
    _insert_transcript(app, "b", raw_ref=f"{ref}#seg94.0", ts=t0 + 1400, device="mac1", sid="s1",
                       text="Claude Code · /p/app · 会话 s1\n\nMARK_B")
    _insert_transcript(app, "c", raw_ref=f"{ref}#seg95.0", ts=t0 + 1400, device="mac1", sid="s1",
                       text="Claude Code · /p/app · 会话 s1\n\nMARK_C")
    _insert_transcript(app, "old", raw_ref=f"{ref}#seg96.0", ts=t0 + 1300, device="mac1", sid="s1",
                       text="Claude Code · /p/app · 会话 s1\n\nMARK_OLD")
    s = history_loop.sessions(app, project=("mac1", "/p/app"))[0]
    text = history_loop.session_text(app, s, chars=10000)
    assert text == "\n\n".join(["MARK_B", "MARK_C", "MARK_A"])
    assert "WRONG" not in text and "NOBODY" not in text and "MARK_OLD" not in text


async def test_recent_legacy_rows_confirm_header_from_first_line_only(hist, monkeypatch):
    """无 privacy_session 的旧数据只在需要时取首行确认会话身份，不预读所有正文；完整正文只为选中的 3 条读取。"""
    app = hist
    t0 = now() - 2 * 86400
    _seed_recent_session(app, "/h/old/s1.jsonl", "s1", "/p/old", t0)
    ref = "file:///h/old/s1.jsonl"
    for i in range(4):
        _insert_transcript(app, f"old{i}", raw_ref=f"{ref}#seg{i}.0", ts=t0 + i, device="", entities=[],
                           text=f"Claude Code · /p/old · 会话 s1\n\nMARK_OLD_{i}")
    _insert_transcript(app, "oldbadline", raw_ref=f"{ref}#seg9.0", ts=t0 + 9, device="", entities=[],
                       text="Claude Code · /p/old · 会话 other\n\n" + "WRONG_BODY" * 100)
    s = history_loop.sessions(app, project=("", "/p/old"))[0]

    calls = []
    real_all, real_one = app.agent_db.all, app.agent_db.one

    def spy_all(sql, args=()):
        calls.append(("all", sql, tuple(args)))
        return real_all(sql, args)

    def spy_one(sql, args=()):
        calls.append(("one", sql, tuple(args)))
        return real_one(sql, args)

    monkeypatch.setattr(app.agent_db, "all", spy_all)
    monkeypatch.setattr(app.agent_db, "one", spy_one)
    text = history_loop.session_text(app, s, chars=10000)
    assert [m for m in ("MARK_OLD_0", "MARK_OLD_1", "MARK_OLD_2", "MARK_OLD_3") if m in text] == ["MARK_OLD_1", "MARK_OLD_2", "MARK_OLD_3"]
    assert "WRONG_BODY" not in text
    assert all("JOIN observation_bodies" not in sql for _k, sql, _a in calls)
    first_line_probes = [args for k, sql, args in calls if k == "one" and "observation_bodies" in sql and "substr(" in sql]
    assert set(args[0] for args in first_line_probes) == {"oldbadline", "old3", "old2", "old1"}
    fetch = [args for _k, sql, args in calls if "SELECT obs_id, text FROM agent_observation_bodies WHERE obs_id IN" in sql]
    assert len(fetch) == 1 and set(fetch[0]) == {"old1", "old2", "old3"}


async def test_segment_empty_batch_wakes_and_belongs_like_before(hist, monkeypatch):
    """没有会话可读：先算醒来时点，再归一小批目录；两步都走登记线程且先后的 await 点不变。"""
    app = hist
    bg = app.job_manager.bg
    main = threading.get_ident()
    events = []

    def fake_sessions(app_, **kw):
        events.append(("sessions", threading.get_ident()))
        return []

    def fake_next(app_, after):
        events.append(("next_settle", threading.get_ident()))
        return None

    async def belong(app_, rnd):
        events.append(("belong", threading.get_ident()))
        return "belonged"

    monkeypatch.setattr(history_loop, "sessions", fake_sessions)
    monkeypatch.setattr(history_loop, "_next_settle", fake_next)
    monkeypatch.setattr(history_loop.work_graph, "belong_step", belong)
    rnd = _SegRound()
    assert await history_loop.agent_sessions_segment(app, rnd) == "belonged"
    assert events[0][0] == "sessions" and events[1][0] == "next_settle" and events[2] == ("belong", main)
    assert events[0][1] != main and events[1][1] != main
    assert rnd.woken == [("new_data", "")]
    await _threads_drained(bg)


@pytest.mark.parametrize("dup_mode", ["same", "pairs"])
async def test_recent_session_text_paginates_without_rescanning_invalid_rows(hist, dup_mode):
    """同源同 ref 下大量异 sid 无效元数据：分页严格按索引区间向前 seek，4 倍数据不再平方退化，且仍按旧到新返回 3 条合规正文。"""
    app = hist
    t0 = now() - 2 * 86400
    ref = "file:///h/app/s1.jsonl"
    _seed_recent_session(app, "node:mac1:/h/app/s1.jsonl", "s1", "/p/app", t0)

    def stamp(i):
        return t0 if dup_mode == "same" else t0 + i // 2

    for i in range(3):
        _insert_transcript(app, f"ok{i}", raw_ref=f"{ref}#seg{i}.0", ts=stamp(i), device="mac1", sid="s1",
                           text=f"Claude Code · /p/app · 会话 s1\n\nMARK_{i}")
    s = history_loop.sessions(app, project=("mac1", "/p/app"))[0]

    from pam.agent_ingest import source_id

    source = source_id("agent:claude")
    ents = json.dumps([{"type": "privacy_session", "value": "other", "agent": "claude", "sid": "other", "cwd": "/p/app",
                        "device_id": "mac1", "session_file": ref, "files": []}], ensure_ascii=False)
    next_invalid = 0

    def add_invalid(count):
        nonlocal next_invalid
        rows = []
        for _ in range(count):
            i = next_invalid
            next_invalid += 1
            ts = stamp(3 + i)
            rows.append((f"bad{i}", source, "agent.transcript", ts, ents, f"{ref}#bad{i}.0", "mac1", f"h-bad{i}", ts))
        with app.agent_db.write() as c:
            c.executemany("INSERT INTO agent_observations(id,source,kind,observed_at,entities,raw_ref,device_id,content_hash,created_at)"
                          " VALUES(?,?,?,?,?,?,?,?,?)", rows)

    def measure():
        calls = 0

        def tick():
            nonlocal calls
            calls += 1
            return 0

        with app.agent_db.write() as c:
            c.set_progress_handler(tick, 100)
            try:
                text = history_loop.session_text(app, s, chars=10000)
            finally:
                c.set_progress_handler(None, 0)
        return text, calls

    expected = "\n\n".join(f"MARK_{i}" for i in range(3))
    add_invalid(512)
    text512, steps512 = measure()
    assert text512 == expected
    add_invalid(1536)
    text2048, steps2048 = measure()
    assert text2048 == expected
    assert steps512 > 0
    assert steps2048 < steps512 * 6


def test_session_text_reads_consistent_snapshot_across_ttl(hist, monkeypatch):
    """元数据页返回后、正文读取前另一连接按 TTL 清掉一条：首次仍读同一快照的原 3 条，下一次只剩 2 条。"""
    app = hist
    t0 = now() - 2 * 86400
    _seed_recent_session(app, "node:mac1:/h/app/s1.jsonl", "s1", "/p/app", t0)
    ref = "file:///h/app/s1.jsonl"
    for i in range(3):
        _insert_transcript(app, f"m{i}", raw_ref=f"{ref}#seg{i}.0", ts=t0 + i, device="mac1", sid="s1",
                           text=f"Claude Code · /p/app · 会话 s1\n\nMARK{i}")
    s = history_loop.sessions(app, project=("mac1", "/p/app"))[0]
    real_all = app.agent_db.all
    fired = False

    def spy_all(sql, args=()):
        nonlocal fired
        rows = real_all(sql, args)
        if not fired and "FROM agent_observations o" in sql and "observation_bodies" not in sql:
            fired = True
            conn = sqlite3.connect(app.agent_db.path, timeout=5, isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("UPDATE agent_observations SET raw_ref=NULL, entities='[]' WHERE id=?", ("m1",))
                conn.execute("UPDATE agent_observation_bodies SET text=? WHERE obs_id=?", ("过期占位", "m1"))
                conn.execute("COMMIT")
            finally:
                conn.close()
        return rows

    monkeypatch.setattr(app.agent_db, "all", spy_all)
    assert history_loop.session_text(app, s, chars=10000) == "\n\n".join(["MARK0", "MARK1", "MARK2"])
    assert fired
    assert history_loop.session_text(app, s, chars=10000) == "\n\n".join(["MARK0", "MARK2"])


@pytest.mark.parametrize("chars", [10000, None])
def test_session_text_skips_observation_with_blocked_metadata(hist, monkeypatch, chars):
    """同源同设备同 sid 的观察在 privacy_session.files 带屏蔽路径：两种模式都不读正文、不返回文本。"""
    from pam.mem.privacy_scope import PrivacyScope

    app = hist
    t0 = now() - 2 * 86400
    _seed_recent_session(app, "node:mac1:/h/app/s1.jsonl", "s1", "/p/app", t0)
    ref = "file:///h/app/s1.jsonl"
    for i in range(3):
        _insert_transcript(app, f"clean{i}", raw_ref=f"{ref}#seg{i}.0", ts=t0 + i, device="mac1", sid="s1",
                           text=f"Claude Code · /p/app · 会话 s1\n\nCLEAN_{i}")
    blocked_dir = "/synthetic/blocked-history-064"
    ents = [{"type": "privacy_session", "value": "s1", "agent": "claude", "sid": "s1", "cwd": "/p/app",
             "device_id": "mac1", "session_file": ref, "files": [blocked_dir + "/secret.txt"]}]
    _insert_transcript(app, "blocked", raw_ref=f"{ref}#seg9.0", ts=t0 + 9, device="mac1", entities=ents,
                       text="Claude Code · /p/app · 会话 s1\n\nBLOCKED_BODY_MARKER")
    s = history_loop.sessions(app, project=("mac1", "/p/app"))[0]

    calls = []
    real_all, real_one = app.agent_db.all, app.agent_db.one

    def spy_all(sql, args=()):
        calls.append((sql, tuple(args)))
        return real_all(sql, args)

    def spy_one(sql, args=()):
        calls.append((sql, tuple(args)))
        return real_one(sql, args)

    monkeypatch.setattr(app.agent_db, "all", spy_all)
    monkeypatch.setattr(app.agent_db, "one", spy_one)
    text = history_loop.session_text(app, s, chars=chars, scope=PrivacyScope((blocked_dir,), (), ()))
    assert "BLOCKED_BODY_MARKER" not in text
    assert [m for m in ("CLEAN_0", "CLEAN_1", "CLEAN_2") if m in text] == ["CLEAN_0", "CLEAN_1", "CLEAN_2"]
    assert not [args for sql, args in calls if "observation_bodies" in sql and "blocked" in tuple(map(str, args))]


@pytest.mark.parametrize("chars", [10000, None])
def test_session_text_closed_device_never_queries_observation_bodies(hist, monkeypatch, chars):
    """设备读取已关闭：直接返回空，不查询 observation_bodies。"""
    app = hist
    t0 = now() - 2 * 86400
    _seed_recent_session(app, "node:mac1:/h/app/s1.jsonl", "s1", "/p/app", t0)
    ref = "file:///h/app/s1.jsonl"
    for i in range(3):
        _insert_transcript(app, f"m{i}", raw_ref=f"{ref}#seg{i}.0", ts=t0 + i, device="mac1", sid="s1",
                           text=f"Claude Code · /p/app · 会话 s1\n\nMARK{i}")
    s = history_loop.sessions(app, project=("mac1", "/p/app"))[0]
    from pam.agent_ingest import source_id

    source = source_id("agent:claude")
    app.ingest.register_source(source, platform="macos", origin_kind="agent_runtime")
    app.ingest.set_device_switch(source, "mac1", False)

    calls = []
    real_all, real_one = app.agent_db.all, app.agent_db.one

    def spy_all(sql, args=()):
        calls.append((sql, tuple(args)))
        return real_all(sql, args)

    def spy_one(sql, args=()):
        calls.append((sql, tuple(args)))
        return real_one(sql, args)

    monkeypatch.setattr(app.agent_db, "all", spy_all)
    monkeypatch.setattr(app.agent_db, "one", spy_one)
    assert history_loop.session_text(app, s, chars=chars) == ""
    assert not [sql for sql, _args in calls if "observation_bodies" in sql]
