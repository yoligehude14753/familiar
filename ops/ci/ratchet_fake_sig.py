#!/usr/bin/env python3
"""测试里的替身不许吞签名（基线 0）：用 *args / **kw 做的假函数，换掉真函数时必须走 faithful()——
monkeypatch.setattr 由 conftest 自动包 faithful（tests/faithful.py install()）；这里查自动覆盖不到的写法：
mock.patch / patch.object 的 new / side_effect、内置 setattr、`对象.属性 = 假函数`。写法改成 monkeypatch.setattr 或显式 faithful(fake, real)。
fake_llm（FakeLLM 本身是测试替身）上的赋值不算。用法：ratchet_fake_sig.py [--root DIR]"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PATCH_CALLS = {"patch", "mock.patch", "patch.object", "mock.patch.object", "setattr"}
EXEMPT_ROOTS = {"fake_llm"}


def has_var(a: ast.arguments) -> bool:
    return a.vararg is not None or a.kwarg is not None


def scan_source(src: str, rel: str) -> list[str]:
    tree = ast.parse(src)
    defs = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def bare_var(v: ast.AST) -> bool:
        if isinstance(v, ast.Lambda):
            return has_var(v.args)
        return isinstance(v, ast.Name) and v.id in defs and has_var(defs[v.id].args)

    def root(t: ast.AST) -> str:
        while isinstance(t, (ast.Attribute, ast.Subscript)):
            t = t.value
        return t.id if isinstance(t, ast.Name) else ""

    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and ast.unparse(n.func) in PATCH_CALLS:
            vals = list(n.args[1:]) + [k.value for k in n.keywords if k.arg in ("new", "side_effect", "value")]
            if any(bare_var(v) for v in vals):
                out.append(f"{rel}:{n.lineno}: {ast.unparse(n.func)} 的替身吞 *args/**kw，改 monkeypatch.setattr 或 faithful(fake, real)")
        elif isinstance(n, ast.Assign) and bare_var(n.value):
            for t in n.targets:
                if isinstance(t, ast.Attribute) and root(t) not in EXEMPT_ROOTS:
                    out.append(f"{rel}:{n.lineno}: 给 {ast.unparse(t)} 直接赋吞 *args/**kw 的替身，改 monkeypatch.setattr 或 faithful(fake, real)")
    return out


def scan(root: Path) -> list[str]:
    out = []
    for p in sorted((root / "core/tests").rglob("*.py")):
        out += scan_source(p.read_text(encoding="utf-8"), p.relative_to(root).as_posix())
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=HERE.parents[1])
    hits = scan(ap.parse_args().root)
    for h in hits:
        print(h, file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
