#!/usr/bin/env python3
"""表与键值的属主扫描（只用标准库 ast / tomllib，不 import pam 业务模块）。说明见 docs/design/storage.md「表与键的属主登记」。

扫四样（对象是 core/src/pam 下的源码字符串与调用）：
  1. 表写入点：INSERT / REPLACE / UPDATE / DELETE / DROP 的 SQL。表名来自元组 / 字典常量的循环变量时展开成具体表，
     展开不出来的记成「动态表名」；
  2. 键值的键：kv_get / kv_set / kv_del* / kv_scan 等调用的第一个参数——字面量、f-string 的字面开头、模块常量 + 变量；
  3. 建表位置：CREATE [VIRTUAL] TABLE；
  4. 绕开迁移的私有改库：ALTER TABLE、db._lock、db.conn 的使用点。

属主按 core/src/pam/store/tables.py（登记表）和 core/UNITS.toml（模块 → 单元）判定：写入点所在模块的单元 ≠ 表的属主单元 = 非属主写入。
db.py 是底座，不算；GENERIC 里的模块可以按登记表通用处理任意表。

用法（在仓库任意位置，纯静态，可直接跑）：
  table_owners.py                       打印实扫数字
  table_owners.py --check               对照 core/tests/baselines/*.json：有新增或已消失的项就退出码 1
  table_owners.py --write-baseline      把当前实扫写回基线；基线只许变小（出现基线里没有的项或数字变大就拒绝）。
                                        基线文件还不存在时第一次创建不受此限
  table_owners.py --json                实扫结果以 JSON 输出（调试用）
  可选：--src <core/src/pam> --units <core/UNITS.toml> --tables <tables.py> --baselines <目录>
"""
from __future__ import annotations

import argparse
import ast
import collections
import importlib.util
import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "core/src/pam"
UNITS = REPO / "core/UNITS.toml"
TABLES_PY = SRC / "store/tables.py"
BASELINES = REPO / "core/tests/baselines"
INFRA = frozenset({"store.db"})  # 底座：建表、补列、迁移、触发器都在这里，不算非属主
KV_FUNCS = {"kv_get", "kv_set", "kv_del", "kv_del_prefix", "kv_scan", "_kv", "_kv_set", "_kv_get"}
KV_WRITE = ("set", "del")  # 函数名里带这两个词的算写
WRITE_VERBS = ("INSERT", "UPDATE", "DELETE", "DROP")

NAME = r"([A-Za-z_][A-Za-z0-9_]*|\{§\})"
P_CREATE = re.compile(r"CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?" + NAME, re.I)
P_WRITE = re.compile(r"\b(INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM|DROP\s+TABLE(?:\s+IF\s+EXISTS)?|ALTER\s+TABLE)\s+\"?" + NAME, re.I)
# 表名在字符串之外（拼接）：只认大写的 SQL 关键字，避免把「update the …」之类的提示词当成 SQL
P_TAIL = re.compile(r"\b(INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE|DELETE\s+FROM)\s*\"?$")
P_DYN_CS = re.compile(r"\b(INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM|DROP\s+TABLE(?:\s+IF\s+EXISTS)?)\s+\"?\{§\}")


def _verb(v: str) -> str:
    w = v.upper().split()[0]
    return {"INSERT": "INSERT", "REPLACE": "INSERT", "UPDATE": "UPDATE", "DELETE": "DELETE", "DROP": "DROP", "ALTER": "ALTER"}[w]


# ---------------------------------------------------------------- 登记表与单元表

def load_tables(path: Path = TABLES_PY):
    """按文件路径加载 tables.py（它不 import 任何业务模块，不触发 pam 包的初始化）。"""
    spec = importlib.util.spec_from_file_location("_pam_tables_for_scan", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclass 要从 sys.modules 找本模块
    spec.loader.exec_module(mod)
    return mod


def load_units(path: Path = UNITS) -> tuple[dict[str, str], set[str]]:
    """模块 -> 单元 id；待删清单里的模块不属于任何单元，返回在第二项里。"""
    doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    owner = {m: u["id"] for u in doc.get("unit", []) for m in u.get("modules", [])}
    return owner, {e["module"] for e in (doc.get("excluded") or {}).get("modules", [])}


# ---------------------------------------------------------------- AST 工具

def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    out = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            out[id(c)] = n
    return out


def _docstring_ids(tree: ast.AST) -> set[int]:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            out.add(id(n.value))
    return out


def _assigns(body: list[ast.stmt], out: dict[str, ast.AST]) -> None:
    for n in body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1:
            t, v = n.targets[0], n.value
            if isinstance(t, ast.Name):
                out[t.id] = v
            elif isinstance(t, ast.Tuple) and isinstance(v, ast.Tuple) and len(t.elts) == len(v.elts):  # A, B = "x", "y"
                for a, b in zip(t.elts, v.elts):
                    if isinstance(a, ast.Name):
                        out[a.id] = b
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
            out[n.target.id] = n.value


def _module_assigns(tree: ast.Module) -> dict[str, ast.AST]:
    """模块顶层的赋值；类体里的常量（self.KEY 的来源）也并进来，同名以模块顶层为准。"""
    out: dict[str, ast.AST] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef):
            _assigns(n.body, out)
    _assigns(tree.body, out)
    return out


