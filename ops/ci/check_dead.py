#!/usr/bin/env python3
"""死代码与过渡标记检查（治理包 M04）：现状记成基线，只许减少，不许增加。仅用标准库。

五项检查（基线文件 ops/ci/dead_baseline.json）：
  defs     core/src/pam 里定义的函数 / 类 / 模块级常量，名字在源码里只出现一次（就是定义本身），
           并且测试、e2e、运维脚本目录、各端源码里也没有出现。基线存「模块:名字」。
  prompts  prompts/REGISTRY.toml 登记了，但全仓没有任何地方按 id 或 path 引用的提示词单元。
  tables   建了表（CREATE TABLE / db.py MIGRATIONS），但全仓零读零写。
  env      config_table.json 登记了，但全仓零出现的环境变量名。
  legacy   core/src/pam/**/*.py 里「兼容 / 旧版 / 垫片 / 待删…」过渡标记的行数（去掉 oscompat 模块名的误报）。

三条规则：
  A  只许变少：任何一项变多 → 非零退出并逐条列出新增的；--update 只在「没有变多」时写回基线。
  B  豁免写在基线的 allow 段，每条 = check + name + category + reason；category 只有
       dynamic（getattr / 字符串拼名分发，扫描看不出引用）
       ops（运维 / 日志 / 调试入口；只许任务书点名的包 M24、M26、X44 加行，reason 写明谁在用）
       test_hook（只有测试在用、经 M24 判定后保留的测试观察口）
     缺类别或理由 → 失败。
  C  新增过渡标记一律失败，没有「带到期版本就放行」。唯一例外：总计划点名留到第 7 波的旧判断，
     写成固定形式 待删(M60)，脚本对它单独计数、单独设基线（pending_m60），由 M60 清零。

用法：
  python3 ops/ci/check_dead.py            对照基线检查（变多 → 退出码 1；基线或豁免写错 → 2）
  python3 ops/ci/check_dead.py --update   现状没有比基线多时，把基线刷新成现状（allow 原样保留）
  --root DIR  --baseline FILE             指定仓库根 / 基线文件（测试用临时目录时用）
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import os
import re
import sys
import tomllib
from pathlib import Path

CHECKS = ("defs", "prompts", "tables", "env")
CATEGORIES = ("dynamic", "ops", "test_hook")
LEGACY_RE = re.compile(r"legacy|兼容|旧版|deprecated|shim|compat|回落|垫片|待删", re.I)
M60_MARK = "待删(M60)"
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SKIP_PARTS = ("node_modules", "__pycache__", "/build", "/dist", ".venv", "/.gradle", "/Pods", ".build", ".git/")

SRC_DIRS = ("core/src", "diary")
SRC_EXTS = (".py", ".toml", ".json", ".md", ".txt", ".sh", ".html", ".js")
TEST_DIRS = ("core/tests", "e2e")
TEST_EXTS = (".py", ".sh", ".toml", ".json")
# 「引用方」：全部运维脚本目录 + 各端源码（ops/inspiration_demo.py 这类脚本在用的定义不能算死）
OTHER_DIRS = (
    "core/scripts", "ops", "scripts", "macos/scripts", "android/scripts", "relay", "cli",
    "web/src", "android/app/src/main", "macos/Sources", "windows/src", "site",
)
OTHER_EXTS = (".py", ".sh", ".mjs", ".ts", ".tsx", ".kt", ".swift", ".js", ".toml")
# env：登记的环境变量在全仓（不含测试和文档）有没有被读
ENV_DIRS = (
    "core/src", "core/scripts", "ops", "scripts", "cli", "web/src", "web/scripts", "android/app",
    "android/build.gradle.kts", "macos", "windows/src", "windows/scripts", "windows/build", "ios",
    "site", "relay", "e2e", ".github", "diary",
)
ENV_EXTS = (
    ".py", ".sh", ".mjs", ".js", ".ts", ".tsx", ".kt", ".kts", ".swift", ".yml", ".yaml", ".toml",
    ".plist", ".nsh", ".json", ".gradle", ".properties", ".html", ".rb",
)
# tables：表在非测试代码里有没有被读写
TABLE_DIRS = ("core/src", "diary", "core/scripts", "ops", "scripts", "relay", "cli")
TABLE_EXTS = (".py", ".sh", ".mjs", ".js", ".ts")
BASELINE_REL = "ops/ci/dead_baseline.json"
SELF_EXCLUDE = {BASELINE_REL, "ops/ci/check_dead.py"}


class Repo:
    def __init__(self, root: Path):
        self.root = root
        self.pkg = root / "core/src/pam"
        self._cache: dict[Path, str] = {}

    def read(self, p: Path) -> str:
        if p not in self._cache:
            self._cache[p] = p.read_text(encoding="utf-8", errors="ignore")
        return self._cache[p]

    def files(self, dirs, exts):
        for rel in dirs:
            base = self.root / rel
            if base.is_file():
                if base.name.endswith(exts):
                    yield base
                continue
            for d, subs, fs in os.walk(base):
                dd = d.replace(os.sep, "/") + "/"
                if any(x in dd for x in SKIP_PARTS):
                    subs[:] = []
                    continue
                for f in fs:
                    p = Path(d) / f
                    if f.endswith(exts) and p.relative_to(self.root).as_posix() not in SELF_EXCLUDE:
                        yield p

    def idents(self, dirs, exts) -> collections.Counter:
        c: collections.Counter = collections.Counter()
        for p in self.files(dirs, exts):
            c.update(IDENT.findall(self.read(p)))
        return c

    def rel(self, p: Path) -> str:
        return p.relative_to(self.root).as_posix()

    def module(self, p: Path) -> str:
        parts = list(p.relative_to(self.pkg).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        return ".".join(["pam", *parts])


# ---------------------------------------------------------------- 1 defs
_BENIGN_DECO = ("staticmethod", "classmethod", "property", "dataclass", "functools", "contextlib", "override")


def scan_defs(repo: Repo) -> dict[str, str]:
    """死定义：名字 -> 'path:line'。键是「模块:名字」，方法写成「模块:类.方法」。"""
    if not repo.pkg.is_dir():
        return {}
    src = repo.idents(SRC_DIRS, SRC_EXTS)
    test = repo.idents(TEST_DIRS, TEST_EXTS)
    other = repo.idents(OTHER_DIRS, OTHER_EXTS)
    out: dict[str, str] = {}
    for p in sorted(repo.pkg.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        try:
            tree = ast.parse(repo.read(p))
        except SyntaxError:
            continue
        mod = repo.module(p)

        def add(name: str, qual: str, line: int, deco: list[str]) -> None:
            if name in ("_", "log", "logger", "__all__") or (name.startswith("__") and name.endswith("__")):
                return
            if src[name] > 1 or other[name] or test[name]:
                return
            if any(not d.startswith(_BENIGN_DECO) for d in deco):  # 带路由 / 注册类装饰器的，是被框架引用的
                return
            out[f"{mod}:{qual}"] = f"{repo.rel(p)}:{line}"

        def visit(body, cls: str | None = None) -> None:
            for n in body:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    add(n.name, f"{cls}.{n.name}" if cls else n.name, n.lineno, [ast.unparse(d) for d in n.decorator_list])
                    if isinstance(n, ast.ClassDef):
                        visit(n.body, n.name)
                elif cls is None and isinstance(n, (ast.Assign, ast.AnnAssign)):
                    targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                    for tg in targets:
                        if isinstance(tg, ast.Name):
                            add(tg.id, tg.id, n.lineno, [])

        visit(tree.body)
    return out


# ---------------------------------------------------------------- 2 prompts
def scan_prompts(repo: Repo) -> dict[str, str]:
    reg_path = repo.pkg / "prompts/REGISTRY.toml"
    if not reg_path.is_file():
        return {}
    units = tomllib.loads(repo.read(reg_path)).get("unit", [])
    py = "\n".join(repo.read(p) for p in repo.files(("core/src/pam", "diary"), (".py",)))
    tomls = "\n".join(
        repo.read(p) for p in repo.files(("core/src/pam",), (".toml",)) if p != reg_path
    )
    mds = "\n".join(repo.read(p) for p in repo.files(("core/src/pam/prompts",), (".md",)))
    out: dict[str, str] = {}
    for u in units:
        kind, uid, path = u.get("kind"), u.get("id", ""), u.get("path", "")
        if kind not in ("prompt_block", "pipeline_prompt", "policy") or not uid or not path:
            continue
        noext = os.path.splitext(path)[0]
        base = os.path.basename(noext)
        keys = {noext, base}
        if noext.startswith("blocks/"):
            keys.add(noext[len("blocks/"):])
        for k in list(keys):
            if k.endswith("_en"):
                keys.add(k[:-3])
        quoted = [q + k + q for k in keys for q in ('"', "'")]
        quoted += ['"' + uid + '"', "'" + uid + "'", '"' + path + '"', "'" + path + "'", base + ".md"]
        used = any(q in py for q in quoted) or ('"' + uid + '"') in tomls or ("{{" + base + "}}") in mds
        if not used:
            out[uid] = path
    return out


# ---------------------------------------------------------------- 3 tables
_TABLE_HEAD = re.compile(r"CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?!IF\b)([A-Za-z_]\w*)", re.I)


_TABLE_USE = re.compile(r"(?:\bFROM|\bJOIN|\bINTO|\bUPDATE)\s+([A-Za-z_]\w*)", re.I)  # INTO 已含 REPLACE INTO / INSERT OR x INTO
_TABLE_QUOTED = re.compile(r"[\"']([A-Za-z_]\w*)[\"']")  # 写在名单 / 拼 SQL 用的字面量里


def _without_migrations(src: str) -> str:
    """db.py 的 MIGRATIONS 字典只是补列声明，里面的表名不算「有人读写」。"""
    try:
        for n in ast.parse(src).body:
            if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "MIGRATIONS":
                lines = src.split("\n")
                return "\n".join(lines[: n.lineno - 1] + lines[n.end_lineno:])
    except SyntaxError:
        pass
    return src


def _registered_tables(tables_py: Path) -> dict[str, str] | None:
    """读 pam/store/tables.py 的登记表（M02）：表名 -> 登记位置。只执行这一个文件（它不 import 业务模块），不 import pam。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_pam_tables_for_check_dead", tables_py)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclass 要能按模块名找到自己
    try:
        spec.loader.exec_module(mod)
        names = list(mod.all_tables())
    finally:
        sys.modules.pop(spec.name, None)
    text = tables_py.read_text(encoding="utf-8")
    where = {}
    for t in names:
        i = text.find(f'"{t}"')
        where[t] = f"core/src/pam/store/tables.py:{text.count(chr(10), 0, i) + 1 if i >= 0 else 1}"
    return where


