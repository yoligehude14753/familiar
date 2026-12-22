# 主动推送与巡检的代码行为（规格 specs/agent-proactive-design.md §12 D、E、H 组）：投递约束、类别、urgent 来源、compose 去向、
# 去重、让路与缓冲、bot_message 字段、真实已发与反应、任务运行记录、巡检稳定键与只报变化、巡检工具只读。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_proactive_pipeline.py
from __future__ import annotations
from task_run_helpers import run_task

import asyncio
import json
import re
import time
from datetime import datetime, timedelta

import pytest
from conftest import finish, schema_names, step_of, tool_call

from pam.base import design
from pam.initiative import proactive_settings as ps
from pam.store.events import BOT_MESSAGE
from pam.entry.rpc import Rpc
from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时

DELIVERY = "[后台更新] 主动推送草稿"


@pytest.fixture(autouse=True)
def _restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


@pytest.fixture(autouse=True)
def _companion_defaults(app, monkeypatch):
    """这些用例测投递约束本身：用户正在用 App（消息的 route 是 in_app）。阶段文件照旧写着，主动消息不读它（P-12）。"""
    stage(app, "familiar")
    monkeypatch.setattr(ps, "user_active", lambda app=None: True)


def stage(app, s: str) -> None:
    from pam.mem.alignment import STATE

    app.ws.write(STATE, json.dumps({"stage": s}))


def send_all(ids, **kw):
    """compose 新格式（P11）：每个候选 send，loss_if_silent 非空。"""
    return {"items": [{"key": k, "destination": "send", "loss_if_silent": f"不说会错过 {k}", "ready_help": "", "reason": "x"} for k in ids], **kw}


def decide(ids, dest: str, reason="x"):
    return {"items": [{"key": k, "destination": dest, "loss_if_silent": "", "ready_help": "", "reason": reason} for k in ids]}


def policy(app, body: str) -> None:
    f = app.cfg.data_dir / "design" / "policies" / "proactive.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body)


def at(app, monkeypatch, hour: int, minute: int = 0, day: int = 0) -> datetime:
    t = (datetime.now(app.tasks.tz) + timedelta(days=day)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app=None: t)
    return t


def goal(app, title="三个月跑完半马", status="at_risk"):
    g = app.goals.create(title, summary="")
    with app.db.write() as c:
        c.execute("UPDATE goals SET momentum_status=?, momentum='落后' WHERE goal_id=?", (status, g["goal_id"]))
    return g


def is_delivery(m) -> bool:
    return any((x.get("content") or "").startswith(DELIVERY) for x in m)


def responder(*, urgent=("heartbeat",), compose=None, deliver=None, seen=None):
    """classify：来源在 urgent 里的标 urgent，其余 regular；research 每个候选备一份；compose 默认按 priority 两条都发。"""
    seen = seen if seen is not None else {}

    def r(m, role, t):
        st = step_of(m)
        seen.setdefault("steps", []).append(st)
        if st.startswith("proactive/classify"):
            seen["classify"] = m[0]["content"]
            got = re.findall(r"\[(item:\d+)\] \((\w+)\)", m[0]["content"])
            return finish(items=[{"id": i, "urgency": "urgent" if s in urgent else "regular", "why": "x"} for i, s in got])
        if st == "proactive/research":
            seen["research"] = m[0]["content"]
            ids = re.findall(r"\[(item:\d+)\]", m[0]["content"])
            return finish(opportunities=[{"key": i, "title": f"t{i}", "prepared_work": f"备好了 {i}", "evidence": ["e"], "action": "", "useful_until": ""} for i in ids])
        if st.startswith("proactive/compose"):
            seen["compose"] = m[0]["content"]
            ids = re.findall(r'"key": "(item:\d+)"', m[0]["content"])
            if compose:
                return finish(**compose(ids))
            msgs = [{"items": [k], "handoff": f"h{k}", "priority": p, "kind": "heads_up"} for k, p in zip(ids, ("regular", "high"))]
            return finish(**send_all(ids, messages=msgs))
        if st == "proactive/sweep":  # 补位研究有新事实就跑（C1'-1），和 producers 的候选一起：默认没找到
            return finish(outcome="no_change", reason="查过")
        if st == "proactive/commitment_scan":
            seen["scan"] = m[0]["content"]
            return seen["commit"](m) if seen.get("commit") else finish(outcome="no_change")
        if st == "heartbeat/check":
            return seen["hb"](m)
        if is_delivery(m):
            seen.setdefault("deliveries", []).append(m[-1]["content"] if m[-1]["role"] == "user" else "")
            return deliver(m) if deliver else "你周五的高铁是 8:05。"
        raise AssertionError(st)
    return r


def log(app, key_like: str) -> dict:
    return app.db.one("SELECT * FROM proactive_log WHERE item_key LIKE ? ORDER BY id DESC LIMIT 1", (key_like,))


async def test_d20_user_cron_ignores_proactive_settings(app, fake_llm):
    policy(app, "enabled = false\n")
    job = app.tasks.create("提醒吃药", "提醒我吃药", "daily@08:00")
    fake_llm.responder = lambda m, r, t: "该吃药了。"
    run = await run_task(app, job['job_id'])
    assert run["status"] == "succeeded"
    assert any("该吃药了" in (x["content"] or "") for x in app.session_store.history("main"))


# ---------- E Heartbeat ----------
def hb_check(results):
    """results：每次巡检的 (surface, title)；按调用顺序取。"""
    it = iter(results)

    def f(m):
        surface, title = next(it)
        return finish(checks=[{"item": "model-relay 是否健康", "surface": surface, "title": title, "detail": title, "evidence": "/health", "note": "看过"}])
    return f