def _rows(node: ast.AST, consts: dict[str, ast.AST], depth: int = 0) -> list[list[ast.AST]] | None:
    """把一个「可迭代的常量」摊成行：每行是若干元素节点。元组 / 列表 / 集合 / 字典（键）/ .items() / .keys() / .values() / sorted() 等。"""
    if depth > 4:
        return None
    if isinstance(node, ast.Name):
        return _rows(consts[node.id], consts, depth + 1) if node.id in consts else None
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        rows = []
        for e in node.elts:
            rows.append(list(e.elts) if isinstance(e, (ast.Tuple, ast.List)) else [e])
        return rows
    if isinstance(node, ast.Dict):
        return [[k] for k in node.keys if k is not None]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _rows(node.left, consts, depth + 1), _rows(node.right, consts, depth + 1)
        return None if a is None or b is None else a + b
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Name) and f.id in ("sorted", "tuple", "list", "set", "frozenset", "reversed") and node.args:
            return _rows(node.args[0], consts, depth + 1)
        if isinstance(f, ast.Attribute) and not node.args:
            base = f.value
            if isinstance(base, ast.Name) and base.id in consts and isinstance(consts[base.id], ast.Dict):
                d = consts[base.id]
            elif isinstance(base, ast.Dict):
                d = base
            else:
                return None
            if f.attr == "items":
                return [[k, v] for k, v in zip(d.keys, d.values) if k is not None]
            if f.attr == "keys":
                return [[k] for k in d.keys if k is not None]
            if f.attr == "values":
                return [[v] for v in d.values]
    return None


def _target_index(target: ast.AST, name: str) -> int | None:
    if isinstance(target, ast.Name):
        return 0 if target.id == name else None
    if isinstance(target, (ast.Tuple, ast.List)):
        for i, e in enumerate(target.elts):
            if isinstance(e, ast.Name) and e.id == name:
                return i
    return None


