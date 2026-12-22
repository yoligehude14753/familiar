# 架构审查落地·小修（A-01 / A-07 / A-10）：失败判定收口到 base/toolresult、卡片终态只有一张表（base/card_result）、
# is_user_goal 和 as_list 下沉底座层（不再让 mem / ingest 去依赖上层）、危险命令闸 exec / device 共用一处。
# 跑：PYTHONPATH=core/src:diary/src pytest core/tests/test_arch_small_fixes.py
from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.base import card_result, goal_kind, toolresult
from pam.base.card_result import Why

SRC = Path(__file__).resolve().parents[1] / "src" / "pam"
T = lambda zh, en: zh  # noqa: E731


def _imports(rel: str) -> set[str]:
    out: set[str] = set()
    for n in ast.walk(ast.parse((SRC / rel).read_text())):
        if isinstance(n, ast.ImportFrom):
            out.add(("." * n.level) + (n.module or ""))
            out.update(("." * n.level) + (n.module or "") + "." + a.name for a in n.names)
    return out


# ---------- A-01 失败判定：全站一处 ----------
@pytest.mark.parametrize("r,bad", [({"ok": False}, True), ({"error": "x"}, True), ({"ok": True}, False), ({"error": "", "ok": True}, False),
                                    ({"error": "断了", "outcome": "unknown"}, True), ("文本", False)])
def test_toolresult_failed_is_the_turn_outcome_failed(r, bad):
    from pam.turn import outcome

    assert toolresult.failed(r) is bad
    assert outcome.failed is toolresult.failed  # 回合里沿用的就是这一个函数，不是另写的一份


def test_unknown_literal_is_defined_once():
    from pam.mesh import nodes

    assert nodes.UNKNOWN is toolresult.UNKNOWN


def _ledger_app(rows):
    return SimpleNamespace(db=SimpleNamespace(all=lambda *a, **k: rows), tools=SimpleNamespace(display=lambda name, args: name))


def test_run_ledger_counts_ok_false_tool_result_as_error():
    from pam.jobs import run_ledger

    rows = [
        {"role": "assistant", "content": "", "tool_calls": json.dumps([{"id": "c1", "function": {"name": "memory", "arguments": "{}"}},
                                                                        {"id": "c2", "function": {"name": "memory", "arguments": "{}"}}]), "tool_call_id": None},
        {"role": "tool", "content": json.dumps({"ok": False, "status": "unsourced"}), "tool_call_id": "c1", "tool_calls": None},
        {"role": "tool", "content": json.dumps({"ok": True}), "tool_call_id": "c2", "tool_calls": None},
    ]
    app = _ledger_app(rows)
    lines = run_ledger.last_steps(app, "s1")
    assert len(lines) == 2 and "没翻成" in lines[0] and "没翻成" not in lines[1]


def test_run_ledger_still_ok_for_plain_results_and_error_key():
    from pam.jobs import run_ledger

    rows = [
        {"role": "assistant", "content": "", "tool_calls": json.dumps([{"id": "c1", "function": {"name": "web", "arguments": "{}"}}]), "tool_call_id": None},
        {"role": "tool", "content": json.dumps({"error": "超时"}), "tool_call_id": "c1", "tool_calls": None},
    ]
    lines = run_ledger.last_steps(_ledger_app(rows), "s1")
    assert "没做成" in lines[0]


async def test_delegated_stop_command_treats_ok_false_and_error_as_not_found():
    from pam.jobs import delegated

    for bad in ({"error": "not_found"}, {"ok": False}):
        app = SimpleNamespace(procs=SimpleNamespace(stop=lambda k, bad=bad: bad))
        with pytest.raises(KeyError):
            await delegated.stop(app, "command", "p1")


async def test_delegated_stop_command_returns_status_when_stopped():
    from pam.jobs import delegated

    app = SimpleNamespace(procs=SimpleNamespace(stop=lambda k: {"status": "stopped", "x": 1}))
    assert await delegated.stop(app, "command", "p1") == {"status": "stopped"}


async def test_contacts_call_reports_ok_false_without_error_key(monkeypatch):
    from pam.tools import contacts, outward

    async def fake(app, dev, cmd, params):
        return {"ok": False, "device_id": "d1"}

    monkeypatch.setattr(outward, "android", fake)
    err, ok = await contacts._call(None, "d1", "contacts.search", {})
    assert ok is None and err["error"] and err["device_id"] == "d1"


