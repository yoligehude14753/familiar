#!/usr/bin/env python3
"""旧路径检查：move_map/*.toml 里每个「旧模块名」在全仓里的引用必须为零；core/src/pam/ 顶层 .py 只许是 UNITS.toml [top_level] 里登记的。

不用 `rg 'pam\\.旧名'` 当验收：日志名（pam.entry.gateway）、工具名（pam.read）、数据库文件名 pam.db 会误报。这里只看：
  1. Python 的 import 语句（绝对 / 相对，相对的按所在文件的包解析）
  2. monkeypatch.setattr / patch / patch.multiple / import_module / importorskip 的第一个字符串参数
  3. 非 Python 文本里写死的文件路径 pam/<旧名>.py 和 `-m pam.<旧名>`
退出码：0 全部为零；1 有残留（逐条打印文件:行号）。
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "core/src/pam"
CALLS = {"setattr", "patch", "multiple", "import_module", "importorskip"}
TEXT_SUFFIX = {".md", ".sh", ".mjs", ".ts", ".tsx", ".yml", ".yaml", ".json", ".toml", ".txt", ".kt", ".swift", ".ps1", ".cmd", ".bat"}


def load_old(root: Path) -> dict[str, str]:
    old: dict[str, str] = {}
    d = root / "ops/ci/move_map"
    for f in sorted(d.glob("*.toml")):
        if f.name.startswith("_"):
            continue
        old.update(tomllib.loads(f.read_text(encoding="utf-8")).get("map", {}))
    return old


def excluded(root: Path) -> list[str]:
    c = tomllib.loads((root / "ops/ci/move_map/_common.toml").read_text(encoding="utf-8")).get("exclude", [])
    return list(c) + ["plan", "tmp", "third_party", ".xj-cursor", "ops/ci/x17", "ops/ci/check_old_paths.py", "core/tests/test_check_old_paths.py"]


def tracked(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True, check=True).stdout.decode()
    return [p for p in out.split("\0") if p and (root / p).is_file()]


def package_of(rel: str) -> list[str] | None:
    p = Path(rel)
    if p.parts[:3] != ("core", "src", "pam"):
        return None
    return list(p.parts[3:-1])


def resolved_imports(tree: ast.AST, pkg: list[str] | None):
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                yield n.lineno, a.name
        elif isinstance(n, ast.ImportFrom):
            if n.level == 0:
                base = n.module or ""
            elif pkg is not None and n.level - 1 <= len(pkg):
                parts = pkg[: len(pkg) - (n.level - 1)] + (n.module.split(".") if n.module else [])
                base = ".".join(["pam"] + parts)
            else:
                continue
            yield n.lineno, base
            if base == "pam":
                for a in n.names:
                    yield n.lineno, f"pam.{a.name}"


def string_targets(tree: ast.AST):
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name in CALLS and n.args[0].value.startswith("pam."):
                yield n.lineno, n.args[0].value


def hit(mod: str, old: dict[str, str]) -> str | None:
    if not mod.startswith("pam."):
        return None
    rel = mod[4:]
    parts = rel.split(".")
    for i in range(1, len(parts) + 1):
        k = ".".join(parts[:i])
        if k in old:
            return k
    return None


def still_exists(root: Path, k: str) -> bool:
    p = SRC / k.replace(".", "/")
    return p.with_suffix(".py").is_file() or (p / "__init__.py").is_file()


def run(root: Path) -> list[str]:
    old = load_old(root)
    skip = excluded(root)
    live = {k for k in old if still_exists(root, k)}
    bad: list[str] = []
    dead = sorted((k for k in old if k not in live), key=len, reverse=True)
    alt = "|".join(re.escape(k) for k in dead)
    path_rx = re.compile(rf"(?<![\w/.-])pam/((?:{'|'.join(re.escape(k.replace('.', '/')) for k in dead)}))\.py\b")
    dash_rx = re.compile(rf"-m\s+pam\.({alt})\b")
    for rel in tracked(root):
        if any(rel == s or rel.startswith(s + "/") for s in skip):
            continue
        f = root / rel
        suf = f.suffix
        if suf == ".py":
            try:
                text = f.read_text(encoding="utf-8")
                tree = ast.parse(text)
            except (SyntaxError, UnicodeDecodeError):
                continue
            for ln, mod in list(resolved_imports(tree, package_of(rel))) + list(string_targets(tree)):
                k = hit(mod, old)
                if k and k not in live:
                    bad.append(f"{rel}:{ln}: {mod}（旧 {k} → {old[k]}）")
        if suf == ".py" or suf in TEXT_SUFFIX or f.name in {"Dockerfile"}:
            try:
                text = f.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if "pam/" in line:
                    for m in path_rx.finditer(line):
                        k = m.group(1).replace("/", ".")
                        bad.append(f"{rel}:{i}: 写死路径 {m.group(0)}（→ {old[k]}）")
                if "-m" in line:
                    for m in dash_rx.finditer(line):
                        bad.append(f"{rel}:{i}: {m.group(0)}（→ {old[m.group(1)]}）")
    u = tomllib.loads((root / "core/UNITS.toml").read_text(encoding="utf-8"))
    top = u.get("top_level")
    if top is not None:
        allowed = set(top["fixed"]) | {d["module"] for d in top["deferred"]}
        extra = sorted({p.stem for p in SRC.glob("*.py")} - allowed)
        if extra:
            bad.append(f"core/src/pam/ 顶层多出不在保留清单里的文件：{extra}")
    return bad


def main() -> int:
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else REPO
    bad = run(root)
    for b in bad:
        print(b)
    print(f"旧路径检查：{'通过（零残留）' if not bad else f'{len(bad)} 处残留'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