def expand(expr: ast.AST, node: ast.AST, parents: dict[int, ast.AST], consts: dict[str, ast.AST]) -> list[str] | None:
    """表名占位符 expr 能取到的全部字符串；取不全返回 None。"""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return [expr.value]
    if not isinstance(expr, ast.Name):
        return None
    cur: ast.AST | None = node
    while cur is not None:
        if isinstance(cur, (ast.For, ast.AsyncFor)):
            i = _target_index(cur.target, expr.id)
            if i is not None:
                return _pick(_rows(cur.iter, consts), i)
        if isinstance(cur, ast.comprehension):
            i = _target_index(cur.target, expr.id)
            if i is not None:
                return _pick(_rows(cur.iter, consts), i)
        parent = parents.get(id(cur))
        if isinstance(parent, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for g in parent.generators:
                i = _target_index(g.target, expr.id)
                if i is not None:
                    return _pick(_rows(g.iter, consts), i)
        cur = parent
    v = consts.get(expr.id)
    if isinstance(v, ast.Constant) and isinstance(v.value, str):
        return [v.value]
    return None


def _pick(rows: list[list[ast.AST]] | None, i: int) -> list[str] | None:
    if not rows:
        return None
    out = []
    for r in rows:
        if i >= len(r) or not (isinstance(r[i], ast.Constant) and isinstance(r[i].value, str)):
            return None
        out.append(r[i].value)
    return out


def _fstring(n: ast.JoinedStr) -> tuple[str, list[ast.AST]]:
    parts, holes = [], []
    for v in n.values:
        if isinstance(v, ast.Constant) and isinstance(v.value, str):
            parts.append(v.value)
        else:
            parts.append("{§}")
            holes.append(v.value if isinstance(v, ast.FormattedValue) else v)
    return "".join(parts), holes


# ---------------------------------------------------------------- 结果

@dataclass
class Scan:
    module_unit: dict[str, str | None] = field(default_factory=dict)
    writes: list[tuple[str, str, int, str]] = field(default_factory=list)       # (表, 模块, 行, 动作)
    dynamic: list[tuple[str, int, str, str]] = field(default_factory=list)      # (模块, 行, 动作, 片段) 展开不出表名的写入
    creates: dict[str, list[tuple[str, int]]] = field(default_factory=lambda: collections.defaultdict(list))
    alters: list[tuple[str, int, str]] = field(default_factory=list)            # (模块, 行, ALTER / db._lock / db.conn)
    kv_calls: list[dict] = field(default_factory=list)                          # {key, resolved, op, module, line, expr}
    kv_sql: list[tuple[str, int, str]] = field(default_factory=list)            # (模块, 行, 动作) 直接对 kv 表写 SQL
    ddl: list[tuple[str, int, str]] = field(default_factory=list)               # (模块, 行, 文本) 含 CREATE TABLE 的字符串（静态算列用）
    migrations: dict = field(default_factory=dict)                              # 迁移 / 补列：{表: {列: 定义}}（db.py 的 MIGRATIONS、_add_columns）
    extra_cols: dict = field(default_factory=dict)                              # 模块里 ALTER TABLE .. ADD COLUMN 补的列：{表: {列: 定义}}
    files: int = 0


def _module_name(src: Path, p: Path) -> str:
    rel = p.relative_to(src).with_suffix("").as_posix().replace("/", ".")
    return rel[:-9] if rel.endswith(".__init__") else rel


def scan(src: Path = SRC, units: Path | None = UNITS, known_tables: set[str] | None = None) -> Scan:
    """扫 src 下全部 .py。known_tables：写入语句里只认这些表名（登记表 + 本次扫到的建表语句），其余当作普通英文。"""
    out = Scan()
    owner, _ = load_units(units) if units and Path(units).exists() else ({}, set())
    trees: dict[str, ast.Module] = {}
    for dp, dirs, fs in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for f in sorted(fs):
            if f.endswith(".py"):
                p = Path(dp) / f
                mod = _module_name(src, p)
                trees[mod] = ast.parse(p.read_text(encoding="utf-8"))
                out.module_unit[mod] = owner.get(mod)
    out.files = len(trees)
    consts = {m: _module_assigns(t) for m, t in trees.items()}

    # 第一遍：建表语句（用来确定「已知表名」）
    sql_hits = []  # (mod, line, kind, tablename|None, verb, snippet) 暂存，第二遍再定
    for mod, tree in trees.items():
        parents = _parents(tree)
        skip = _docstring_ids(tree)
        for n in ast.walk(tree):
            if isinstance(n, ast.JoinedStr):
                text, holes = _fstring(n)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip and not isinstance(parents.get(id(n)), ast.JoinedStr) and not isinstance(parents.get(id(n)), ast.FormattedValue):
                text, holes = n.value, []
            else:
                continue
            if isinstance(n, ast.JoinedStr) and isinstance(parents.get(id(n)), ast.Expr):
                continue
            if not re.search(r"CREATE|INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER", text, re.I):
                continue
            if not holes and re.search(r"CREATE\s+(VIRTUAL\s+)?TABLE", text, re.I):
                out.ddl.append((mod, n.lineno, text))
            for m in P_CREATE.finditer(text):
                line = n.lineno + text[:m.start()].count("\n")
                if m.group(1) != "{§}":
                    out.creates[m.group(1).lower()].append((mod, line))
            sql_hits.append((mod, n, text, holes, parents))
    known = {t.lower() for t in (known_tables or ())} | set(out.creates) | {"kv"}

    for mod, n, text, holes, parents in sql_hits:
        for m in P_WRITE.finditer(text):
            line = n.lineno + text[:m.start()].count("\n")
            verb = _verb(m.group(1))
            name = m.group(2)
            if name == "{§}":
                if not P_DYN_CS.match(text, m.start()):
                    continue
                k = text[:m.start(2)].count("{§}")
                names = expand(holes[k], n, parents, consts[mod]) if k < len(holes) else None
                if names is None:
                    out.dynamic.append((mod, line, verb, " ".join(text[m.start():m.end() + 50].split())))
                    continue
                for t in names:
                    _write(out, t.lower(), mod, line, verb, known)
            else:
                _write(out, name.lower(), mod, line, verb, known)
        t = P_TAIL.search(text)
        if t:  # 语句在表名之前断开：表名在后面的拼接里
            line = n.lineno + text[:t.start()].count("\n")
            verb = _verb(t.group(1))
            par = parents.get(id(n))
            names = None
            if isinstance(par, ast.BinOp) and isinstance(par.op, ast.Add) and par.left is n:
                names = expand(par.right, par, parents, consts[mod])
            if names is None:
                out.dynamic.append((mod, line, verb, " ".join(text[-60:].split())))
            else:
                for t_ in names:
                    _write(out, t_.lower(), mod, line, verb, known)

    if "db" in consts and "MIGRATIONS" in consts["db"]:
        try:
            out.migrations = ast.literal_eval(consts["db"]["MIGRATIONS"])
        except ValueError:
            out.migrations = {}

    # 各模块自己用 ALTER TABLE .. ADD COLUMN 补的列（字面量语句，或 for 循环里拼 {列} {定义}）
    for mod, tree in trees.items():
        _alter_columns(out, mod, tree, consts.get(mod, {}))
        if mod == "store.db":
            _declared_columns(out, tree, consts[mod])

    # 私有改库：db._lock / db.conn
    for mod, tree in trees.items():
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and n.attr in ("_lock", "conn"):
                b = n.value
                bn = b.id if isinstance(b, ast.Name) else (b.attr if isinstance(b, ast.Attribute) else "")
                if bn == "db":
                    out.alters.append((mod, n.lineno, f"db.{n.attr}"))

    # 键值调用
    allc: dict[str, set[str]] = collections.defaultdict(set)
    for mod, d in consts.items():
        for k, v in d.items():
            if _const_str(v) is not None:
                allc[k].add(_const_str(v))
    for mod, tree in trees.items():
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call) or not n.args:
                continue
            name = n.func.attr if isinstance(n.func, ast.Attribute) else (n.func.id if isinstance(n.func, ast.Name) else "")
            if name not in KV_FUNCS:
                continue
            arg = n.args[1] if name in ("_kv", "_kv_set") and len(n.args) > 1 and mod in ("retention", "db_maint") else n.args[0]
            key = _resolve_key(mod, arg, consts, allc)
            op = "w" if any(w in name for w in KV_WRITE) else "r"
            expr = ast.unparse(arg)[:80]
            resolved = key is not None and key not in ("", "*") and not key.startswith("*")
            out.kv_calls.append({"key": key if resolved else None, "resolved": resolved, "op": op, "module": mod, "line": n.lineno, "expr": expr, "func": name})
    return out