async def test_contacts_call_passes_through_success(monkeypatch):
    from pam.tools import contacts, outward

    async def fake(app, dev, cmd, params):
        return {"ok": True, "device_id": "d1", "result": {"contacts": []}}

    monkeypatch.setattr(outward, "android", fake)
    assert await contacts._call(None, "d1", "contacts.search", {}) == (None, ("d1", {"contacts": []}))


# ---------- A-07 卡片终态：一张表 ----------
def test_phone_live_and_ledger_paths_say_the_same_words_for_shared_branches():
    from pam.initiative import card_state

    for oc, status in (("needs_user", "failed"), ("stopped", "cancelled"), ("unconfirmed", "failed"), ("interrupted", "failed"), ("done", "succeeded")):
        live = card_result.card(card_result.phone_why(oc), T)
        row = card_state.phone_result({"outcome": oc, "status": status}, T)
        assert live == row, oc


def test_phone_ledger_path_knows_cancelled_and_succeeded_without_outcome_word():
    from pam.initiative import card_state

    assert card_state.phone_result({"outcome": "", "status": "cancelled"}, T)[:2] == ("failed", "被停下了")
    assert card_state.phone_result({"outcome": None, "status": "succeeded"}, T)[:2] == ("done", None)
    assert card_state.phone_result({"outcome": "failed", "status": "failed", "message": "x" * 100}, T)[1] == "x" * 60


@pytest.mark.parametrize("kw,why,note", [
    ({"decision": "deny"}, Why.DENIED, "你没批准"), ({"decision": "deny_always"}, Why.DENIED, "你没批准"),
    ({"decision": "timed_out"}, Why.TIMED_OUT, "等批准超时了"),
    ({"outcome": "unconfirmed", "payment_state": "approval_missing"}, Why.NO_CONFIRM, "停在付款前，还没让你确认，没有付款"),
    ({"outcome": "unconfirmed"}, Why.UNCONFIRMED, "结果不明，去手机上看一眼"),
    ({"outcome": "stopped"}, Why.STOPPED, "被停下了"),
])
def test_phone_live_branches_keep_their_user_visible_words(kw, why, note):
    kw = {"outcome": "failed", **kw}
    w = card_result.phone_why(kw.pop("outcome"), **kw)
    assert w is why
    assert card_result.card(w, T) == ("failed", note, why.value)


def test_phone_done_wins_over_a_stale_denial():
    assert card_result.phone_why("done", decision="deny") is Why.DONE


def test_phone_use_card_outcome_goes_through_the_table():
    from pam.phone import phone_use

    run = SimpleNamespace(result={"outcome": "stopped"}, last_card={})
    assert phone_use.card_outcome(run)(T) == ("failed", "被停下了", "stopped")
    run = SimpleNamespace(result={"outcome": "failed", "message": ""}, last_card={})
    assert phone_use.card_outcome(run)(T) == ("failed", "手机上没做成", "failed")


def test_browser_card_outcome_uses_the_table_and_keeps_waiting_words():
    from pam.browser.manager import BrowserManager

    co = BrowserManager.card_outcome
    assert co({}, "cancelled")(T)[:3] == ("failed", "被停下了", "stopped")
    assert co({"status": "needs_input", "reason": "sign_in"}, "ok")(T)[:2] == ("waiting", "等你登录")
    assert co({"status": "needs_input", "reason": "verification_code"}, "ok")(T)[:2] == ("waiting", "等你输验证码")
    assert co({"status": "needs_input"}, "ok")(T)[:2] == ("waiting", "等你回话")
    assert co({"status": "completed"}, "ok")(T)[:2] == ("done", None)
    assert co({"status": "failed", "summary": "页面打不开"}, "ok")(T)[:2] == ("failed", "页面打不开")


def test_stopped_is_recognized_by_code_not_by_wording():
    refs = json.dumps({"prun_1": {"kind": "phone", "state": "failed", "note": "改过的文案", "why": "stopped"}})
    assert card_result.was_stopped(refs, "改过的文案") is True
    refs = json.dumps({"prun_1": {"kind": "phone", "state": "failed", "note": "被停下了", "why": "failed"}})
    assert card_result.was_stopped(refs, "被停下了") is False  # 有 why 码就只信码，不回头比文案


def test_stopped_legacy_rows_without_why_still_read_by_note():
    assert card_result.was_stopped("{}", "被停下了") is True
    assert card_result.was_stopped(None, "Stopped") is True
    assert card_result.was_stopped("{坏的", "手机上没做成") is False


