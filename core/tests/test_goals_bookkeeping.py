# 目标记账管线（B:goals-tasks-prompts P2-3）：policy 读取、没有新对话也刷新过就结束、提议 → 评估 → 代码校验 → 写入、
# 用户目标不在后台关（说做完了只记待确认进展）、追踪关着时不碰追踪项、pulse 每天最多一次且不改本轮已动过的目标、
# 后台关追踪项不播庆祝、账本带说明并限条数、水位推进、提示词拼装。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_goals_bookkeeping.py
from conftest import finish, step_of
from pam.base import design
from pam import prompts
from pam.tasking.goals_bookkeeping import PULSED, WM


def override(app, text: str):
    p = app.cfg.data_dir / "design" / "policies" / "goals.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def msg_ids(app, role=None):
    q = "SELECT message_id FROM messages WHERE session_id='main'" + (" AND role=?" if role else "") + " ORDER BY created_at"
    return [r["message_id"] for r in app.db.all(q, (role,) if role else ())]


def responder(steps: dict, seen: list):
    def r(m, role, t):
        st = step_of(m)
        seen.append((st, m[0]["content"]))
        out = steps.get(st)
        return out(m) if callable(out) else (out or finish(outcome="no_change", reason="无"))
    return r


def test_policy_defaults_and_builtin_job(app):
    p = design.policy("goals")
    assert p.get("bookkeeping.enabled") is True and p.get("bookkeeping.schedule") == "hourly@50" and p.get("bookkeeping.chunk_messages") == 40
    job = app.db.one("SELECT kind, enabled, is_heartbeat FROM tasks WHERE job_id='heartbeat-goals-bookkeeping'")
    assert job == {"kind": "goals_bookkeeping", "enabled": 1, "is_heartbeat": 1}
    assert all(t["job_id"] != "heartbeat-goals-bookkeeping" for t in app.tasks.visible())  # 内部作业不进目标页
    override(app, "[bookkeeping]\nenabled = false\n")
    app.tasks.ensure_builtin()
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id='heartbeat-goals-bookkeeping'")["enabled"] == 0


async def test_no_signal_ends_without_model(app, fake_llm):
    app.db.kv_set(PULSED, "never")
    r = await app.goals_bookkeeping.run()  # 没有目标、没有对话：不跑 pulse
    assert r["outcome"] == "no_new_signal" and not fake_llm.calls


async def test_update_applied_and_user_goal_close_needs_user_words(app, fake_llm):
    g = app.goals.create("准备半马", "每周跑三次")
    other = app.goals.create("学西班牙语", "刚开始")
    app.session_store.add_message("main", "user", "半马报上名了，11 月 20 号比赛")
    app.session_store.add_message("main", "assistant", "西班牙语那个目标应该算完成了吧")
    u, a = msg_ids(app, "user")[0], msg_ids(app, "assistant")[0]
    ops = [{"action": "update", "goal_id": g["goal_id"], "momentum": "11 月 20 日比赛，已报名", "update_title": "报名了半马", "update_summary": "比赛在 11 月 20 日",
            "evidence": [f"msg:{u}"], "reason": "报名"},
           {"action": "update", "goal_id": g["goal_id"], "momentum": "正在推进", "evidence": [f"msg:{u}"], "reason": "重复"},
           {"action": "close", "goal_id": other["goal_id"], "evidence": [f"msg:{a}"], "reason": "助理觉得完成了"}]
    seen = []
    fake_llm.responder = responder({
        "goals_bookkeeping/propose": finish(ops=ops),
        "goals_bookkeeping/evaluate": finish(decisions=[{"group": "g1", "keep": 1, "reason": "新事实"}, {"group": "g2", "keep": 1, "reason": "试试"}]),
        "goals_bookkeeping/pulse": finish(outcome="no_change", reason="都对"),
    }, seen)
    r = await app.goals_bookkeeping.run()
    assert r["applied"] == {"updated": [g["goal_id"]]}
    got = app.goals.get(g["goal_id"])
    assert got["momentum"] == "11 月 20 日比赛，已报名" and got["updates"][0]["title"] == "报名了半马"
    assert app.goals.get(other["goal_id"])["status"] == "active"  # 只有助理的话，不关用户目标
    verify = app.db.one("SELECT output FROM workflow_steps WHERE run_id=? AND step='verify'", (r["run_id"],))["output"]
    assert "用户目标的进展要有用户自己的话作依据" in verify
    order = [s for s, _ in seen]
    assert order == ["goals_bookkeeping/propose", "goals_bookkeeping/evaluate", "goals_bookkeeping/pulse"]
    assert "goal_id=" + g["goal_id"] in seen[0][1] and f"msg:{u}" in seen[0][1] and "现在不开追踪项" in seen[0][1]
    assert float(app.db.kv_get(WM)) >= app.db.one("SELECT MAX(created_at) AS t FROM messages")["t"]
    # 再跑一次：没有新对话、今天已刷新，直接结束
    n = len(fake_llm.calls)
    assert (await app.goals_bookkeeping.run())["outcome"] == "no_new_signal" and len(fake_llm.calls) == n


