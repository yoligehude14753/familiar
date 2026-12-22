#!/usr/bin/env python3
# 单测脚本的 Swift 源文件清单：给根文件，按「引用了哪个顶层符号 → 定义它的文件」求闭包，打印要传给 swiftc 的文件（每行一个）。
# 用法：swift_deps.py [--stub 替身.swift ...] 根文件...    替身里声明的符号视为已提供，不再去 Sources/PamMac 找。
# 手写清单每加一个依赖就漂移；这里从代码本身取依赖，是脚本唯一来源。
import os
import re
import sys
from pathlib import Path

SRC = Path(os.environ.get("PAM_SWIFT_SRC") or Path(__file__).resolve().parents[2] / "Sources" / "PamMac")
MODS = r"(?:(?:@\w+(?:\([^)]*\))?|public|internal|private|fileprivate|final|nonisolated|indirect|open|dynamic)\s+)*"
DECL = re.compile(r"^" + MODS + r"(?:struct|class|enum|protocol|typealias|func|actor)\s+(\w+)", re.M)
IDENT = re.compile(r"[A-Za-z_]\w*")


def strip(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    text = re.sub(r'"""(?:.|\n)*?"""', '""', text)
    return re.sub(r'"(?:\\.|[^"\\\n])*"', '""', text)


def declared(text: str) -> set:
    return set(DECL.findall(strip(text)))


def closure(roots, stubs):
    files = {p.name: p for p in SRC.glob("*.swift")}
    owner = {}
    for n, p in files.items():
        for s in declared(p.read_text(encoding="utf-8")):
            owner.setdefault(s, set()).add(n)
    provided = set()
    for s in stubs:
        provided |= declared(Path(s).read_text(encoding="utf-8"))
    seen, todo = [], [Path(r).name for r in roots]
    while todo:
        n = todo.pop(0)
        if n in seen:
            continue
        seen.append(n)
        mine = declared(files[n].read_text(encoding="utf-8"))
        for ident in set(IDENT.findall(strip(files[n].read_text(encoding="utf-8")))):
            if ident in provided or ident in mine:
                continue
            for o in owner.get(ident, ()):
                if o not in seen:
                    todo.append(o)
    return seen


if __name__ == "__main__":
    a = sys.argv[1:]
    stubs, roots = [], []
    while a:
        x = a.pop(0)
        (stubs if x == "--stub" else roots).append(a.pop(0) if x == "--stub" else x)
    for n in closure(roots, stubs):
        print(SRC / n if os.environ.get("PAM_SWIFT_SRC") else f"Sources/PamMac/{n}")