def test_acted_state_uses_why_code():
    from pam.initiative import card_state

    row = {"run_state": "failed", "run_note": "随便一句", "run_refs": json.dumps({"p": {"why": "stopped"}})}
    assert card_state.acted_state(row) == "stopped"
    assert card_state.acted_state({"run_state": "failed", "run_note": "没做成", "run_refs": "{}"}) == "failed"


def test_run_ended_card_records_why_and_card_reads_back_stopped(app, monkeypatch):
    ex = app.proactive_exits
    monkeypatch.setattr(ex, "_gate", lambda timely: None)
    it = ex.post(exit="one_step", seen="微信说订票", did="查票", button=("查票", "confirm"), topic="订票", kind="material")
    iid = it["item_id"]
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET status='acted', run_state='running', run_refs=? WHERE item_id=?",
                  (json.dumps({"r1": {"kind": "phone", "state": "running", "note": None}}), iid))
    ex.run_ended_card(iid, "r1", lambda t: card_result.card(Why.STOPPED, t))
    row = app.db.one("SELECT run_state, run_note, run_refs FROM proactive_exits WHERE item_id=?", (iid,))
    assert row["run_state"] == "failed" and json.loads(row["run_refs"])["r1"]["why"] == "stopped"
    from pam.initiative import card_state

    assert card_state.acted_state(row) == "stopped"


def test_click_dropped_records_the_stop_code(app, monkeypatch):
    ex = app.proactive_exits
    monkeypatch.setattr(ex, "_gate", lambda timely: None)
    iid = ex.post(exit="one_step", seen="微信说订票", did="查票", button=("查票", "confirm"), topic="订票", kind="material")["item_id"]
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET status='acted', run_state='queued' WHERE item_id=?", (iid,))
    ex.click_dropped(iid)
    row = app.db.one("SELECT run_state, run_note, run_refs FROM proactive_exits WHERE item_id=?", (iid,))
    assert row["run_state"] == "failed" and card_result.was_stopped(row["run_refs"], row["run_note"])
    assert json.loads(row["run_refs"])["_turn"]["why"] == "stopped"


# ---------- A-10 下沉到底座层 ----------
def test_is_user_goal_lives_in_base_and_goals_reuses_it():
    from pam.tasking import goals

    assert goals.is_user_goal is goal_kind.is_user_goal
    assert goal_kind.is_user_goal({"source": None, "loop_cfg": None})
    assert not goal_kind.is_user_goal({"source": "assistant_tracking"})
    assert not goal_kind.is_user_goal({"source": "user_goal", "loop_cfg": json.dumps({"origin": "agent_history"})})


def test_as_list_in_base_normalizes_single_values():
    from pam.base.tool_api import as_list

    assert as_list("北京天气") == ["北京天气"] and as_list(None) == [] and as_list("") == [] and as_list(("a", "b")) == ["a", "b"]
    assert not any(m.startswith(("..tools", "...tools")) for m in _imports("mem/forget.py") if m.endswith("as_list"))
    assert not any("tools._common" in m for m in _imports("ingest/agent_recent.py"))


# ---------- 危险命令闸：exec / device 共用 ----------
async def test_shell_gate_reports_gone_when_device_dropped_while_waiting(monkeypatch):
    from pam.tools import _shell_gate
    from pam.tasking import danger

    calls = []

    async def gate(*a, **k):
        return None, "apr_1"

    monkeypatch.setattr(danger, "gate", gate)
    monkeypatch.setattr(danger, "offline", lambda app, aid: calls.append(aid))
    res = await _shell_gate.guard(None, None, "rm -rf x", "shell", "~", "n1", "我的 Mac", lambda: False, lambda: {"error": "掉线"})
    assert res == ({"error": "掉线"}, "apr_1") and calls == ["apr_1"]


async def test_shell_gate_passes_through_when_still_there_and_finish_without_card_is_noop(monkeypatch):
    from pam.tools import _shell_gate
    from pam.tasking import danger

    async def gate(*a, **k):
        return None, "apr_2"

    monkeypatch.setattr(danger, "gate", gate)
    assert await _shell_gate.guard(None, None, "ls", "shell", "~", None, "本机", lambda: True, lambda: {"error": "x"}) == (None, "apr_2")
    _shell_gate.finish(None, None, {"error": "x"})  # aid 为空：不碰 app（None 不会被用到）