P_ADD = re.compile(r"ALTER\s+TABLE\s+(\w+)\s+ADD\s+COLUMN\s+(\w+)\s+([^;]*)", re.I)
P_ADD_LOOP = re.compile(r"ALTER\s+TABLE\s+(\w+)\s+ADD\s+COLUMN\s*$", re.I)


def _pairs(it: ast.AST, consts: dict) -> list[tuple[str, str]] | None:
    """for 循环迭代的 (列, 定义) 对：字典字面量 .items()、元组 / 列表字面量、或指向它们的模块常量。"""
    if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) and it.func.attr == "items":
        it = it.func.value
    if isinstance(it, ast.Name):
        it = consts.get(it.id)
    try:
        v = ast.literal_eval(it) if it is not None else None
    except ValueError:
        return None
    if isinstance(v, dict):
        return [(str(k), str(x)) for k, x in v.items()]
    if isinstance(v, (tuple, list)) and all(isinstance(r, (tuple, list)) and len(r) == 2 for r in v):
        return [(str(k), str(x)) for k, x in v]
    return None


def _alter_columns(out: Scan, mod: str, tree: ast.Module, consts: dict) -> None:
    parents = {id(c): n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            m = P_ADD.search(n.value)
            if m:
                out.extra_cols.setdefault(m.group(1).lower(), {})[m.group(2).lower()] = m.group(3).strip()
        elif isinstance(n, ast.JoinedStr):
            lit = "".join(v.value for v in n.values[:1] if isinstance(v, ast.Constant))
            m = P_ADD_LOOP.search(lit)
            if not m:
                continue
            p = parents.get(id(n))
            while p is not None and not isinstance(p, ast.For):
                p = parents.get(id(p))
            pairs = _pairs(p.iter, consts) if p is not None else None
            if pairs:
                out.extra_cols.setdefault(m.group(1).lower(), {}).update({k.lower(): v for k, v in pairs})


def _declared_columns(out: Scan, tree: ast.Module, consts: dict) -> None:
    """逐项读 self._add_columns(conn, {...})，跳过 **推导式，保留同一字典里的显式补列。"""
    for n in ast.walk(tree):
        match n:
            case ast.Call(func=ast.Attribute(value=ast.Name(id="self"), attr="_add_columns"), args=[_, ast.Dict() as tables]):
                pass
            case _:
                continue
        for key, cols in zip(tables.keys, tables.values):
            table = _const_str(key)
            if not table or not isinstance(cols, ast.Dict):
                continue
            for name, value in zip(cols.keys, cols.values):
                col = _const_str(name)
                decl = _const_str(consts.get(value.id) if isinstance(value, ast.Name) else value)
                if col and decl:
                    out.migrations.setdefault(table.lower(), {})[col.lower()] = decl.strip()


def _write(out: Scan, table: str, mod: str, line: int, verb: str, known: set[str]) -> None:
    if table not in known:
        return
    if verb == "ALTER":
        out.alters.append((mod, line, "ALTER"))
    elif table == "kv":
        if mod not in INFRA:
            out.kv_sql.append((mod, line, verb))
    else:
        out.writes.append((table, mod, line, verb))


def _const_str(v: ast.AST | None) -> str | None:
    """字符串字面量；或 tables.kv_key("字面量")（登记过的完整键，data_controls 里单个键的常量这么写）。"""
    if isinstance(v, ast.Constant) and isinstance(v.value, str):
        return v.value
    if isinstance(v, ast.Call) and v.args and isinstance(v.args[0], ast.Constant) and isinstance(v.args[0].value, str):
        f = v.func
        if (isinstance(f, ast.Attribute) and f.attr == "kv_key") or (isinstance(f, ast.Name) and f.id == "kv_key"):
            return v.args[0].value
    return None


def _resolve_key(mod: str, e: ast.AST, consts: dict, allc: dict) -> str | None:
    """键的字面量；带变量的部分补 '*'（"feed.mention:*" 表示前缀）；整个解不出返回 None。"""
    if isinstance(e, ast.Constant) and isinstance(e.value, str):
        return e.value
    if isinstance(e, ast.Name):
        v = _const_str(consts[mod].get(e.id))
        if v is not None:
            return v
        if e.id.isupper() and len(allc.get(e.id, ())) == 1:
            return next(iter(allc[e.id]))
        return None
    if isinstance(e, ast.Attribute) and e.attr.isupper() and len(allc.get(e.attr, ())) == 1:
        return next(iter(allc[e.attr]))
    if isinstance(e, ast.JoinedStr):
        s = ""
        for v in e.values:
            if isinstance(v, ast.Constant):
                s += v.value
            else:
                r = _resolve_key(mod, v.value, consts, allc) if isinstance(v, ast.FormattedValue) else None
                if r is None:
                    return s + "*"
                s += r
        return s
    if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
        left = _resolve_key(mod, e.left, consts, allc)
        if left is None or left.endswith("*"):
            return left
        right = _resolve_key(mod, e.right, consts, allc)
        return left + (right if right is not None else "*")
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) and e.func.attr == "format":
        left = _resolve_key(mod, e.func.value, consts, allc)
        return (left.split("{")[0] + "*") if left else None
    return None


