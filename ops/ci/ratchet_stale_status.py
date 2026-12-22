#!/usr/bin/env python3
"""旧状态词静默失效的「只减不增」棘轮（M44 收尾，基线 0）。

背景：任务状态收敛成登记表的 13 个词（core/src/pam/jobs/vocab.py）后，凡是还拿旧词（OLD_TO_NEW 的第二个分量，如 done / skipped /
timeout / pending / stopped / finished …）去「读出来的状态值」上做判断的地方，判断永远不成立却不报错（stop_report.py 的
`rs == "pending_approval"` 就是这样漏掉的）。本脚本把这类写法查出来，数量必须是 0。

只看状态值语义，不看自然语言文案：
  P1 取自运行状态表的值：变量由「SQL 字面量里提到 vocab.TABLES 某张表」的调用得到（或其 for / 推导式迭代变量），
     再对它的状态列（`r["status"]` / `r.get("status")` / `r["state"]`）或由它取出的变量，与该表的旧词做 == / != / in / not in。
     旧词按表区分：task_runs 的 timeout 是旧词，wf_runs 的 timeout 不是。
  P2 已退役、没有任何合法用途的词（vocab.RETIRED_ANYWHERE，如工作流确认等待的 pending_approval）：代码里任何位置出现这个字符串字面量。
  P3 端上（web / android / macos）：状态 / 原因类字段与「只属于运行状态表的旧词」（vocab.CLIENT_OLD）的比较。
     done / ok / pending / stopped 这类到处都有别的含义的词不在端上扫，靠 P1 / 契约表（contract_scan.py）。
允许的写法：内部结局词落库前才过 vocab.convert（这类比较发生在转换之前）、迁移代码、对端兼容、测试夹具；
  在那一行或上一行写注释 `stale-status-ok: 原因` 即豁免（原因必写，评审时看得到）。迁移所在的 db.py 的 _migrate、各 ensure_schema、
  jobs/vocab.py、暂缓模块（bots/ groups/ comm.py）、tests 不扫。

只用标准库（ast + 正则），不 import Core。

用法：
  ratchet_stale_status.py            检查：命中数大于基线（0）就退出码 1，并列出每一处
  ratchet_stale_status.py --list     只列命中，不比基线
  ratchet_stale_status.py --root DIR --baseline FILE   指定仓库根 / 基线（测试用）
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BASE = HERE / "stale_status_baseline.json"
MARK = "stale-status-ok"
SKIP_FILES = ("jobs/vocab.py", "store/db.py")  # 旧词唯一合法的家：映射表与历史行迁移
CLIENT_DIRS = ("web/src", "android/app/src/main", "macos/Sources")
CLIENT_EXT = (".ts", ".tsx", ".kt", ".swift")
_CMP = r"(?:===?|!==?|==|!=)"
_ACC = r"[\w.?!]*(?:status|state)\w*"


def load_vocab(root: Path):
    spec = importlib.util.spec_from_file_location("_pam_vocab", root / "core/src/pam/jobs/vocab.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # vocab.py 是纯数据，没有 import
    return mod


def old_words(v) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for (table, word) in v.OLD_TO_NEW:
        out.setdefault(table, set()).add(word)
    for table, words in getattr(v, "OLD_EXTRA", {}).items():
        out.setdefault(table, set()).update(words)
    return out


def _strs(node: ast.AST) -> list[str]:
    out = []
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            out.append(n.value)
        elif isinstance(n, ast.JoinedStr):
            out.append("".join(x.value if isinstance(x, ast.Constant) else "?" for x in n.values))
    return out


def _tables_in(node: ast.AST, tables: dict[str, str]) -> set[str]:
    """表达式里有哪张运行状态表的 SQL：只看调用的字符串实参，且必须像 SQL。"""
    found: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            for a in [*n.args, *[k.value for k in n.keywords]]:
                for s in _strs(a):
                    if re.search(r"\b(SELECT|UPDATE|INSERT|DELETE)\b", s, re.I):
                        found |= {t for t in tables if re.search(rf"\b{t}\b", s)}
    return found


def _names(target: ast.AST) -> list[str]:
    return [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]


def _words(n: ast.AST) -> list[str]:
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return [n.value]
    if isinstance(n, (ast.Tuple, ast.List, ast.Set)):
        return [e.value for e in n.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


class _Scope:
    """一个函数（或模块顶层）：先收集「行变量」，再找对状态列的比较。"""

    def __init__(self, body_nodes: list[ast.AST], tables: dict[str, str], olds: dict[str, set[str]]):
        self.tables, self.olds = tables, olds
        self.nodes = body_nodes
        self.rows: dict[str, set[str]] = {}    # 行变量 → 表
        self.stat: dict[str, set[str]] = {}    # 由行变量取出的状态值变量 → 表

    def _walk(self):
        for top in self.nodes:
            yield from ast.walk(top)

    def collect(self) -> None:
        for _ in range(2):  # 两遍：行变量之间可以接力（x = y；for r in rows）
            for n in self._walk():
                if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
                    tg = n.targets if isinstance(n, ast.Assign) else [n.target]
                    ts = _tables_in(n.value, self.tables) | self._carried(n.value)
                    if ts:
                        for t in tg:
                            for name in _names(t):
                                self.rows.setdefault(name, set()).update(ts)
                    st = self._status_of(n.value)
                    if st:
                        for t in tg:
                            for name in _names(t):
                                self.stat.setdefault(name, set()).update(st)
                elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
                    ts = _tables_in(n.iter, self.tables) | self._carried(n.iter)
                    if ts:
                        for name in _names(n.target):
                            self.rows.setdefault(name, set()).update(ts)

    def _carried(self, e: ast.AST) -> set[str]:
        """e 本身还是「行 / 行列表」：同名别名、按序号或切片取元素。取列（r["x"]）得到的是值，不再算行。"""
        while isinstance(e, ast.Subscript) and not (isinstance(e.slice, ast.Constant) and isinstance(e.slice.value, str)):
            e = e.value
        if isinstance(e, ast.Name):
            return set(self.rows.get(e.id, ()))
        return set()

    def _status_of(self, e: ast.AST) -> set[str]:
        """e 是不是「行变量的状态列」：r["status"] / r.get("status") / 已取出的状态变量。返回表集合。"""
        base: ast.AST | None = None
        key: str | None = None
        if isinstance(e, ast.Subscript) and isinstance(e.slice, ast.Constant) and isinstance(e.slice.value, str):
            base, key = e.value, e.slice.value
        elif isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) and e.func.attr == "get" and e.args \
                and isinstance(e.args[0], ast.Constant) and isinstance(e.args[0].value, str):
            base, key = e.func.value, e.args[0].value
        if isinstance(e, ast.Name) and e.id in self.stat:
            return self.stat[e.id]
        if base is not None and isinstance(base, ast.Name) and base.id in self.rows:
            ts = {t for t in self.rows[base.id] if self.tables[t] == key}
            return ts
        return set()

    def hits(self):
        for n in self._walk():
            if not isinstance(n, ast.Compare):
                continue
            sides = [n.left, *n.comparators]
            for i, op in enumerate(n.ops):
                if not isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)):
                    continue
                for x, y in ((sides[i], sides[i + 1]), (sides[i + 1], sides[i])):
                    ts = self._status_of(x)
                    if not ts:
                        continue
                    bad = sorted({w for w in _words(y) for t in ts if w in self.olds.get(t, set())})
                    if bad:
                        yield n.lineno, f"P1 表 {'/'.join(sorted(ts))} 的状态值与旧词比较：{', '.join(bad)}"


def _marked(lines: list[str], line: int) -> bool:
    return MARK in lines[line - 1] or (line >= 2 and MARK in lines[line - 2])


def _skip_ranges(tree: ast.AST) -> list[tuple[int, int]]:
    return [(n.lineno, n.end_lineno or n.lineno) for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in ("ensure_schema", "_migrate", "migrate_rows")]


def scan_python(root: Path, v) -> list[tuple[str, int, str]]:
    src = root / "core/src/pam"
    tables = dict(v.TABLES)
    olds = old_words(v)
    retired = set(getattr(v, "RETIRED_ANYWHERE", {}))
    deferred = tuple(v.DEFERRED_FILES)
    out: list[tuple[str, int, str]] = []
    for f in sorted(src.rglob("*.py")):
        rel = f.relative_to(src).as_posix()
        if rel in SKIP_FILES or any(rel.startswith(p) or rel == p for p in deferred):
            continue
        text = f.read_text(encoding="utf-8")
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        lines = text.splitlines()
        skip = _skip_ranges(tree)
        found: list[tuple[int, str]] = []
        scopes: list[list[ast.AST]] = [[n for n in tree.body if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]]
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scopes.append(n.body)
        for body in scopes:
            sc = _Scope(body, tables, olds)
            sc.collect()
            found += list(sc.hits())
        if retired:  # P2：已退役词的字符串字面量（排除 docstring 与更长的文案：只认「整串等于」）
            doc = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                   and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
            for n in ast.walk(tree):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in retired and id(n) not in doc:
                    found.append((n.lineno, f"P2 已退役的状态词字面量：{n.value}（应为 {v.RETIRED_ANYWHERE[n.value]}）"))
        for line, why in sorted(set(found)):
            if any(a <= line <= b for a, b in skip) or _marked(lines, line):
                continue
            out.append((f"core/src/pam/{rel}", line, why))
    return out


def scan_clients(root: Path, v) -> list[tuple[str, int, str]]:
    words = sorted(set(getattr(v, "CLIENT_OLD", ())) | set(getattr(v, "RETIRED_ANYWHERE", {})))
    if not words:
        return []
    alt = "|".join(re.escape(w) for w in words)
    pats = [
        re.compile(rf"{_ACC}\s*{_CMP}\s*[\"'](?:{alt})[\"']"),
        re.compile(rf"[\"'](?:{alt})[\"']\s*{_CMP}\s*{_ACC}"),
        re.compile(rf"{_ACC}\s+(?:!?in|in)\s+(?:listOf|setOf|arrayOf)\([^)]*[\"'](?:{alt})[\"']"),
        re.compile(rf"\[[^\]]*[\"'](?:{alt})[\"'][^\]]*\]\.includes\(\s*{_ACC}"),
    ]
    out: list[tuple[str, int, str]] = []
    for d in CLIENT_DIRS:
        base = root / d
        if not base.exists():
            continue
        for f in sorted(base.rglob("*")):
            if f.suffix not in CLIENT_EXT or not f.is_file() or ".test." in f.name or f.name.endswith(("Test.kt", "Tests.swift")):
                continue
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
            for i, ln in enumerate(lines, 1):
                if any(p.search(ln) for p in pats) and not _marked(lines, i):
                    out.append((f.relative_to(root).as_posix(), i, f"P3 端上拿旧状态词比较：{ln.strip()[:100]}"))
    return out


def scan(root: Path = REPO) -> list[tuple[str, int, str]]:
    v = load_vocab(root)
    return scan_python(root, v) + scan_clients(root, v)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="旧状态词静默失效棘轮（基线 0）")
    ap.add_argument("--root", type=Path, default=REPO)
    ap.add_argument("--baseline", type=Path, default=BASE)
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    hits = scan(a.root)
    for f, ln, why in hits:
        print(f"{f}:{ln}: {why}")
    if a.list:
        return 0
    base = int(json.loads(a.baseline.read_text(encoding="utf-8")).get("total", 0)) if a.baseline.exists() else 0
    if len(hits) > base:
        print(f"旧状态词比较 {len(hits)} 处，基线 {base}：改成统一词 + reason_code 判断；确属迁移 / 对端兼容 / 转换前的内部结局词，"
              f"在那一行写注释 `{MARK}: 原因`", file=sys.stderr)
        return 1
    print(f"旧状态词比较 {len(hits)} 处（基线 {base}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