def scan_tables(repo: Repo) -> dict[str, str]:
    """死表：表名 -> 位置。表集合读 pam.tables 的登记表；没有登记表（测试用的临时目录）时退回扫 CREATE TABLE。"""
    if not repo.pkg.is_dir():
        return {}
    reg = repo.pkg / "store/tables.py"
    registered = _registered_tables(reg) if reg.is_file() else None
    created: dict[str, str] = {}
    for p in repo.files(("core/src/pam", "diary"), (".py",)):
        s = repo.read(p)
        for m in _TABLE_HEAD.finditer(s):
            created.setdefault(m.group(1), f"{repo.rel(p)}:{s.count(chr(10), 0, m.start()) + 1}")
    db = repo.pkg / "store/db.py"
    if db.is_file():
        try:
            for n in ast.parse(repo.read(db)).body:
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "MIGRATIONS":
                    for t in ast.literal_eval(n.value):
                        created.setdefault(t, f"{repo.rel(db)}:{n.lineno}")
        except (SyntaxError, ValueError):
            pass
    if registered is None:
        tables = created
    else:  # 表名以登记表为准；源码里没有任何建表语句的（只存在于老库、新库不建）不算「建了没人用」
        tables = {t: where for t, where in registered.items() if t in created}
    body = "\n".join(
        _without_migrations(repo.read(p)) if p == db else repo.read(p)
        for p in repo.files(TABLE_DIRS, TABLE_EXTS)
        if p != repo.pkg / "store/tables.py"  # 登记表自己写满了表名，不算「有人读写」
    )
    touched = {m.group(1).lower() for m in _TABLE_USE.finditer(body)} | {m.group(1).lower() for m in _TABLE_QUOTED.finditer(body)}
    return {t: where for t, where in sorted(tables.items()) if t.lower() not in touched}


