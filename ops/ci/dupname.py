#!/usr/bin/env python3
"""重复函数检查：扫 core/src/pam，找出「除了名字外结构完全相同」的函数，和基线比，只许减少。

干什么：
  每个函数做「ast.unparse → 改名为 f → 去掉文档字符串 → 结构序列化 → md5」得到结构指纹；
  节点数 >= 25 才算，双下划线方法不算，同一指纹出现在 >= 2 个不同文件才算一组。
  出现基线里没有的指纹、或基线里某组的成员变多 → 退出码 1，打印该组全部成员位置。
  基线 ops/ci/dup_baseline.json 只存指纹和成员的「文件::函数名」，不存行号。
  白名单 ops/ci/dup_allow.txt 里的指纹不参与比较，每行必须写原因（格式见该文件头）。

怎么用（纯静态，只用标准库，可以在任何机器上直接跑）：
  python3 ops/ci/dupname.py            扫描并与基线比；通过退出 0，变多退出 1，白名单写错退出 2
  python3 ops/ci/dupname.py --list     只列出当前全部重复组（指纹 + 文件:行 函数名），不比较
  python3 ops/ci/dupname.py --update   合并掉重复函数之后跑：把变小的结果写回基线；试图改大直接报错
  --root / --baseline / --allow        换扫描目录、基线文件、白名单文件（测试用）

谁调：core/tests/test_dup_ratchet.py 对真实代码树跑一遍；接进 CI 与 verify_build 由 M15 做。

指纹不直接用 ast.dump：它的输出随 Python 版本变（3.13 起省略空字段），基线会对不上。
这里自己序列化，空字段（None、空列表、整数 0）一律省略，3.12 与 3.15 实测结果一致。
以后换 Python 版本若指纹对不上（真实代码树那条测试会失败），先看新版本给哪个节点加了字段。
"""
from __future__ import annotations

import argparse
import ast
import collections
import hashlib
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ROOT = REPO / "core" / "src" / "pam"
BASELINE = REPO / "ops" / "ci" / "dup_baseline.json"
ALLOW = REPO / "ops" / "ci" / "dup_allow.txt"
MIN_NODES = 25
CATEGORIES = ("protocol", "deferred")


def _dump(node) -> str:
    if isinstance(node, ast.Constant):
        return f"Constant({node.value!r})"   # 常量的值本身要留着（0 / False / None 各不相同），kind 不要
    if isinstance(node, ast.AST):
        # 省略 None、空列表和整数 0：新版本加的字段默认都是这几种（3.12 type_params=[]、3.15 is_lazy=0）
        parts = [f"{k}={_dump(v)}" for k, v in ast.iter_fields(node)
                 if not (v is None or (isinstance(v, (list, int)) and not v))]
        return f"{type(node).__name__}({','.join(parts)})"
    if isinstance(node, list):
        return "[" + ",".join(_dump(x) for x in node) + "]"
    return repr(node)


def fingerprint(fn: ast.AST) -> tuple[str, int]:
    """返回（结构指纹，节点数）。"""
    n = ast.parse(ast.unparse(fn)).body[0]
    n.name = "f"
    first = n.body[0] if n.body else None
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        n.body = n.body[1:] or [ast.Pass()]
    size = sum(1 for _ in ast.walk(n))
    return hashlib.md5(_dump(n).encode(), usedforsecurity=False).hexdigest(), size


def scan(root: Path) -> dict[str, list[tuple[str, str, int]]]:
    """{指纹: [(相对路径, 函数名, 行号), …]}，只留跨文件的组，成员已排序。"""
    byhash = collections.defaultdict(list)
    for d, dirs, files in os.walk(root):
        dirs.sort()
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            p = Path(d) / f
            rel = p.relative_to(root).as_posix()
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("__"):
                    fp, size = fingerprint(n)
                    if size >= MIN_NODES:
                        byhash[fp].append((rel, n.name, n.lineno))
    return {fp: sorted(v) for fp, v in byhash.items() if len({m[0] for m in v}) >= 2}


def members(group: list[tuple[str, str, int]]) -> list[str]:
    return sorted(f"{rel}::{name}" for rel, name, _ in group)