async def test_tracking_create_gated_and_pulse_closes_only_tracking(app, fake_llm):
    goal = app.goals.create("存钱买房", "每月存 5000")
    app.session_store.add_message("main", "user", "周五晚上七点订了四个人的川菜馆，帮我盯着")
    u = msg_ids(app, "user")[0]
    create = {"action": "create", "title": "周五川菜馆订位", "momentum": "周五 19:00，四人", "evidence": [f"msg:{u}"], "reason": "订位"}
    fake_llm.responder = responder({"goals_bookkeeping/propose": finish(ops=[create]),
                                    "goals_bookkeeping/evaluate": finish(decisions=[{"group": "g1", "keep": 1, "reason": "新事"}])}, [])
    r = await app.goals_bookkeeping.run()
    assert "created" not in r["applied"] and not app.goals.list("active", source="assistant_tracking")  # 追踪开关默认关

    override(app, "[tracking]\nenabled = true\n")
    app.db.kv_set(WM, "0")
    app.db.kv_set(PULSED, "")
    track = app.goals.create("快递单 SF123", "等送达", source="assistant_tracking")

    def pulse(m):
        return finish(refresh=[{"goal_id": goal["goal_id"], "momentum": "本月已存 5000", "reason": "x"}],
                      close=[{"goal_id": track["goal_id"], "reason": "已送达"}, {"goal_id": goal["goal_id"], "reason": "不该关"}])
    fake_llm.responder = responder({"goals_bookkeeping/propose": finish(ops=[create]),
                                    "goals_bookkeeping/evaluate": finish(decisions=[{"group": "g1", "keep": 1, "reason": "新事"}]),
                                    "goals_bookkeeping/pulse": pulse}, [])
    r = await app.goals_bookkeeping.run()
    assert len(r["applied"]["created"]) == 1 and r["applied"]["closed"] == [track["goal_id"]] and r["applied"]["refreshed"] == [goal["goal_id"]]
    assert app.goals.get(goal["goal_id"])["status"] == "active" and app.goals.get(goal["goal_id"])["momentum"] == "本月已存 5000"
    assert app.goals.get(r["applied"]["created"][0])["source"] == "assistant_tracking"


async def test_evidence_outside_window_dropped(app, fake_llm):
    g = app.goals.create("读完三体", "")
    app.session_store.add_message("main", "user", "三体读到第二部了")
    fake_llm.responder = responder({"goals_bookkeeping/propose": finish(ops=[{"action": "update", "goal_id": g["goal_id"], "momentum": "读到第二部",
                                                                              "evidence": ["msg:nope"], "reason": "x"}]),
                                    "goals_bookkeeping/evaluate": finish(decisions=[{"group": "g1", "keep": 1, "reason": "x"}])}, [])
    r = await app.goals_bookkeeping.run()
    assert r["applied"] == {} and app.goals.get(g["goal_id"])["momentum"] == ""