# ---------------------------------------------------------------- 判定

def unit_of(s: Scan, mod: str) -> str | None:
    return s.module_unit.get(mod)


def owner_pairs(s: Scan, T) -> dict[str, int]:
    """非属主写入：{"表|模块": 写入点数}。属主按登记表的单元；db 与待删清单里的表一样只看属主单元。"""
    regs = {**T.TABLES, **T.PENDING_DROP_TABLES}
    out: dict[str, int] = collections.Counter()
    for table, mod, line, verb in s.writes:
        reg = regs.get(table)
        if reg is None or mod in INFRA:
            continue
        if unit_of(s, mod) != reg.owner and mod != reg.module:
            out[f"{table}|{mod}"] += 1
    return dict(sorted(out.items()))


def dynamic_sites(s: Scan, T) -> dict[str, int]:
    """展开不出表名的写入点：{"模块": 个数}。GENERIC 里的模块和 db 不算。"""
    out: dict[str, int] = collections.Counter()
    for mod, line, verb, snip in s.dynamic:
        if mod not in INFRA and mod not in T.GENERIC:
            out[mod] += 1
    return dict(sorted(out.items()))


def create_problems(s: Scan, T) -> dict[str, list[str]]:
    """建表问题：{"表": ["原因:模块", ...]}。建在 db 或属主单元的模块里、且只有一处才算对。"""
    regs = {**T.TABLES, **T.PENDING_DROP_TABLES}
    out: dict[str, list[str]] = {}
    for table, places in sorted(s.creates.items()):
        reg = regs.get(table)
        bad = []
        mods = [m for m, _ in places]
        if len(mods) > 1:
            bad += [f"重复建表:{m}" for m in sorted(set(mods))]
        for m in mods:
            if m in INFRA:
                continue
            if reg is not None and reg.created_in == m:
                continue  # 登记表写明「建表在这个模块、属主知情」
            if reg is None or unit_of(s, m) != reg.owner:
                bad.append(f"建在别人家:{m}")
        if bad:
            out[table] = sorted(set(bad))
    return out


