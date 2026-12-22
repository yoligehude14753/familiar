# rpc.py 里全仓共用的几个小定义已搬到最底层（rpc_base / timeconv / sessions / user_input）：
# 底座文件不依赖任何 pam 模块；rpc.py 不再定义这些名字；全仓没有人再从 rpc 里取它们（不留转发）。
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "pam"
TESTS = Path(__file__).resolve().parent

MOVED = {"RpcError", "need", "ms", "KIND", "check_chat_text", "is_read", "conn_tag", "CHAT_TEXT_MAX", "READ_METHODS"}
RPC_ALIASES = {"rpc", "rpc_mod"}


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _defined_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_base_files_import_no_pam():
    for name in ("base/rpc_base.py", "base/timeconv.py"):
        for node in ast.walk(_tree(SRC / name)):
            if isinstance(node, ast.ImportFrom):
                assert node.level == 0 and not (node.module or "").split(".")[0] == "pam", f"{name} 不许 import pam.*：{ast.dump(node)}"
            elif isinstance(node, ast.Import):
                assert not any(a.name.split(".")[0] == "pam" for a in node.names), f"{name} 不许 import pam.*：{ast.dump(node)}"


def test_rpc_py_defines_none_of_the_moved_names():
    assert not (_defined_names(_tree(SRC / "entry/rpc.py")) & MOVED)


def test_moved_names_live_in_their_new_homes():
    assert {"RpcError", "need", "is_read", "conn_tag", "READ_METHODS"} <= _defined_names(_tree(SRC / "base/rpc_base.py"))
    assert "ms" in _defined_names(_tree(SRC / "base/timeconv.py"))
    assert "KIND" in _defined_names(_tree(SRC / "chat/sessions.py"))
    assert {"CHAT_TEXT_MAX", "check_chat_text"} <= _defined_names(_tree(SRC / "chat/user_input.py"))


def _is_rpc_module(node: ast.ImportFrom) -> bool:
    # core/src/pam 下 `from .rpc import` / `from ..rpc import`；其余位置 `from pam.entry.rpc import`
    return (node.level >= 1 and node.module in ("rpc", "entry.rpc")) or (node.level == 0 and node.module == "pam.entry.rpc")


def test_nobody_takes_moved_names_from_rpc():
    bad: list[str] = []
    for root in (SRC, TESTS):
        for path in sorted(root.rglob("*.py")):
            for node in ast.walk(_tree(path)):
                if isinstance(node, ast.ImportFrom) and _is_rpc_module(node):
                    bad += [f"{path.name}:{node.lineno} {a.name}" for a in node.names if a.name in MOVED]
                elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in RPC_ALIASES and node.attr in MOVED:
                    bad.append(f"{path.name}:{node.lineno} {node.value.id}.{node.attr}")
    assert not bad, "这些名字已搬走，请从新位置取：\n" + "\n".join(bad)