def goal_events(app, gid):
    import json
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type='goal.updated' ORDER BY seq") if gid in r["payload"]]


async def test_user_goal_close_becomes_pending_update(app, fake_llm):
    g = app.goals.create("准备半马", "每周跑三次", "目标是 2 小时内完赛")
    app.session_store.add_message("main", "user", "半马跑完了，1 小时 58 分")
    u = msg_ids(app, "user")[0]
    seen = []
    fake_llm.responder = responder({
        "goals_bookkeeping/propose": finish(ops=[{"action": "close", "goal_id": g["goal_id"], "evidence": [f"msg:{u}"], "reason": "跑完了"}]),
        "goals_bookkeeping/evaluate": finish(decisions=[{"group": "g1", "keep": 1, "reason": "他说了"}]),
        "goals_bookkeeping/pulse": finish(refresh=[{"goal_id": g["goal_id"], "momentum": "覆盖", "reason": "x"}], close=[]),
    }, seen)
    r = await app.goals_bookkeeping.run()
    got = app.goals.get(g["goal_id"])
    assert got["status"] == "active" and r["applied"] == {"updated": [g["goal_id"]]}
    assert got["updates"][0]["title"] == "说已经做完了，待确认" and got["momentum"] == ""  # pulse 不改本轮动过的目标
    assert "目标是 2 小时内完赛" in seen[0][1] and "工作文件：goals/准备半马/GOAL.md" in seen[0][1]  # 账本带说明与工作文件
    assert not any(e.get("completed") for e in goal_events(app, g["goal_id"]))
    assert "待确认" in prompts.assemble("user_chat", {})


async def test_pulse_once_a_day_even_with_ops(app, fake_llm):
    g = app.goals.create("读完三体", "")
    app.goals.create("存钱买房", "")
    app.session_store.add_message("main", "user", "三体读到第二部了")
    seen = []

    def propose(m):
        u = msg_ids(app, "user")[-1]
        return finish(ops=[{"action": "update", "goal_id": g["goal_id"], "momentum": "读到第二部", "evidence": [f"msg:{u}"], "reason": "x"}])
    fake_llm.responder = responder({"goals_bookkeeping/propose": propose,
                                    "goals_bookkeeping/evaluate": finish(decisions=[{"group": "g1", "keep": 1, "reason": "x"}])}, seen)
    await app.goals_bookkeeping.run()
    assert [s for s, _ in seen].count("goals_bookkeeping/pulse") == 1
    app.session_store.add_message("main", "user", "第二部也读完了")
    await app.goals_bookkeeping.run()
    assert [s for s, _ in seen].count("goals_bookkeeping/pulse") == 1 and [s for s, _ in seen].count("goals_bookkeeping/propose") == 2


async def test_tracking_off_pulse_ignores_tracking_and_close_no_celebration(app, fake_llm):
    goal = app.goals.create("存钱买房", "")
    track = app.goals.create("快递单 SF123", "等送达", source="assistant_tracking")  # 旧数据
    seen = []
    fake_llm.responder = responder({"goals_bookkeeping/pulse": finish(refresh=[], close=[{"goal_id": track["goal_id"], "reason": "已送达"}])}, seen)
    await app.goals_bookkeeping.run()
    assert app.goals.get(track["goal_id"])["status"] == "active"
    pulse_in = [c for st, c in seen if st == "goals_bookkeeping/pulse"][0]
    assert goal["goal_id"] in pulse_in and track["goal_id"] not in pulse_in
    override(app, "[tracking]\nenabled = true\n")
    app.db.kv_set(PULSED, "")
    await app.goals_bookkeeping.run()
    assert app.goals.get(track["goal_id"])["status"] == "completed"
    assert not any(e.get("completed") for e in goal_events(app, track["goal_id"]))  # 后台关的不播庆祝
    other = app.goals.create("学西班牙语", "")
    app.goals.update(other["goal_id"], status="completed")  # 对话里关的照常播
    assert any(e.get("completed") for e in goal_events(app, other["goal_id"]))