def private_alters(s: Scan, T) -> dict[str, int]:
    """ALTER TABLE / db._lock / db.conn 在 db 和 GENERIC 之外的使用点：{"模块|写法": 个数}。"""
    out: dict[str, int] = collections.Counter()
    for mod, line, kind in s.alters:
        if mod not in INFRA and mod not in T.GENERIC:
            out[f"{mod}|{kind}"] += 1
    return dict(sorted(out.items()))


# 对 kv 写的是备份包副本连接（不是 app.db，db.kv_* 用不上）的模块：不算直接写
KV_COPY_CONN: frozenset[str] = frozenset()


def kv_sql_sites(s: Scan, T) -> dict[str, int]:
    """直接对 kv 表写 SQL（不走 db.kv_*）：{"模块": 个数}。db 与 GENERIC 不算。"""
    out: dict[str, int] = collections.Counter()
    for mod, line, verb in s.kv_sql:
        if mod not in T.GENERIC and mod not in KV_COPY_CONN:
            out[mod] += 1
    return dict(sorted(out.items()))


def match_kv(T, key: str) -> tuple[str, object] | None:
    """key（或带 * 的前缀）落在哪个登记前缀下：取最长的。登记前缀比 key 还长（key 只是个更短的前缀）时不算命中。"""
    regs = {**T.KV, **T.PENDING_DROP_KV}
    best = None
    for p in regs:
        if key.startswith(p) and (best is None or len(p) > len(best)):
            best = p
    return (best, regs[best]) if best else None


def kv_problems(s: Scan, T) -> tuple[list[str], dict[str, int], dict[str, int]]:
    """(没登记的键, 跨单元写别人的键 {"前缀|模块": 个数}, 解析不出前缀的调用 {"模块|表达式": 个数})。"""
    unregistered: list[str] = []
    cross: dict[str, int] = collections.Counter()
    unresolved: dict[str, int] = collections.Counter()
    for c in s.kv_calls:
        mod = c["module"]
        if not c["resolved"]:
            if mod in INFRA:  # db.py 里 kv_set 调 kv_del 这类接口之间的转调
                continue
            unresolved[f"{mod}|{c['expr']}"] += 1
            continue
        key = c["key"].rstrip("*")
        hit = match_kv(T, key) if key else None
        if hit is None:
            unregistered.append(f"{c['key']}  ({mod}:{c['line']})")
            continue
        prefix, reg = hit
        if mod in INFRA or mod in T.GENERIC:
            continue
        u = unit_of(s, mod)
        if u == reg.owner or mod == reg.module:
            continue
        if c["op"] == "r" and mod in reg.readers:
            continue
        cross[f"{prefix}|{mod}|{'写' if c['op'] == 'w' else '读'}"] += 1
    return sorted(set(unregistered)), dict(sorted(cross.items())), dict(sorted(unresolved.items()))


# ---------------------------------------------------------------- 列（静态算：把全部建表语句和迁移 / 补列在内存库里执行一遍）

SUSPECT_WORDS = {"text", "content", "body", "payload", "summary", "result", "title", "note", "prompt", "args", "data", "quote", "reason", "facts",
                 "output", "error", "steps", "command", "subject"}
NOT_TEXT_TAIL = {"id", "hash", "key", "at", "source", "emoji", "count", "code"}  # code：reason_code 这类枚举词  # 名字以这些结尾的是编号 / 哈希 / 来源标签，不是原文


def is_suspect(col: str) -> bool:
    """列名像存原文：某个词在可疑词表里（text、content、body、payload、summary、result、title、note、prompt、args、data、quote、reason、facts、output、error、
    steps、command、subject），或以 _json 结尾；以 id / hash / key / source 等结尾的不算。这是对列名的匹配，不是理解自然语言。"""
    parts = col.lower().split("_")
    if parts[-1] == "json":
        return True
    return parts[-1] not in NOT_TEXT_TAIL and any(w in SUSPECT_WORDS for w in parts)


