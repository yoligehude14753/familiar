# 主动产出的交付规则（proactive_deliver.py，design §6.16）：一次性直接交；0.3.9.8 起 auto_goal 默认关（只推一步），make 交了后续步骤也只交一份。
# 下面测自动转目标的用例先写 policy 覆盖 <data_dir>/design/policies/proactive_work.toml 打开 auto_goal（make schema 里没有 next_steps 了，
# 假模型多交的字段照样被收下）：后续步骤 → 自动转目标 + 子目标 + 目标旁聊 + 串行入队；推测背景 / 自动目标满了 → 只交一份；匹配到用户目标就挂它；
# 中间步骤不进主聊天、第一步和最后一步出 proactive_card；失败的一步跳过接着做；一步又给出后续步骤就追加（持续）；
# 没有「继续做 / 转成任务」。
# 跑：cd core && nice -n 15 uv run pytest tests/test_proactive_deliver.py -q
from __future__ import annotations

import json
import re
from datetime import datetime

import pytest
from conftest import finish, internal_events, step_of

from pam.initiative import proactive_settings as ps
from pam.initiative import proactive_work as pw
from pam.store.db import now
from pam.chat.sidechat import listed_sql

REPORT = "一句话结论：整理好了。\n正文……\n出处：https://example.com/a"
STEPS = [{"title": "沿途住宿清单", "ask": "按路段列出可订住宿"}, {"title": "高反预防要点", "ask": "整理高反预防和应急药品"}]
FIRST = {"title": "川藏线路况资料", "format": "md", "summary": "按路段整理了 10 月路况。", "content": "# 川藏线路况\n\n正文",
         "next_steps": STEPS, "goal_title": "准备川藏线自驾"}
TRIGGER = {"kind": "ingest.updated", "ref": "file:Downloads/川藏线路书.pdf", "summary": "下载了一份川藏线路书",
           "material": [{"ref": "file:Downloads/川藏线路书.pdf", "title": "川藏线路书", "excerpt": "成都—理塘—拉萨"}]}
BRIEF = {"ask": "整理川藏线沿途路况", "reason": "他保存了路书", "title": "川藏线资料", "fp": "t1"}


def claim(app, text="在准备川藏线自驾") -> str:
    cid = f"claim_{int(now() * 1e6) % 10**12:012d}"
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,created_at) VALUES(?,?,?,?,?,?)", (cid, "fact", text, "file", "kept", now()))
    return cid


def md(title, **extra):
    return {"title": title, "format": "md", "summary": f"{title}的摘要", "content": f"# {title}\n\n正文", **extra}


def by_title(table: dict, default=None):
    """make 步按「工作标题：X」挑结果；研究步交报告。"""
    def r(messages, role, tools):
        if step_of(messages) != "proactive_work/make":
            return REPORT
        m = re.search(r"工作标题：(.+)", messages[0]["content"])  # 任务在系统提示里（pipeline_step 块集）
        key = m.group(1).strip() if m else ""
        return finish(**(table.get(key) or default or md(key or "未命名")))
    return r


@pytest.fixture(autouse=True)
def quiet_front(monkeypatch):
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)


@pytest.fixture(autouse=True)
def daytime(monkeypatch):
    """主聊天预览卡要过通知节制，安静时段（默认 23:00–08:00）里先存着不发：「现在」固定成当天（用户时区）15:00，不随跑测试的钟点。"""
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app: datetime.now(ps.tz(app)).replace(hour=15, minute=0, second=0, microsecond=0))


def auto_goal(app) -> None:
    """打开自动转目标（默认关）：写运行时覆盖，design.policy 按 mtime 热加载。"""
    p = app.cfg.data_dir / "design" / "policies" / "proactive_work.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("auto_goal = true\n")


def done_events(app) -> list[dict]:
    return internal_events(app, pw.PROACTIVE_WORK_DONE)


async def run(app, brief=BRIEF, claims=None, timeout=60) -> dict:
    r = app.proactive_work.enqueue(TRIGGER, claims or [claim(app)], brief)
    await app.proactive_work.wait_idle(timeout)
    return app.proactive_work.get(r["work_id"])


