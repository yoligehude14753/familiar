"""同一个文件（或类）里同名的测试函数，后一个会盖掉前一个，前一个永远不跑。"""
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

TESTS = Path(__file__).parent


def _dups(body) -> list[str]:
    c = Counter(n.name for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"))
    return [k for k, v in c.items() if v > 1]


def test_no_duplicate_test_names():
    bad = []
    for f in sorted(TESTS.rglob("test_*.py")):
        t = ast.parse(f.read_text(encoding="utf-8"))
        bad += [f"{f.name}:{k}" for k in _dups(t.body)]
        for n in ast.walk(t):
            if isinstance(n, ast.ClassDef):
                bad += [f"{f.name}:{n.name}.{k}" for k in _dups(n.body)]
    assert not bad, bad
