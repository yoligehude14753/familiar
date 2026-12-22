#!/usr/bin/env python3
"""写失败被吞掉的「只减不增」棘轮（docs/design/errors.md）。

背景：STR-01 等问题都是同一个样子——try 里写库 / 写文件，except 接住存储类异常后不再往上抛，上层把「函数返回了」当成「写成功了」。
本脚本按语法树找出这类 except，按文件计数；某个文件的数量超过基线就失败。

算一处的条件（三条都满足）：
  1. try 体里有写：调用 `.write(` / `write_off_loop` / `executemany` / `executescript`，或字符串字面量里有 INSERT / UPDATE / DELETE / REPLACE INTO；
  2. except 接的是宽类型：裸 except、Exception、BaseException、sqlite3.Error、sqlite3.OperationalError、sqlite3.DatabaseError、OSError；
  3. except 体里没有 raise。
豁免：except 那一行或上一行写注释 `best-effort: 原因`（原因必写）。表示按规则属于「尽量成功 / 可以丢」档，评审时看得到。

只用标准库，不 import Core。

用法：
  ratchet_swallow.py            检查：任一文件超过基线就退出码 1，并列出这个文件的每一处
  ratchet_swallow.py --list     列出全部命中，不比基线
  ratchet_swallow.py --update   把基线收紧到现状（只许变少：有文件变多时拒绝）
  ratchet_swallow.py --init     第一次建基线（基线文件已存在时拒绝）
  ratchet_swallow.py --root DIR --baseline FILE   指定仓库根 / 基线（测试用）
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BASELINE = HERE / "swallow_baseline.json"
SOURCE_DIR = "core/src/pam"
MARK = "best-effort:"
WRITE_CALLS = frozenset({"write", "write_off_loop", "executemany", "executescript"})
WRITE_SQL = re.compile(r"\b(INSERT|UPDATE|DELETE|REPLACE\s+INTO)\b", re.I)
BROAD_TYPES = frozenset({"Exception", "BaseException", "OSError", "sqlite3.Error", "sqlite3.OperationalError", "sqlite3.DatabaseError"})


def try_body_writes(try_node: ast.Try) -> bool:
    for statement in try_node.body:
        for node in ast.walk(statement):
            if isinstance(node, ast.Call):
                called = node.func
                called_name = called.attr if isinstance(called, ast.Attribute) else getattr(called, "id", "")
                if called_name in WRITE_CALLS:
                    return True
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and WRITE_SQL.search(node.value):
                return True
    return False


def caught_type_names(handler: ast.ExceptHandler) -> list[str]:
    if handler.type is None:
        return ["BaseException"]
    caught = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return [ast.unparse(one_type) for one_type in caught]


def handler_is_broad(handler: ast.ExceptHandler) -> bool:
    return any(name in BROAD_TYPES for name in caught_type_names(handler))


def handler_reraises(handler: ast.ExceptHandler) -> bool:
    return any(isinstance(node, ast.Raise) for statement in handler.body for node in ast.walk(statement))


def handler_marked(source_lines: list[str], handler: ast.ExceptHandler) -> bool:
    line_index = handler.lineno - 1
    nearby = source_lines[max(0, line_index - 1): line_index + 1]
    return any(MARK in line and line.split(MARK, 1)[1].strip() for line in nearby)


def scan_file(path: Path) -> list[tuple[int, str]]:
    source_text = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source_text)
    except SyntaxError:
        return []
    source_lines = source_text.splitlines()
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try) or not try_body_writes(node):
            continue
        for handler in node.handlers:
            if handler_is_broad(handler) and not handler_reraises(handler) and not handler_marked(source_lines, handler):
                hits.append((handler.lineno, "except " + ", ".join(caught_type_names(handler))))
    return hits


def scan(root: Path) -> dict[str, list[tuple[int, str]]]:
    hits_by_file: dict[str, list[tuple[int, str]]] = {}
    for path in sorted((root / SOURCE_DIR).rglob("*.py")):
        file_hits = scan_file(path)
        if file_hits:
            hits_by_file[path.relative_to(root).as_posix()] = sorted(file_hits)
    return hits_by_file


def load_baseline(baseline_path: Path) -> dict[str, int]:
    if not baseline_path.exists():
        return {}
    return {name: int(count) for name, count in json.loads(baseline_path.read_text(encoding="utf-8")).get("files", {}).items()}


def write_baseline(baseline_path: Path, counts: dict[str, int]) -> None:
    payload = {"total": sum(counts.values()), "files": dict(sorted(counts.items()))}
    baseline_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="写失败被吞掉的棘轮（只减不增）")
    parser.add_argument("--root", type=Path, default=REPO)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--init", action="store_true", help="第一次建基线（基线文件已存在时拒绝）")
    arguments = parser.parse_args(argv)

    hits_by_file = scan(arguments.root)
    current_counts = {name: len(file_hits) for name, file_hits in hits_by_file.items()}
    if arguments.init:
        if arguments.baseline.exists():
            print(f"{arguments.baseline} 已存在，用 --update 收紧", file=sys.stderr)
            return 1
        write_baseline(arguments.baseline, current_counts)
        print(f"基线已建：{sum(current_counts.values())} 处")
        return 0
    if arguments.list:
        for name, file_hits in hits_by_file.items():
            for line_number, description in file_hits:
                print(f"{name}:{line_number}: {description}")
        print(f"共 {sum(current_counts.values())} 处")
        return 0

    baseline_counts = load_baseline(arguments.baseline)
    grown_files = {name: count for name, count in current_counts.items() if count > baseline_counts.get(name, 0)}
    if grown_files:
        for name in sorted(grown_files):
            print(f"{name}：{grown_files[name]} 处，基线 {baseline_counts.get(name, 0)}", file=sys.stderr)
            for line_number, description in hits_by_file[name]:
                print(f"  {name}:{line_number}: {description}", file=sys.stderr)
        print("写失败被吞掉的地方变多了：按 docs/design/errors.md 的三档处理——必须成功的往上抛；"
              f"确属尽量成功 / 可以丢的，在 except 那一行写注释 `{MARK} 原因`", file=sys.stderr)
        return 1

    if arguments.update:
        write_baseline(arguments.baseline, current_counts)
        print(f"基线已收紧：{sum(baseline_counts.values())} → {sum(current_counts.values())}")
        return 0

    print(f"写失败被吞掉 {sum(current_counts.values())} 处（基线 {sum(baseline_counts.values())}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