def static_columns(s: Scan) -> dict[str, dict[str, str]]:
    """{表: {列: 声明的类型}}。不含 FTS 影子表和 sqlite 内部表；FTS 虚表只含它声明的列。"""
    import sqlite3

    c = sqlite3.connect(":memory:")
    for mod, line, text in sorted(s.ddl, key=lambda x: (x[0] != "db", x[0], x[1])):
        try:
            c.executescript(text)
        except sqlite3.Error:
            pass  # 依赖别的表 / 不完整的片段：跳过，下一条会补上
    for table, cols in (s.migrations or {}).items():
        for col, ddl in cols.items():
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            except sqlite3.Error:
                pass
    for table, cols in (s.extra_cols or {}).items():
        for col, ddl in cols.items():
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            except sqlite3.Error:
                pass
    rows = c.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall()
    fts = {n for n, sql in rows if "VIRTUAL TABLE" in (sql or "").upper()}
    out = {}
    for n, _ in rows:
        if n.startswith("sqlite_") or any(n.startswith(f + "_") for f in fts):
            continue
        out[n] = {r[1]: (r[2] or "").upper() for r in c.execute(f'PRAGMA table_info("{n}")')}
    c.close()
    return dict(sorted(out.items()))


def suspect_cols(cols: dict[str, dict[str, str]], T) -> dict[str, list[str]]:
    """TEXT 列、列名像存原文、又不在登记的 text_cols 里：{表: [列]}。登记的 why 非空的表不算。"""
    regs = T.all_tables()
    out = {}
    for t, cs in cols.items():
        r = regs.get(t)
        if r is not None and r.why:
            continue
        bad = [c for c, ty in cs.items() if ty.startswith("TEXT") and is_suspect(c) and (r is None or c not in r.text_cols)]
        if bad:
            out[t] = bad
    return out


def write_columns(s: Scan, T, base: Path = BASELINES) -> list[str]:
    """写 table_columns.json（列不是棘轮：新增列要人看过再写）。新增的可疑 TEXT 列必须先进登记的 text_cols 或写 why，否则拒绝。
    返回拒绝原因（非空 = 没写）。"""
    p = base / COLUMNS_FILE
    old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    cols = static_columns(s)
    sus = suspect_cols(cols, T)
    reviewed = {t: list(v) for t, v in (old or {}).get("reviewed", {}).items()} if old else {t: list(v) for t, v in sus.items()}
    problems = []
    for t, bad in sus.items():
        for c in bad:
            if c not in reviewed.get(t, []):
                problems.append(f"{t}.{c}：TEXT 列、名字像原文，不在 text_cols 里；先登记 text_cols（或在 why 写原因）再写基线")
    if problems:
        return problems
    base.mkdir(parents=True, exist_ok=True)
    p.write_text(dump({"tables": cols, "reviewed": {t: sorted(v) for t, v in sorted(reviewed.items())}}), encoding="utf-8")
    return []


# ---------------------------------------------------------------- 基线

COLUMNS_FILE = "table_columns.json"
FILES = {
    "owner": "table_owner_violations.json",
    "kv_unresolved": "kv_unresolved.json",
    "kv_owner": "kv_owner_violations.json",
}


def current(s: Scan, T) -> dict[str, dict]:
    """当前实扫算出的各份基线内容。"""
    unreg, cross, unres = kv_problems(s, T)
    pairs = owner_pairs(s, T)
    return {
        "owner": {
            "pairs": pairs,
            "dynamic": dynamic_sites(s, T),
            "create": create_problems(s, T),
            "private_alter": private_alters(s, T),
        },
        "kv_unresolved": {"unresolved": unres, "kv_sql": kv_sql_sites(s, T)},
        "kv_owner": {"cross_unit": cross},
    }


def _grow(new, old, path="") -> list[str]:
    """new 里有哪些地方比 old 多（新条目，或数字变大，或列表里多了项）。"""
    bad = []
    if isinstance(new, dict):
        for k, v in new.items():
            if k not in (old or {}):
                bad.append(f"{path}{k}（基线里没有）")
            else:
                bad += _grow(v, old[k], f"{path}{k}/")
    elif isinstance(new, list):
        for x in new:
            if x not in (old or []):
                bad.append(f"{path}{x}（基线里没有）")
    elif isinstance(new, (int, float)) and isinstance(old, (int, float)) and new > old:
        bad.append(f"{path[:-1]}：{old} → {new}")
    return bad