def read_baseline(path: Path) -> dict[str, list[str]]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def write_baseline(path: Path, groups: dict[str, list[str]]) -> None:
    data = {fp: sorted(groups[fp]) for fp in sorted(groups)}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_allow(path: Path) -> tuple[set[str], list[str]]:
    """返回（白名单指纹，格式错误列表）。每行：指纹 类别 原因。"""
    allowed, errors = set(), []
    if not path.exists():
        return allowed, errors
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        cols = line.split(None, 2)
        where = f"{path.name}:{i}"
        if len(cols[0]) != 32 or any(c not in "0123456789abcdef" for c in cols[0]):
            errors.append(f"{where} 第一列不是 32 位结构指纹：{cols[0]}")
        elif len(cols) < 2 or cols[1] not in CATEGORIES:
            errors.append(f"{where} 原因类别只能是 {' / '.join(CATEGORIES)}")
        elif len(cols) < 3:
            errors.append(f"{where} 没写原因")
        else:
            allowed.add(cols[0])
    return allowed, errors


def _show(fp: str, group: list[tuple[str, str, int]], out=sys.stdout) -> None:
    print(f"{fp}  {len(group)} 个", file=out)
    for rel, name, line in group:
        print(f"    {rel}:{line} {name}", file=out)


def compare(current: dict[str, list[tuple[str, str, int]]], baseline: dict[str, list[str]]):
    """返回（新增的组，成员变多的组），都是指纹列表。"""
    new = sorted(fp for fp in current if fp not in baseline)
    grown = sorted(fp for fp in current if fp in baseline and len(current[fp]) > len(baseline[fp]))
    return new, grown


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="重复函数检查（只许减少）")
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--baseline", type=Path, default=BASELINE)
    ap.add_argument("--allow", type=Path, default=ALLOW)
    ap.add_argument("--update", action="store_true", help="把变小的结果写回基线")
    ap.add_argument("--list", action="store_true", help="只列出当前全部重复组")
    a = ap.parse_args(argv)

    found = scan(a.root)
    if a.list:
        for fp in sorted(found):
            _show(fp, found[fp])
        print(f"共 {len(found)} 组 / {sum(len(v) for v in found.values())} 个函数")
        return 0

    allowed, errors = read_allow(a.allow)
    if errors:
        print("白名单格式不对：", file=sys.stderr)
        for e in errors:
            print(f"  {e}", file=sys.stderr)
        return 2
    current = {fp: v for fp, v in found.items() if fp not in allowed}
    baseline = read_baseline(a.baseline)
    new, grown = compare(current, baseline)

    if new or grown:
        err = sys.stderr
        if new:
            print(f"新增了 {len(new)} 组结构完全相同的函数（基线里没有）：", file=err)
            for fp in new:
                _show(fp, current[fp], err)
        if grown:
            print(f"基线里有 {len(grown)} 组的成员变多了：", file=err)
            for fp in grown:
                print(f"  基线 {len(baseline[fp])} 个 → 现在 {len(current[fp])} 个", file=err)
                _show(fp, current[fp], err)
        if a.update:
            print("--update 只许把基线改小，不写回。", file=err)
        else:
            print("把它们合并成一份再提交；协议要求必须各写一份的，写进 ops/ci/dup_allow.txt。", file=err)
        return 1

    now = {fp: members(v) for fp, v in current.items()}
    total = sum(len(v) for v in now.values())
    if a.update:
        if now == baseline:
            print(f"基线不用改：{len(now)} 组 / {total} 个函数")
        else:
            write_baseline(a.baseline, now)
            before = sum(len(v) for v in baseline.values())
            print(f"基线已改小：{len(baseline)} 组 / {before} 个 → {len(now)} 组 / {total} 个")
        return 0
    skipped = f"，白名单 {len(found) - len(current)} 组" if len(found) != len(current) else ""
    print(f"重复函数没有变多：{len(now)} 组 / {total} 个函数{skipped}")
    if now != baseline:
        print("基线比现状大，跑 python3 ops/ci/dupname.py --update 把它改小。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