# ---------- 一次性：没有后续步骤 → 结果直接交，没有目标、没有计划 ----------
async def test_single_deliverable_is_delivered_once(app, fake_llm):
    fake_llm.responder = by_title({}, default=md("川藏线路况资料"))
    w = await run(app)
    assert w["status"] == "succeeded"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_plans")["n"] == 0
    ev = done_events(app)
    assert len(ev) == 1 and ev[0]["channel"] == "main" and "plan" not in ev[0]
    assert app.goals.get(w["goal_id"])["title"] == "主动发现"
    assert app.goals.get(w["goal_id"])["status"] == "retired"
    assert app.goals.list("active") == []
    items = app.proactive_exits.list("done")
    assert len(items) == 1 and items[0]["artifact_id"] == w["artifact_id"] and items[0]["status"] == "new"


async def test_auto_goal_off_by_default_delivers_once(app, fake_llm):
    """默认 auto_goal=false：make 照样交了 next_steps / goal_title（schema 外的字段不报错），也只交一份，不开目标、不排后续步骤。"""
    fake_llm.responder = by_title({"川藏线资料": FIRST})
    w = await run(app)
    assert w["status"] == "succeeded", w.get("error")
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_plans")["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_work")["n"] == 1
    assert app.goals.get(w["goal_id"])["title"] == "主动发现" and not app.db.one("SELECT 1 AS x FROM goals WHERE title='准备川藏线自驾'")
    assert app.db.one("SELECT reason FROM proactive_log WHERE item_key=?", (f"deliver:{w['work_id']}",))["reason"] == "自动转目标已关"
    ev = done_events(app)
    assert len(ev) == 1 and ev[0]["channel"] == "main" and "plan" not in ev[0]


# ---------- 多步：自动转目标 → 子目标 → 旁聊 → 串行做完 → 目标页进展 ----------
async def test_multi_step_becomes_goal_with_subgoals_thread_and_runs_to_end(app, fake_llm):
    auto_goal(app)
    fake_llm.responder = by_title({"川藏线资料": FIRST})
    w = await run(app)
    assert w["status"] == "succeeded", w.get("error")
    # 新目标：标题取 goal_title，归「追踪」组；「主动发现」没被建出来
    g = app.goals.get(w["goal_id"])
    assert g["title"] == "准备川藏线自驾" and g["source"] == "assistant_tracking" and g["summary"] == FIRST["summary"]
    assert app.proactive_work.discovery_goal_id() is None
    # 两个后续步骤 → 两个子目标；全部做完后都 completed
    subs = sorted(app.db.all("SELECT title, status FROM goals WHERE parent_id=?", (g["goal_id"],)), key=lambda r: r["title"])
    assert [(s["title"], s["status"]) for s in subs] == [("沿途住宿清单", "completed"), ("高反预防要点", "completed")]
    plan = app.proactive_deliver.get_for_goal(g["goal_id"])
    assert plan["status"] == "done" and plan["done"] == 3 and plan["total"] == 3 and plan["next_title"] is None
    assert [s["status"] for s in plan["steps"]] == ["done"] * 3 and all(s["artifact_id"] for s in plan["steps"])
    # 三份文件都在这个目标的 files/ 下，目标时间线有每一步
    arts = app.db.all("SELECT title, path FROM artifacts WHERE deleted=0 ORDER BY created_at")
    assert len(arts) == 3 and all(a["path"].startswith(f"{app.goals.goal_dir(g)}/files/") for a in arts)
    titles = [u["title"] for u in g["updates"]]
    assert "沿途住宿清单" in titles and "高反预防要点" in titles
    assert app.db.one("SELECT momentum FROM goals WHERE goal_id=?", (g["goal_id"],))["momentum"] == "已完成 3/3 步"
    # 旁聊 = 目标线程：三条助手消息（第一条说拆成了 3 步），每条带文件卡；在旁聊列表里
    sid = plan["session_id"]
    assert sid == g["thread_session_id"]
    msgs = app.db.all("SELECT message_id, content, meta FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at, rowid", (sid,))
    assert len(msgs) == 3 and "拆成了 3 步" in msgs[0]["content"] and "接下来：沿途住宿清单；高反预防要点" in msgs[0]["content"]
    assert "到这里做完了" in msgs[-1]["content"]
    assert all(json.loads(m["meta"])["plan_id"] == plan["plan_id"] for m in msgs)
    # 系统通知（N4）：标题是这一步的产物，正文是摘要，不是「这件事我拆成了 3 步」；notify_* 不进消息 meta
    bots = [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == "bot_message" and e["payload"]["session_id"] == sid]
    assert len(bots) == 3 and [b["notify_title"] for b in bots] == [a["title"] for a in arts]
    assert all("拆成了" not in b["notify_body"] and "[[" not in b["notify_body"] for b in bots)
    assert all("notify_title" not in json.loads(m["meta"]) for m in msgs)
    assert all([p["kind"] for p in app.presentations.for_message(m["message_id"])] == ["file"] for m in msgs)
    assert app.db.one(f"SELECT 1 AS x FROM sessions s WHERE s.session_id=? AND {listed_sql('s')}", (sid,))
    # 步骤工作单：brief.plan、fp、goal_id、材料带前一步的产物
    steps = app.db.all("SELECT * FROM proactive_work WHERE fp LIKE 'plan:%' ORDER BY created_at")
    assert [json.loads(s["brief"])["plan"]["index"] for s in steps] == [1, 2]
    assert all(json.loads(s["brief"])["goal_id"] == g["goal_id"] for s in steps)
    mats = json.loads(steps[1]["trigger"])["material"]
    assert mats[0]["ref"].startswith("artifact:") and "川藏线路况资料" in mats[0]["title"]
    # 事件：第一步 main（开目标）、中间 goal、最后 main；plan 进度随之
    ev = done_events(app)
    assert [e["channel"] for e in ev] == ["main", "goal", "main"]
    assert [(e["plan"]["done"], e["plan"]["total"], e["plan"]["status"]) for e in ev] == [(1, 3, "running"), (2, 3, "running"), (3, 3, "done")]
    # 主聊天：只有第一步和最后一步出条目（各发一条 proactive_card，在对话最新的位置）；中间那份（channel=goal）只在目标旁聊
    by_art = {a["artifact_id"]: a["title"] for a in app.db.all("SELECT artifact_id, title FROM artifacts")}
    rows = app.db.all("SELECT * FROM proactive_exits ORDER BY created_at, rowid")
    assert [by_art[r["artifact_id"]] for r in rows] == ["川藏线路况资料", "高反预防要点"] and all(r["exit"] == "done" for r in rows)
    assert len({r["presentation_id"] for r in rows}) == 2
    cards = [json.loads(c["data"]) for c in app.db.all("SELECT data FROM presentations WHERE kind='proactive_card' ORDER BY created_at, rowid")]
    assert [[x["item_id"] for x in c["items"]] for c in cards] == [[r["item_id"]] for r in rows]
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='main' AND role='assistant'")["n"] == 2