def dump(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def write_baseline(s: Scan, T, base: Path = BASELINES) -> list[str]:
    """写基线；返回拒绝原因（非空 = 没写）。基线只许变小：已有文件时，当前实扫里出现基线没有的项或数字变大就拒绝。"""
    cur = current(s, T)
    base.mkdir(parents=True, exist_ok=True)
    problems = []
    for key, name in FILES.items():
        p = base / name
        if p.exists():
            problems += [f"{name}: {x}" for x in _grow(cur[key], json.loads(p.read_text(encoding="utf-8")))]
    if problems:
        return problems
    for key, name in FILES.items():
        (base / name).write_text(dump(cur[key]), encoding="utf-8")
    return []


def registry_problems(s: Scan, T) -> list[str]:
    """登记表和源码对不上：建表语句建了没登记的表；键值调用的键没落在任何登记前缀下。"""
    out = [f"表 {t} 在源码里建了却没登记（pam/store/tables.py 的 TABLES）" for t in sorted(set(s.creates) - set(T.all_tables()))]
    out += [f"键 {k} 没登记（pam/store/tables.py 的 KV）" for k in kv_problems(s, T)[0]]
    return out


def check(s: Scan, T, base: Path = BASELINES) -> list[str]:
    """对照登记表与基线：没登记的表 / 键，新增的、或基线里有而代码里已经没有的，都算问题（后者要求同步把基线删小）。"""
    cur = current(s, T)
    problems = registry_problems(s, T)
    for key, name in FILES.items():
        p = base / name
        if not p.exists():
            problems.append(f"{name} 不存在：先跑 --write-baseline")
            continue
        old = json.loads(p.read_text(encoding="utf-8"))
        problems += [f"{name}: 新增 {x}" for x in _grow(cur[key], old)]
        problems += [f"{name}: 已消失（请 --write-baseline 删掉）{x}" for x in _gone(cur[key], old)]
    return problems


def _gone(new: dict, old: dict, path="") -> list[str]:
    out = []
    for k, v in old.items():
        if isinstance(v, dict):
            out += _gone(new.get(k, {}) if isinstance(new, dict) else {}, v, f"{path}{k}/")
        elif k not in new:
            out.append(f"{path}{k}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, default=SRC)
    ap.add_argument("--units", type=Path, default=UNITS)
    ap.add_argument("--tables", type=Path, default=TABLES_PY)
    ap.add_argument("--baselines", type=Path, default=BASELINES)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write-baseline", action="store_true")
    ap.add_argument("--write-columns", action="store_true", help="重写 table_columns.json（列不是棘轮，新增列要人看过）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    T = load_tables(a.tables)
    s = scan(a.src, a.units, set(T.TABLES) | set(T.PENDING_DROP_TABLES))
    cur = current(s, T)
    if a.json:
        print(dump(cur))
        return 0
    if a.write_baseline:
        bad = write_baseline(s, T, a.baselines)
        if bad:
            print("基线只许变小，拒绝写入：", *bad, sep="\n  ")
            return 1
        print(f"已写 {a.baselines}")
    if a.write_columns:
        bad = write_columns(s, T, a.baselines)
        if bad:
            print("拒绝写入列基线：", *bad, sep="\n  ")
            return 1
        print(f"已写 {a.baselines / COLUMNS_FILE}")
    if a.check:
        bad = check(s, T, a.baselines)
        if bad:
            print("表与键的属主检查未通过：", *bad, sep="\n  ")
            return 1
        print("表与键的属主检查通过")
    o = cur["owner"]
    sites = sum(o["pairs"].values())
    print(f"扫了 {s.files} 个文件；登记表 {len(T.TABLES)} 张（待删 {len(T.PENDING_DROP_TABLES)}）、键值前缀 {len(T.KV)} 个（待删 {len(T.PENDING_DROP_KV)}）")
    print(f"非属主写入：{len(o['pairs'])} 个「表×模块」对，{sites} 处写入点，涉及 {len({k.split('|')[1] for k in o['pairs']})} 个模块")
    print(f"展开不出表名的写入点（GENERIC 之外）：{sum(o['dynamic'].values())} 处 {o['dynamic']}")
    print(f"建表问题：{len(o['create'])} 张 {o['create']}")
    print(f"私有改库（ALTER / db._lock / db.conn，GENERIC 之外）：{sum(o['private_alter'].values())} 处")
    print(f"直接对 kv 写 SQL（db 与 GENERIC 之外）：{sum(cur['kv_unresolved']['kv_sql'].values())} 处 {cur['kv_unresolved']['kv_sql']}")
    print(f"解析不出前缀的键值调用：{sum(cur['kv_unresolved']['unresolved'].values())} 处")
    print(f"跨单元写读别人的键：{sum(cur['kv_owner']['cross_unit'].values())} 处")
    unreg, _, _ = kv_problems(s, T)
    if unreg:
        print(f"没登记的键 {len(unreg)} 个：", *unreg, sep="\n  ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
