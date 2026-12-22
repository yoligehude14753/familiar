"""手机任务的终态只有一个出口（共性分析 R1）：run.phase 赋成 ENDED / INTERRUPTED 只能在 phone_use.finish 里。
再多一个手抄的收尾序列，卡状态、通知、队头释放就会各走各的、迟早分叉（11-19 prun_526b0 队头杀不掉就是收尾序列走一半）。"""

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
import ast
from pathlib import Path

import pytest

from pam.base.tool_api import ToolContext
from pam.phone import phone_center, phone_tasks, phone_use

from test_phone_center import on, use  # noqa: F401
from test_phone_stop_anywhere import _head_waiting


PHONE = Path(__file__).resolve().parents[1] / "src" / "pam" / "phone"


def _assign_sites(path: Path) -> list[tuple[str, int]]:
    tree = ast.parse(path.read_text())
    sites: list[tuple[str, int]] = []

    def walk(node, fn):
        for ch in ast.iter_child_nodes(node):
            name = ch.name if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            if isinstance(ch, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "phase" for t in ch.targets):
                v = ch.value
                if isinstance(v, ast.Name) and v.id in ("ENDED", "INTERRUPTED"):
                    sites.append((name, ch.lineno))
            walk(ch, name)

    walk(tree, "<module>")
    return sites


def test_phase_ended_is_assigned_in_finish_only():
    found = {f"{p.stem}:{fn}" for p in PHONE.glob("*.py") for fn, _ in _assign_sites(p)}
    assert found == {"phone_use:finish"}, f"终态赋值点必须只有 phone_use.finish，实际：{sorted(found)}"


def test_finish_steps_are_each_guarded():
    """finish 里的收尾动作都经 step(label, fn) 调用，不直接调：一步抛错不能让后面的跳过。"""
    src = Path(phone_use.__file__).read_text()
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "finish")
    bare = []
    for st in fn.body:
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Call):
            c = st.value.func
            if not (isinstance(c, ast.Name) and c.id == "step") and not (isinstance(c, ast.Attribute) and c.attr == "spawn"):
                bare.append(ast.get_source_segment(src, st))
    assert not bare, f"finish 里有没包 step 的收尾动作：{bare}"


@pytest.mark.asyncio
async def test_queued_stop_goes_through_finish_and_survives_a_failing_projection(on, monkeypatch):
    """还没开始就被停的也走同一个出口（以前是 stop 里另一份手抄序列）：库终态 + 队头都落，卡投影抛错也不影响。"""
    ph, head = await _head_waiting(on, monkeypatch)
    b = await use(on)(on, ToolContext(session_id="ses_b", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "淘宝看物流"})
    queued = phone_use._by_id(b["run_id"])
    assert queued.phase == phone_center.QUEUED
    calls: list[str] = []
    real = phone_use.finish
    monkeypatch.setattr(phone_use, "finish", lambda app, run, *a, **k: (calls.append(run.run_id), real(app, run, *a, **k))[1])
    monkeypatch.setattr(phone_use.phone_card, "ended", lambda app, run: (_ for _ in ()).throw(RuntimeError("boom")))
    out = await phone_use.stop(on, queued, "用户停止")
    assert out["was"] == "queued" and calls == [queued.run_id]
    assert queued.terminal
    row = phone_tasks.lookup(on, queued.run_id)
    assert row["status"] != "queued" and row["ended_at"]
    assert queued not in phone_use._center(on, "phone-1").tasks