# ---------- 推测背景 → 只交一份；自动目标满了 → 只交一份 ----------
async def test_hypothesis_background_stays_single(app, fake_llm):
    """低承诺（worth_it 判背景是推测的 / claim 全是 hypothesis）：有后续步骤也只交一份，不开目标。"""
    auto_goal(app)
    fake_llm.responder = by_title({"川藏线资料": FIRST})
    w = await run(app, brief={**BRIEF, "low_commitment": True}, claims=[claim(app, "可能在关注西藏")])
    assert w["status"] == "succeeded"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_plans")["n"] == 0
    assert app.goals.get(w["goal_id"])["title"] == "主动发现"
    assert app.db.one("SELECT reason FROM proactive_log WHERE item_key=?", (f"deliver:{w['work_id']}",))["reason"] == "背景是推测的，只交一份"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_work")["n"] == 1  # 没有步骤工作单


async def test_active_plan_cap_falls_back_to_single(app, fake_llm, monkeypatch):
    import pam.initiative.proactive_deliver as pd

    auto_goal(app)
    monkeypatch.setattr(pd, "pol", lambda k, d, _o=pd.pol: 0 if k == "auto_goal_max_active" else _o(k, d))
    fake_llm.responder = by_title({"川藏线资料": FIRST})
    w = await run(app)
    assert w["status"] == "succeeded" and app.db.one("SELECT COUNT(*) AS n FROM proactive_plans")["n"] == 0
    assert "在进行" in app.db.one("SELECT reason FROM proactive_log WHERE item_key=?", (f"deliver:{w['work_id']}",))["reason"]


# ---------- 匹配到用户目标：不新建目标，子目标挂它下面 ----------
async def test_matching_user_goal_gets_subgoals_instead_of_new_goal(app, fake_llm):
    auto_goal(app)
    mine = app.goals.create("准备川藏线自驾", "十月出发")
    fake_llm.responder = by_title({"川藏线资料": FIRST})
    w = await run(app, brief={**BRIEF, "goal_id": mine["goal_id"]})
    assert w["goal_id"] == mine["goal_id"]
    assert [g["title"] for g in app.goals.list(None) if not g["parent_id"]] == ["准备川藏线自驾"]
    subs = app.db.all("SELECT title, source FROM goals WHERE parent_id=?", (mine["goal_id"],))
    assert len(subs) == 2 and all(s["source"] == "user_goal" for s in subs)
    plan = app.proactive_deliver.get_for_goal(mine["goal_id"])
    assert plan["status"] == "done" and plan["total"] == 3


