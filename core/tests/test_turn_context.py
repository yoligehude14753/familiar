# 回合上下文变量搬到底层 turn_context 之后的守卫：账本读到的、排队写的、全仓取的是同一个对象。
from __future__ import annotations

import ast
import pathlib

from pam.store import ledger
from pam.base import turn_context
from pam.model import model_gate

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_ledger_reads_current_session():
    tok = turn_context.CURRENT_SESSION.set("s1")
    try:
        assert ledger._current_session() == "s1"
    finally:
        turn_context.CURRENT_SESSION.reset(tok)
    assert ledger._current_session() is None


def test_model_gate_level_is_visible_through_turn_context():
    assert model_gate.PRIORITY is turn_context.PRIORITY
    assert turn_context.PRIORITY.get() is None
    with model_gate.level(model_gate.SCHEDULED):
        assert turn_context.PRIORITY.get() == model_gate.SCHEDULED
    assert turn_context.PRIORITY.get() is None


def test_no_model_gate_priority_attribute_access():
    hits = []
    for base in (ROOT / "src", ROOT / "tests", ROOT / "scripts"):
        for f in base.rglob("*.py"):
            if f.name == "test_turn_context.py":
                continue
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Attribute) and n.attr == "PRIORITY" and isinstance(n.value, ast.Name) and n.value.id in ("model_gate", "mg", "gate"):
                    hits.append(f"{f.relative_to(ROOT)}:{n.lineno}")
    assert not hits, hits


def test_turn_context_imports_no_pam():
    tree = ast.parse((ROOT / "src/pam/base/turn_context.py").read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            assert not any(a.name.split(".")[0] == "pam" for a in n.names)
        if isinstance(n, ast.ImportFrom):
            assert n.level == 0 and (n.module or "").split(".")[0] != "pam"


def test_hybrid_context_removed():
    assert not (ROOT / "src/pam/hybrid/context.py").exists()
