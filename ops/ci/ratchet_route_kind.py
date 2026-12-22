#!/usr/bin/env python3
"""每个 RPC 方法都要在 Route 上显式写 kind（read / write / stream），不许靠默认值。基线 0，只用标准库。"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

KINDS = {"read", "write", "stream"}


def scan(root: Path) -> list[str]:
    bad = []
    for f in sorted((root / "core/src/pam").rglob("*.py")):
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Call) and getattr(n.func, "id", None) == "Route" and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)):
                continue
            kw = {k.arg: k.value for k in n.keywords}
            k = kw.get("kind")
            if not (isinstance(k, ast.Constant) and k.value in KINDS):
                bad.append(f"{f.relative_to(root)}:{n.lineno} {n.args[0].value}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    bad = scan(Path(ap.parse_args().root))
    if bad:
        print(f"{len(bad)} 个方法没有显式 kind（基线 0）：", *bad, sep="\n  ", file=sys.stderr)
        return 1
    print("所有方法都显式声明了 kind")
    return 0


if __name__ == "__main__":
    sys.exit(main())