# ---------- 一步失败 → 跳过接着做；一步又给出后续步骤 → 追加 ----------
async def test_failed_step_is_skipped_and_plan_continues(app, fake_llm):
    auto_goal(app)
    fake_llm.responder = by_title({"川藏线资料": FIRST, "沿途住宿清单": {"title": "沿途住宿清单", "format": "docx", "summary": "x"}})  # docx 缺 content → 失败
    w = await run(app)
    g = app.goals.get(w["goal_id"])
    plan = app.proactive_deliver.get_for_goal(g["goal_id"])
    assert [s["status"] for s in plan["steps"]] == ["done", "failed", "done"] and plan["status"] == "done"
    subs = {r["title"]: r["status"] for r in app.db.all("SELECT title, status FROM goals WHERE parent_id=?", (g["goal_id"],))}
    assert subs == {"沿途住宿清单": "retired", "高反预防要点": "completed"}
    assert any(u["title"] == "没做：沿途住宿清单" for u in g["updates"])
    assert app.db.one("SELECT momentum FROM goals WHERE goal_id=?", (g["goal_id"],))["momentum"] == "已完成 2/3 步"


async def test_step_can_extend_plan(app, fake_llm):
    auto_goal(app)
    more = md("高反预防要点", next_steps=[{"title": "行前检查清单", "ask": "出发前要检查的东西"}])
    fake_llm.responder = by_title({"川藏线资料": FIRST, "高反预防要点": more})
    w = await run(app)
    plan = app.proactive_deliver.get_for_goal(w["goal_id"])
    assert [s["title"] for s in plan["steps"]] == ["川藏线路况资料", "沿途住宿清单", "高反预防要点", "行前检查清单"]
    assert plan["status"] == "done" and plan["done"] == 4
    assert len(done_events(app)) == 4 and done_events(app)[-1]["channel"] == "main"


# ---------- 停计划 ----------
async def test_stop_plan_retires_remaining_steps(app, fake_llm, monkeypatch):
    """第一步做完先别让第二步跑（_enqueue_next 挡掉）；stop 停计划后
    剩余子目标 retired、计划 stopped，步骤工作单不再入队。"""
    import pam.initiative.proactive_deliver as pd

    auto_goal(app)
    monkeypatch.setattr(pd.ProactiveDeliver, "_enqueue_next", lambda self, pid: None)
    fake_llm.responder = by_title({"川藏线资料": FIRST})
    w = await run(app)
    monkeypatch.undo()
    g = app.goals.get(w["goal_id"])
    plan = app.proactive_deliver.get_for_goal(g["goal_id"])
    assert plan["status"] == "running" and plan["done"] == 1 and plan["next_title"] == "沿途住宿清单"
    stopped = app.proactive_deliver.stop(plan["plan_id"], "你说这个不相关")
    assert stopped["status"] == "stopped"
    plan = app.proactive_deliver.get_for_goal(g["goal_id"])
    assert plan["status"] == "stopped" and [s["status"] for s in plan["steps"]] == ["done", "stopped", "stopped"]
    assert {r["status"] for r in app.db.all("SELECT status FROM goals WHERE parent_id=?", (g["goal_id"],))} == {"retired"}
    g = app.goals.get(g["goal_id"])
    assert g["updates"][0]["title"] == "已按你的反馈停止" and g["momentum"] == "已停止"
    # 停了以后 _enqueue_next 也不会再排
    app.proactive_deliver._enqueue_next(plan["plan_id"])
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_work")["n"] == 1


def test_norm_steps_drops_junk_and_caps():
    from pam.initiative.proactive_deliver import norm_steps

    out = norm_steps([{"title": "a", "ask": "x"}, "bad", {"title": " a ", "ask": "dup"}, {"ask": "only ask"}, {}, {"title": "c", "ask": "y"}], 2)
    assert out == [{"title": "a", "ask": "x"}, {"title": "only ask", "ask": "only ask"}]
    assert norm_steps(None, 3) == [] and norm_steps("x", 3) == []
