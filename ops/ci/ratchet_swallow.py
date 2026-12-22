# 吞错写法只减不增；Core AST、Web/Android 文本口径，不导入业务代码。
# 用法：python3 ops/ci/ratchet_swallow.py [--update]；首次用 --init。
# 只依赖标准库；基线保存在 ratchet_misc_baseline.json 的 swallow 项。
from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KEYS = ("swallow_broad", "swallow_return_empty", "noqa_ble001", "android_catch_broad", "android_result_else", "web_empty_catch")


def always_raises(body: list[ast.stmt]) -> bool:
    """条件分支里只有一条 raise 不算整个处理器抛出了错误。"""
    for n in body:
        if isinstance(n, ast.Raise):
            return True
        if isinstance(n, ast.If) and always_raises(n.body) and always_raises(n.orelse):
            return True
        if isinstance(n, (ast.Return, ast.Break, ast.Continue)):
            return False
    return False


def empty(value: ast.AST | None) -> bool:
    return (value is None or isinstance(value, ast.Constant) and value.value in (None, False, 0, "")
            or isinstance(value, (ast.List, ast.Dict)) and not (value.elts if isinstance(value, ast.List) else value.keys))


def python_counts(source: str, *, outcome: bool = False) -> dict[str, int]:
    counts = dict.fromkeys(KEYS[:3], 0)
    tree = ast.parse(source)
    exempt = {id(h) for f in tree.body if outcome and isinstance(f, ast.FunctionDef) and f.name == "best_effort"
              for h in ast.walk(f) if isinstance(h, ast.ExceptHandler)}
    for h in ast.walk(tree):
        if not isinstance(h, ast.ExceptHandler) or id(h) in exempt:
            continue
        broad = h.type is None or any(isinstance(n, ast.Name) and n.id in ("Exception", "BaseException")
                                    or isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                                    and n.value.id == "sqlite3" and n.attr == "Error"
                                    for n in ast.walk(h.type))
        if broad and not always_raises(h.body):
            counts["swallow_broad"] += 1
            if isinstance(h.body[-1], ast.Return) and empty(h.body[-1].value):
                counts["swallow_return_empty"] += 1
    counts["noqa_ble001"] = sum(bool(re.search(r"#\s*noqa:[^\n]*\bBLE001\b", line)) for line in source.splitlines())
    return counts


def result_else(source: str) -> int:
    count = 0
    for match in re.finditer(r"\bwhen\s*\([^\n]*\)\s*\{", source):
        start, depth, end = match.end(), 1, match.end()
        while depth and end < len(source):
            depth += (source[end] == "{") - (source[end] == "}")
            end += 1
        body = source[start:end]
        if "ShellClip." in body:
            count += len(re.findall(r"\belse\s*->", body))
    return count


def measure(root: Path) -> dict[str, int]:
    counts = dict.fromkeys((*KEYS, "best_effort_uses"), 0)
    for path in sorted((root / "core/src/pam").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for key, value in python_counts(source, outcome=path.relative_to(root).as_posix() == "core/src/pam/base/outcome.py").items():
            counts[key] += value
        counts["best_effort_uses"] += len(re.findall(r"\bwith\s+best_effort\s*\(", source))
    for path in sorted((root / "android").rglob("*.kt")):
        if "hands" not in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        counts["android_catch_broad"] += len(re.findall(r"\bcatch\s*\(\s*\w+\s*:\s*(?:Throwable|Exception)\b", source))
        counts["android_result_else"] += result_else(source)
    for path in sorted((root / "web/src").rglob("*")):
        if path.suffix not in (".ts", ".tsx"):
            continue
        source = path.read_text(encoding="utf-8")
        counts["web_empty_catch"] += len(re.findall(r"\.catch\s*\(\s*\([^)]*\)\s*=>\s*(?:\{\s*\}|null\b|undefined\b)\s*\)|(?<!\.)\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}", source))
        counts["best_effort_uses"] += len(re.findall(r"(?<!function )\bbestEffort\(", source))
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--baseline", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--init", action="store_true")
    group.add_argument("--update", action="store_true")
    args = parser.parse_args(argv)
    path = args.baseline or args.root / "ops/ci/ratchet_misc_baseline.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    counts = measure(args.root)
    if args.init and "swallow" in data:
        print("拒绝初始化：吞错基线已存在")
        return 1
    baseline = data.get("swallow", {})
    failures = [f"{key}: {counts[key]} > {baseline.get(key, 0)}" for key in KEYS if counts[key] > baseline.get(key, 0)]
    if failures and not args.init:
        print("吞错棘轮失败：" + "，".join(failures))
        return 1
    if args.init or args.update:
        data["swallow"] = {key: counts[key] for key in KEYS}
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("ratchet_swallow 通过：" + "，".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
