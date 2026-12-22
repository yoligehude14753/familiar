# D27 · `cron.add` 回 staged 之后：谁落库、谁排期，以及步骤标签别把读动作说成「安排了定时任务：list」。
# 台账原文：`cron.add` 只回 staged、`cron.list` 仍空、一轮 4 次 list + 3 次 add 空转 103 s；步骤标签写成「安排了定时任务：list」。
# 核实结论（本文件钉死的那部分）：staged 不是终态也不该自动落库（tasking/intents.py:5「没得到同意就不落库，自动生效等于绕开它」），
# 消费者是提议卡：proactive_exits 经 proposal_handlers（entry/app_wiring.py:59 登记 app.intents）调 accept → 回放那次调用真落库。
# 这里测三件：① staged → 点卡 → 真排期（正例）② 他明确要了 → 直接落库、不多套一层卡（反例）
# ③ 步骤标签按真实动作写（step 行不许出现 list / runs 这种内部动作名）。
from __future__ import annotations

import asyncio
import json
import re

from pam.base import steplabel
from pam.base.tool_api import ALLOW_ALL, NO_TURN, ToolContext
from pam.store.db import new_id
from pam.tasking import intents as intents_mod
from test_gateway import client, login  # noqa: F401  （client 是夹具，本文件只借 app）


def ctx(app, said=None, *, origin="chat", audience="chat"):
    """一轮的 ctx：said 给定时是一条真的用户消息（同意分级只认库里的 role='user' 行）。"""
    turn = {"input_id": app.session_store.add_message("main", "user", said)} if said is not None else {}
    return ToolContext("main", origin=origin, audience=audience, turn=turn, turn_id=NO_TURN, allow=ALLOW_ALL)


async def call(app, c, name, **args):
    out = await app.tool_executor.exec_tool(new_id("call"), name, args, c, "m")
    return out, json.loads(out["content"])


async def settle(app, proposal_id: str) -> str:
    for _ in range(200):
        if app.intents.get(proposal_id)["status"] != "pending":
            break
        await asyncio.sleep(0.02)
    return app.intents.get(proposal_id)["status"]


def cards(app) -> list[dict]:
    return [c for c in app.proactive_exits.list() if c["kind"] == intents_mod.KIND]


# ---------- ① staged → 点卡 → 真排期（staged 不是终态，promote 的人是点卡的那一下）----------
async def test_staged_cron_is_not_a_dead_end_it_lands_after_the_tap(app):
    app.session_store.main_session_id()
    _, staged = await call(app, ctx(app, "给个方案吧，别急着建"), "cron", action="add", title="出发前一天",
                           prompt="提醒出发", schedule_key="runonce@2099-11-20T09:00")
    assert staged["staged"] is True and staged["proposal_id"]
    # 没得到同意就不落库：cron.list 空是**对的**，不是丢单
    assert (await call(app, ctx(app), "cron", action="list"))[1]["tasks"] == []
    # 但提议和卡是活的：库里 pending、他聊天里有一张确认卡（staged 之后有人接手，不是空转）
    prop = app.intents.get(staged["proposal_id"])
    assert prop["status"] == "pending" and prop["item_id"]
    assert [c["item_id"] for c in cards(app)] == [prop["item_id"]]
    # 回执本身要说清「还没建、别去 list 复查」（D27 空转的由来：模型去 list 复查 → 空的 → 再建）
    assert "还没做" in staged["note"] and "复查" in staged["note"] and "列表里" in staged["note"]
    assert "job_id" not in staged  # 没拿到 job_id：模型不许说「已经建好了」
    # 点卡：真回放这次调用、真落库、真排期，提议走到终态
    app.intents.accept(staged["proposal_id"])
    assert await settle(app, staged["proposal_id"]) == "accepted"
    tasks = (await call(app, ctx(app), "cron", action="list"))[1]["tasks"]
    assert [t["title"] for t in tasks] == ["出发前一天"] and tasks[0]["next_run_at"]
    assert app.intents.accept(staged["proposal_id"]) is None and len(app.tasks.list()) == 1  # 终态：点第二次不再建


# ---------- ② 他明确要了：直接落库，不多套一层卡（staged 不是所有 cron.add 的归宿）----------
async def test_explicit_request_lands_immediately_without_a_card(app):
    app.session_store.main_session_id()
    out, body = await call(app, ctx(app, "每周一早上九点提醒我开周会"), "cron", action="add", title="周一开周会",
                           prompt="提醒他开周会", schedule_key="weekly@mon-09:00", reminder="plain")
    assert out["status"] == "ok" and "staged" not in body and body["job_id"] and body["next_run_at"]
    assert [t["title"] for t in (await call(app, ctx(app), "cron", action="list"))[1]["tasks"]] == ["周一开周会"]
    assert cards(app) == [] and app.intents.pending() == []


# ---------- ③ 步骤标签：按真实动作写，屏幕上不出现内部动作名 ----------
CRON_ACTS = ("add", "list", "view", "update", "remove", "finish", "run", "runs", "status", "add_artifact_action")


def test_cron_read_actions_are_not_reported_as_scheduling():
    """台账原文的错标：cron.list 写成「安排了定时任务：list」。读动作不许说成安排了任务，也不许露出动作名。"""
    assert steplabel.label("cron", {"action": "list"}, status="ok") == "看了你的定时任务"
    assert steplabel.label("cron", {"action": "status"}, status="ok") == "看了调度状态"
    assert steplabel.label("cron", {"action": "runs", "job_id": "t1"}, status="ok") == "看了运行记录"
    assert steplabel.label("cron", {"action": "remove", "job_id": "t1"}, status="ok") == "删了定时任务"
    for act in ("list", "status", "runs", "view"):
        for st in ("running", "ok", "error"):
            line = steplabel.label("cron", {"action": act}, status=st)
            assert not re.search(r"[a-z_]{3,}", line), (act, st, line)  # 一整行没有英文内部名
            assert "安排了" not in line and "正在安排" not in line, (act, st, line)


def test_cron_add_still_names_what_it_scheduled():
    """反例：建任务照旧把人话带上（标题），别为修标签把这句抹了。"""
    assert steplabel.label("cron", {"action": "add", "title": "周一开周会"}, done=True) == "安排了定时任务：周一开周会"
    assert steplabel.label("cron", {"action": "add", "title": "周一开周会"}, lang="en", status="ok") == "Scheduled: 周一开周会"
    assert steplabel.label("cron", {"action": "update", "title": "周一开周会"}, done=True) == "调整了定时任务：周一开周会"


def test_no_action_tool_leaks_its_internal_action_name(app):
    """同一机制的全量回归：模板把 `action` 当兜底文案时，任何没有专门模板的动作都会把 list / runs 这种名字漏到屏幕上。
    台账那条 test_trace.test_every_registered_tool_has_words_never_internal_name 只用 args={} 扫，扫不到这一维。"""
    leaked = []
    for t in app.tools._tools.values():
        for act in (t.actions or {}):
            words = {f"{t.name}.{act}", t.name, act} - {""}
            for st in ("running", "ok", "error"):
                line = steplabel.label(t.name, {"action": act}, status=st)
                if {w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", line)} & words:
                    leaked.append((t.name, act, st, line))
    assert not leaked, leaked[:10]
