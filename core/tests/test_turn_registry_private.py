"""回合登记收口守护（X28b）：Agent 的回合状态只在 pam/turn/turn_registry.py 里有私有字典，外面（源码和测试）不得再按私有名读写。
「外面」= 接收者是 Agent：`<x>.agent` / 变量 agent、ag / agent.py 里 Agent 类的 self。别的类自己叫 _running 的字段（摄入的摘要器、触发器等）不算。"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = {"_running", "_runs", "_turns", "_visible", "_stoppable"}


def _agent_receiver(n: ast.Attribute, in_agent_class: bool) -> bool:
    v = n.value
    if isinstance(v, ast.Attribute) and v.attr == "agent":
        return True
    if isinstance(v, ast.Name) and v.id in ("agent", "ag"):
        return True
    return isinstance(v, ast.Name) and v.id == "self" and in_agent_class


def _hits(root: Path, skip: set[str]) -> list[str]:
    out = []
    for p in sorted(root.rglob("*.py")):
        if p.name in skip or ".venv" in p.parts or "browser" in p.parts and p.name == "turn/agent.py":
            continue
        tree = ast.parse(p.read_text())
        inside = {id(x) for c in ast.walk(tree) if isinstance(c, ast.ClassDef) and c.name == "Agent" for x in ast.walk(c)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and n.attr in PRIVATE and _agent_receiver(n, id(n) in inside and p.name == "turn/agent.py"):
                out.append(f"{p.relative_to(ROOT)}:{n.lineno} .{n.attr}")
    return out


def test_no_private_turn_state_outside_registry():
    hits = _hits(ROOT / "src/pam", {"turn/turn_registry.py"}) + _hits(ROOT / "tests", {Path(__file__).name})
    assert not hits, "回合状态请走 agent.turns 的公开方法（pam/turn/turn_registry.py）：\n" + "\n".join(hits)