def test_ledger_keeps_closed_tracking_items_however_old_and_active_first(app):
    """G-07：关掉多久的追踪项还能重开不由天数定——账本里照带（标着已完成和日期），他是不是要重新开始由提议那一步看对话判断；
    旧覆盖文件里留着 reopen_days 不报错；条数满了先留进行中的。"""
    override(app, "[bookkeeping]\nreopen_days = 14\nledger_limit = 3\n")
    old = app.goals.create("盯上个月那单退款", "", source="assistant_tracking")
    app.goals.update(old["goal_id"], status="completed", celebrate=False)
    with app.db.write() as c:
        c.execute("UPDATE goals SET completed_at=completed_at-86400*60 WHERE goal_id=?", (old["goal_id"],))
    for t in ("一", "二"):
        app.goals.create(f"目标{t}", "")
    text = app.goals_bookkeeping._ledger_text(True)
    assert "盯上个月那单退款" in text and "已完成" in text and text.index("目标") < text.index("盯上个月那单退款")
    assert "盯上个月那单退款" not in app.goals_bookkeeping._ledger_text(False)  # 追踪关着不带追踪项
    app.goals.create("目标三", "")
    text = app.goals_bookkeeping._ledger_text(True)
    assert text.count("goal_id=") == 3 and "盯上个月那单退款" not in text  # 条数满了：进行中的先


def test_ledger_limit(app):
    override(app, "[bookkeeping]\nledger_limit = 2\n")
    for t in ("一", "二", "三"):
        app.goals.create(f"目标{t}", "")
    text = app.goals_bookkeeping._ledger_text(False)
    assert text.count("goal_id=") == 2


def pull(app, goal_id: str):
    """把目标标成 Familiar 从别的 AI 工具会话接来的（loop_cfg.origin），source 仍是 user_goal，和线上一样。"""
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop_cfg=? WHERE goal_id=?", ('{"origin": "agent_history"}', goal_id))


def test_is_user_goal_single_predicate(app):
    from pam.tasking.goals import is_user_goal
    mine = app.goals.create("天津往返", "")
    pulled = app.goals.create("接来的目标", "")
    track = app.goals.create("追踪油价", source="assistant_tracking")
    pull(app, pulled["goal_id"])
    rows = {g["title"]: g for g in app.db.all("SELECT * FROM goals")}
    assert is_user_goal(rows["天津往返"]) and not is_user_goal(rows["接来的目标"]) and not is_user_goal(rows["追踪油价"])
    assert is_user_goal({"source": None, "loop_cfg": None}) and is_user_goal({"loop_cfg": "{坏的"})


def test_ledger_user_goals_first_not_crowded_out(app):
    override(app, "[bookkeeping]\nledger_limit = 2\n")
    for i in range(3):  # 接来的目标更新得更勤：按更新时间排会把用户的挤出去
        pull(app, app.goals.create(f"接来{i}", "")["goal_id"])
    mine = app.goals.create("我的天津行程", "")
    with app.db.write() as c:
        c.execute("UPDATE goals SET updated_at=updated_at-1000 WHERE goal_id=?", (mine["goal_id"],))
    text = app.goals_bookkeeping._ledger_text(False)
    assert text.count("goal_id=") == 2 and mine["goal_id"] in text


async def test_pulse_keeps_user_goals_when_pulled_exceed_limit(app, fake_llm):
    override(app, "[bookkeeping]\npulse_limit = 2\n")
    pulled = [app.goals.create(f"接来{i}", "")["goal_id"] for i in range(5)]  # 创建在前：按创建顺序截断会占满名额
    for gid in pulled:
        pull(app, gid)
    mine = app.goals.create("我的天津行程", "")["goal_id"]
    app.session_store.add_message("main", "user", "随便聊聊")
    seen = []
    fake_llm.responder = responder({}, seen)
    await app.goals_bookkeeping.run()
    pulse = [c for s, c in seen if s == "goals_bookkeeping/pulse"]
    assert pulse and f'goal_id="{mine}"' in pulse[0] and pulse[0].count("<goal goal_id=") == 2