# ---------------------------------------------------------------- 4 env
def scan_env(repo: Repo) -> dict[str, str]:
    cfg = repo.pkg / "data/config_table.json"
    if not cfg.is_file():
        return {}
    d = json.loads(repo.read(cfg))
    names: dict[str, str] = {}
    for g in d.get("groups", []):
        for v in g.get("vars", []):
            names.setdefault(v["name"], g["id"])
    for g in d.get("internal", []):
        for n in g.get("names", []):
            names.setdefault(n, g["id"])
    seen: set[str] = set()
    for p in repo.files(ENV_DIRS, ENV_EXTS):
        if p == cfg:
            continue
        seen.update(IDENT.findall(repo.read(p)))
    return {n: f"config_table.json 组 {g}" for n, g in sorted(names.items()) if n not in seen}


# ---------------------------------------------------------------- 5 legacy
def scan_legacy(repo: Repo) -> tuple[dict[str, list[tuple[int, str]]], dict[str, list[tuple[int, str]]]]:
    """返回 (普通过渡标记, 固定写法 待删(M60))，各为 文件 -> [(行号, 行文)]。"""
    plain: dict[str, list[tuple[int, str]]] = {}
    m60: dict[str, list[tuple[int, str]]] = {}
    if not repo.pkg.is_dir():
        return plain, m60
    for p in sorted(repo.pkg.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        for i, line in enumerate(repo.read(p).split("\n"), 1):
            probe = re.sub("oscompat", "", line, flags=re.I)
            if M60_MARK in probe:
                m60.setdefault(repo.rel(p), []).append((i, line.strip()))
            elif LEGACY_RE.search(probe):
                plain.setdefault(repo.rel(p), []).append((i, line.strip()))
    return plain, m60


def count(d: dict[str, list]) -> int:
    return sum(len(v) for v in d.values())


# ---------------------------------------------------------------- 基线与比较
def load_baseline(path: Path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def validate_allow(allow) -> list[str]:
    errs = []
    if not isinstance(allow, list):
        return ["allow 必须是列表"]
    for i, a in enumerate(allow):
        tag = f"allow[{i}] {a.get('name', '?') if isinstance(a, dict) else a}"
        if not isinstance(a, dict):
            errs.append(f"{tag}: 必须是对象")
            continue
        if a.get("check") not in CHECKS:
            errs.append(f"{tag}: check 必须是 {'/'.join(CHECKS)} 之一")
        if not str(a.get("name", "")).strip():
            errs.append(f"{tag}: 缺 name")
        if a.get("category") not in CATEGORIES:
            errs.append(f"{tag}: 缺类别或类别不在 {'/'.join(CATEGORIES)} 里")
        if not str(a.get("reason", "")).strip():
            errs.append(f"{tag}: 缺理由（一句话，写明为什么留、谁在用）")
    return errs


def scan_all(repo: Repo) -> dict:
    plain, m60 = scan_legacy(repo)
    return {
        "defs": scan_defs(repo), "prompts": scan_prompts(repo), "tables": scan_tables(repo),
        "env": scan_env(repo), "legacy": plain, "pending_m60": m60,
    }


def evaluate(cur: dict, base: dict) -> tuple[list[str], list[str]]:
    """返回 (新增条目文本, 提示)。"""
    allow = base.get("allow", [])
    allowed = {(a["check"], a["name"]) for a in allow}
    new: list[str] = []
    notes: list[str] = []
    for chk in CHECKS:
        base_set = set(base.get(chk, []))
        for name, where in sorted(cur[chk].items()):
            if name not in base_set and (chk, name) not in allowed:
                new.append(f"[{chk}] 新增 {name}  （{where}）")
        for a in allow:
            if a["check"] == chk and a["name"] not in cur[chk]:
                notes.append(f"[{chk}] 豁免已无用，可以从 allow 删掉：{a['name']}")
    for key, label in (("legacy", "过渡标记"), ("pending_m60", "待删(M60)")):
        b = base.get(key, {})
        b_count, b_files = int(b.get("count", 0)), b.get("per_file", {})
        c = cur[key]
        if count(c) > b_count:
            new.append(f"[{key}] {label}从 {b_count} 条变成 {count(c)} 条（只许减不许增；{M60_MARK} 写法只限总计划点名的包）")
            for f, rows in sorted(c.items()):
                if len(rows) > int(b_files.get(f, 0)):
                    new.append(f"    {f}：{b_files.get(f, 0)} → {len(rows)} 条")
                    for ln, text in rows:
                        new.append(f"      {f}:{ln}: {text[:100]}")
    return new, notes


def render_baseline(cur: dict, allow: list) -> dict:
    allowed = {(a["check"], a["name"]) for a in allow}
    cur = {**cur, **{c: {k: v for k, v in cur[c].items() if (c, k) not in allowed} for c in CHECKS}}
    return {
        "_说明": "死代码与过渡标记基线（M04）：只许变少。刷新用 python3 ops/ci/check_dead.py --update（变多会被拒绝）。"
                 "allow 的 category 只有 dynamic / ops / test_hook，每条必须带理由；规则见 ops/ci/check_dead.py 开头。",
        "defs": sorted(cur["defs"]),
        "prompts": sorted(cur["prompts"]),
        "tables": sorted(cur["tables"]),
        "env": sorted(cur["env"]),
        "legacy": {"count": count(cur["legacy"]), "files": len(cur["legacy"]),
                   "per_file": {f: len(r) for f, r in sorted(cur["legacy"].items())}},
        "pending_m60": {"count": count(cur["pending_m60"]),
                        "per_file": {f: len(r) for f, r in sorted(cur["pending_m60"].items())}},
        "allow": allow,
    }


def summary(cur: dict, base: dict | None) -> list[str]:
    rows = []
    allowed = {(a["check"], a["name"]) for a in base.get("allow", [])} if base else set()
    for chk in CHECKS:
        b = len(base.get(chk, [])) if base else "-"
        ex = sum(1 for n in cur[chk] if (chk, n) in allowed)
        rows.append(f"  {chk:<12} 现状 {len(cur[chk]) - ex:>4}   基线 {b}" + (f"   （另有 {ex} 条豁免）" if ex else ""))
    for key in ("legacy", "pending_m60"):
        b = base.get(key, {}).get("count", "-") if base else "-"
        rows.append(f"  {key:<12} 现状 {count(cur[key]):>4}   基线 {b}   （{len(cur[key])} 个文件）")
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="死代码与过渡标记检查（只许变少）")
    ap.add_argument("--update", action="store_true", help="现状没有变多时刷新基线")
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    ap.add_argument("--baseline", type=Path, default=None)
    a = ap.parse_args(argv)
    repo = Repo(a.root.resolve())
    bpath = a.baseline or repo.root / BASELINE_REL

    base = load_baseline(bpath)
    if base is not None:
        errs = validate_allow(base.get("allow", []))
        if errs:
            print("基线的 allow 段不合格：", *errs, sep="\n  ")
            return 2
    elif not a.update:
        print(f"没有基线文件 {bpath}；首次生成用 --update")
        return 2

    cur = scan_all(repo)
    print("死代码与过渡标记：")
    print(*summary(cur, base), sep="\n")

    if base is None:
        new, notes = [], []
    else:
        new, notes = evaluate(cur, base)
    for n in notes:
        print("提示：" + n)
    if new:
        print("\n比基线多了（不允许）：")
        print(*[("  " + x if not x.startswith("    ") else x) for x in new], sep="\n")
        if a.update:
            print("\n--update 拒绝：现状比基线多，只许变少。先处理上面的新增。")
        else:
            print("\n处理：删掉新增的死代码 / 过渡标记；确属动态分发或运维入口，在基线 allow 段加一行（带类别和理由）。")
        return 1

    if a.update:
        allow = base.get("allow", []) if base else []
        out = render_baseline(cur, allow)
        bpath.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"基线已写入 {bpath}")
    else:
        print("通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
