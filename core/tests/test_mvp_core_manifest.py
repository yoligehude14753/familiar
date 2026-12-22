# MVP 核心集清单（e2e/mvp/core_a.toml）里登记的 pytest 节点必须真实存在：测试改名或删除时这里先红，免得核心集悄悄变少。
from __future__ import annotations

import ast
import tomllib
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent
MANIFEST = CORE.parent / "e2e" / "mvp" / "core_a.toml"


def test_manifest_nodes_exist_and_items_are_well_formed():
    items = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["item"]
    ids = [it["id"] for it in items]
    assert len(ids) == len(set(ids)), "核心集检查项 id 重复"
    missing_nodes = []
    for it in items:
        assert it.get("cap") and it.get("title"), f"{it['id']} 缺 cap 或 title"
        assert ("tests" in it) != ("missing" in it), f"{it['id']} 必须在 tests 和 missing 里二选一"
        for node in it.get("tests", []):
            path, _, func = node.partition("::")
            f = CORE / path
            if not f.exists():
                missing_nodes.append(node)
                continue
            if func:
                names = {n.name for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
                if func not in names:
                    missing_nodes.append(node)
    assert not missing_nodes, f"核心集登记的节点不存在：{missing_nodes}"
