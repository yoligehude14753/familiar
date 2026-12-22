"""卡的宿主必须是用户看得到的会话（共性分析 R3-1 / F20「消息不存在」的结构原因）：
session_store.visible_session 认 task 会话（主动核实 / 定时任务）落主聊天，子 agent 往上找；Presentations.put 对看不到的宿主告警计数（先 warn，清零后转 error）。
跑：uv run pytest tests/test_visible_host.py"""
import ast
import logging
from pathlib import Path

import pytest

from pam.chat import presentations as pres_mod

SRC = Path(__file__).resolve().parents[1] / "src" / "pam"


def test_visible_session_resolves_task_and_subagent_sessions(app):
    st = app.session_store
    side = st.new_session("side", title="聊")
    task = st.new_session("task", title="主动核实：查票", parent_id="job_x", context={})
    sub = st.new_session("subagent", title="子", parent_id=side)
    sub_of_task = st.new_session("subagent", title="孙", parent_id=task)
    assert st.visible_session(side) == side  # 可见的原样
    assert st.visible_session(sub) == side  # 子 agent 往上找
    assert st.visible_session(task) == st.main_session_id()  # task 会话：以前原样返回（看不到）
    assert st.visible_session(sub_of_task) == st.main_session_id()  # task 下的子 agent 也能找到可见的


def test_put_on_a_hidden_host_warns_and_counts(app, caplog):
    st, pres = app.session_store, app.presentations
    task = st.new_session("task", title="主动核实", parent_id="job_x", context={})
    vis = st.main_session_id()
    pres_mod.hidden_hosts.clear()
    with caplog.at_level(logging.WARNING):
        pres.create("option", {"prompt": "要占屏", "options": [{"text": "好"}]}, vis)
        assert not pres_mod.hidden_hosts and not caplog.records  # 可见宿主：安静
        pres.create("option", {"prompt": "要占屏", "options": [{"text": "好"}]}, task)
    assert pres_mod.hidden_hosts == {"task": 1}
    assert any("宿主会话" in r.getMessage() and "visible_session" in r.getMessage() for r in caplog.records)


def test_put_on_a_hidden_host_is_refused_in_error_mode(app, monkeypatch):
    task = app.session_store.new_session("task", title="主动核实", parent_id="job_x", context={})
    monkeypatch.setattr(pres_mod, "HOST_CHECK", "error")
    with pytest.raises(pres_mod.HiddenHostError):
        app.presentations.create("option", {"prompt": "x", "options": [{"text": "好"}]}, task)
    assert not app.db.one("SELECT 1 AS x FROM presentations WHERE session_id=?", (task,))


def _call_sites() -> int:
    n = 0
    for p in SRC.rglob("*.py"):
        if p.stem == "presentations" and p.parent.name == "chat":
            continue
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("create", "create_attached", "put"):
                v = node.func.value
                tail = v.attr if isinstance(v, ast.Attribute) else getattr(v, "id", "")
                if tail in ("presentations", "pres"):
                    n += 1
    return n


SITES_BASELINE = 26  # 建卡调用点数：只减不增（新增建卡点要走 visible_session 并说明，再改这个数）


def test_presentation_call_sites_do_not_grow():
    assert _call_sites() <= SITES_BASELINE, "新增了建卡调用点：宿主要用 session_store.visible_session，并在这里登记基线"
