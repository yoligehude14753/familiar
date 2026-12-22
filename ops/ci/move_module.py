#!/usr/bin/env python3
"""搬家引擎：把 core/src/pam 下的模块搬进目标包，并把全仓对旧路径的引用改成新路径。确定性、幂等、可在任意最新 tip 上重跑。

两个入口（同一个引擎）：
  move_module.py <旧模块> <新模块> [<旧> <新> ...]   临时搬几个模块（模块名相对 pam，带不带 "pam." 前缀都行）
  move_all.py                                       按 ops/ci/move_map/*.toml 里的完整映射表一键重算（常用，见 ops/ci/README.md）

默认模式（不留垫片）：git mv 旧文件到新位置，并改写全仓引用：
  - Python import（ast 定位，绝对 / 相对都改，改完仍写成相对形式并按新深度重算层数；from pam import x 会拆成两句）；
  - 字符串形式的模块路径，只认确定的调用：monkeypatch.setattr / patch / import_module / importorskip / patch.multiple 的第一个参数、sys.modules["pam.x"]；
    以及 "-m", "pam.x" 这种命令行列表、字符串里的 from pam.x import / -m pam.x；
  - 写死的文件路径 pam/x.py（脚本、文档、登记表、白名单，含 proto/events.json，其中 files 列表重新排序）；
  - 按「相对 pam 的文件名」登记的表（cards.py、REGISTRY.toml 的 used_by、各测试里的白名单）：ops/ci/move_map/_common.toml 的 bare_files 里列的文件；
  - core/UNITS.toml（模块登记、新包登记）；
  - logging.getLogger(__name__) 在被搬文件里自动写成原来的名字，日志名不变；
  - ops/ci/m_entrypoints.txt 里 `-m` 入口的状态；
  - `-m` 入口模块在注释、文档、JS 字符串里的 `pam.<名>` 写法（前面是「# 由 」的除外：那是 deploy_config 写进用户 config.toml 的标记行，识别旧文件要用）。
--shim 模式（任务书 X13 原方案，过渡用）：只改被搬文件自己的 import，旧位置写两行垫片并记进 ops/ci/shims.txt，其它文件不动；
  垫片不能让 `python -m pam.旧名` 继续工作，所以 `-m` 入口模块（m_entrypoints.txt 里的、或有 __main__ 入口段的）带 --shim 会被拒绝。

拒绝搬的情况（在写任何文件之前检查，命中就整体退出、不留半截改动）：
  - 文件里用 __file__ 拼路径（Path(__file__)、os.path.dirname(__file__) 等）或 resources.files(__package__)：先改成 pam.respath 的函数；
  - 目标路径已经有别的文件；
  - 两个旧模块映射到同一个新模块；
  - plain `import pam.旧名`（没有 as）且文件别处还写着 pam.旧名：搬了以后那些写法会断，要人工改成 from / as（只为触发导入、别处没用到的直接改成新路径）；
  - 被改写的文件改完 compile() 不过。

幂等：已经搬完的条目跳过搬文件，但仍扫全仓把残留的旧引用改掉（别的分支带进来的旧 import 也会被改）；再跑一遍应当零改动（--check 退出码 0）。
  --reverse：把映射表反过来用（新→旧），相当于「撤销搬家」，用来在旧布局上合并分支（见 ops/ci/README.md）。

在新 tip 上重跑（不手解冲突）：
  1. git fetch；在最新 tip 上建分支（或在已有分支上 merge 最新 tip，不 rebase、不 force-push）；
  2. python3 ops/ci/move_all.py --apply      # 按映射表重算，输出是 tip 内容的纯函数
  3. python3 ops/ci/move_all.py --check      # 必须退出码 0（零改动）
  4. git add -A && git commit
  搬家分支和 tip 冲突时：不要手解，在分支上 `git merge -s ours --no-commit <tip>`，把工作区换成 tip 的内容
  （git rm -rfq . && git checkout <tip> -- .），再走第 2～4 步。完整说明和命令见 ops/ci/README.md「搬家：在新 tip 上重跑」。
"""
from __future__ import annotations

import argparse
import ast
import io
import tokenize
import fnmatch
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PKG = "pam"
SRC_REL = "core/src/pam"
UNITS_REL = "core/UNITS.toml"
SHIMS_REL = "ops/ci/shims.txt"
ENTRY_REL = "ops/ci/m_entrypoints.txt"
SHIM_BODY = '# 垫片，X17 删\nimport importlib, sys\nsys.modules[__name__] = importlib.import_module("pam.{new}")\n'
SKIP_DIRS = {".git", "node_modules", ".venv", "build", "__pycache__", ".pytest_cache", "dist", ".gradle", ".idea"}
PY_CALLS = {"patch", "setattr", "delattr", "import_module", "__import__", "importorskip", "multiple", "module_file"}
STRUCT_EXT = (".json", ".toml", ".txt", ".cfg", ".ini", ".yml", ".yaml")


# ---------------------------------------------------------------- 配置
@dataclass
class Config:
    root: Path = REPO
    mapping: dict[str, str] = field(default_factory=dict)       # 旧模块 → 新模块（相对 pam，点分）
    shim: bool = False
    bare_files: list[str] = field(default_factory=list)         # 按相对 pam 的文件名登记旧位置的表
    bare_ignore: list[str] = field(default_factory=list)        # "文件" 或 "文件:token"：疑似引用但确认不是
    name_tables: list[str] = field(default_factory=list)        # 用 importlib 按「相对 pam 的模块名」装载的表（如 rpc.py 的 DOMAINS）：("名", 开头的元组里的名字也要跟着改
    exclude: list[str] = field(default_factory=list)            # 不碰的路径（glob 或目录前缀）
    json_sorted: list[str] = field(default_factory=list)        # files 列表要重新排序的 json（一行一个对象）
    name_lists: list[str] = field(default_factory=list)         # "文件:变量名"（路径写法，可带 /）或 "文件:变量名:dots"（点号模块名）：该变量是列表字面量，里面放着相对 pam 的模块名
    patches: list[dict] = field(default_factory=list)           # 工具认不出的写法：{file, old, new, unit}，字面替换，unit 是映射表名（空 = 总是）
    units: list[str] = field(default_factory=list)              # 本次载入的映射表名
    reverse: bool = False
    mark_entrypoints: bool = True

    @property
    def src(self) -> Path:
        return self.root / SRC_REL


@dataclass
class Plan:
    moves: list[tuple[str, str]] = field(default_factory=list)   # (旧相对路径, 新相对路径)
    writes: dict[str, str] = field(default_factory=dict)         # 最终路径 → 新内容
    deletes: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    regen_il: bool = False

    def bump(self, key: str, n: int = 1) -> None:
        self.stats[key] = self.stats.get(key, 0) + n

    @property
    def empty(self) -> bool:
        return not (self.moves or self.writes or self.deletes or self.regen_il)


# ---------------------------------------------------------------- 文件枚举与读写
def list_files(root: Path) -> list[str]:
    if (root / ".git").exists():
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, check=True).stdout.decode("utf-8", "surrogateescape")
        return sorted(p for p in out.split("\0") if p and (root / p).is_file())
    found = []
    for dp, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        found += [str((Path(dp) / f).relative_to(root).as_posix()) for f in sorted(files)]
    return found


def read_text(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def excluded(cfg: Config, rel: str) -> bool:
    for pat in cfg.exclude:
        if rel == pat or rel.startswith(pat.rstrip("/") + "/") or fnmatch.fnmatch(rel, pat):
            return True
    return False


# ---------------------------------------------------------------- 模块名与路径
def mod_path(mod: str) -> str:
    return f"{SRC_REL}/{mod.replace('.', '/')}.py"


def rel_path(mod: str) -> str:
    return f"{mod.replace('.', '/')}.py"


def module_of(rel: str) -> tuple[str, bool] | None:
    """core/src/pam/xx/yy.py → ("xx.yy", False)；包的 __init__.py → ("xx", True)；pam/__init__.py → ("", True)；不在 pam 下 → None。"""
    if not rel.startswith(SRC_REL + "/") or not rel.endswith(".py"):
        return None
    parts = rel[len(SRC_REL) + 1:-3].split("/")
    if parts[-1] == "__init__":
        return ".".join(parts[:-1]), True
    return ".".join(parts), False


def resolve_from(cur: str, is_pkg: bool, level: int, module: str | None) -> str:
    """ImportFrom 解析成相对 pam 的绝对模块名（"" = pam 本身）。"""
    if level == 0:
        name = module or ""
        if name == PKG:
            return ""
        return name[len(PKG) + 1:] if name.startswith(PKG + ".") else "\0" + name     # \0 开头 = 不在 pam 里
    base = cur.split(".") if cur else []
    base = base if is_pkg else base[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join(base + ([module] if module else []))


def render_spec(importer_pkg: list[str], target: str, relative: bool) -> str:
    if not relative:
        return PKG + ("." + target if target else "")
    t = target.split(".") if target else []
    c = 0
    while c < len(importer_pkg) and c < len(t) and importer_pkg[c] == t[c]:
        c += 1
    return "." * (len(importer_pkg) - c + 1) + ".".join(t[c:])


def is_shim_text(text: str) -> bool:
    code = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    return len(code) == 2 and code[0].strip() == "import importlib, sys" and code[1].startswith("sys.modules[__name__] = importlib.import_module(")


# ---------------------------------------------------------------- Python：import 与字符串
@dataclass
class Edit:
    start: int
    end: int
    text: str


def line_starts(data: bytes) -> list[int]:
    starts, pos = [0], 0
    for ln in data.split(b"\n")[:-1]:
        pos += len(ln) + 1
        starts.append(pos)
    return starts


def span(starts: list[int], node) -> tuple[int, int]:
    return starts[node.lineno - 1] + node.col_offset, starts[node.end_lineno - 1] + node.end_col_offset


def apply_edits(data: bytes, edits: list[Edit]) -> bytes:
    out, last = bytearray(), 0
    for e in sorted(edits, key=lambda e: e.start):
        if e.start < last:
            continue                               # 重叠（同一处被两条规则命中）：先到先得
        out += data[last:e.start] + e.text.encode("utf-8")
        last = e.end
    return bytes(out + data[last:])


def merge_same_module(text: str, specs: set[str]) -> str:
    """搬家后顶层出现多条 from <同一新位置> import 时并成一条（并进最先出现的那条），不让行数因搬家变多；只合本次改过的模块位置、单行无注释的语句。"""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return text
    lines = text.split("\n")
    seen: dict[tuple[int, str], ast.ImportFrom] = {}
    drop: set[int] = set()
    repl: dict[int, str] = {}
    for n in tree.body:
        if not isinstance(n, ast.ImportFrom) or n.module is None and n.level == 0 or n.lineno != n.end_lineno:
            continue
        spec = "." * n.level + (n.module or "")
        line = lines[n.lineno - 1]
        if spec not in specs or "#" in line or "(" in line or any(a.name == "*" for a in n.names) or not line.startswith("from "):
            continue
        key = (n.level, n.module or "")
        first = seen.get(key)
        if first is None:
            seen[key] = n
            continue
        have = repl.get(first.lineno - 1) or lines[first.lineno - 1]
        extra = [f"{a.name} as {a.asname}" if a.asname else a.name for a in n.names]
        names = [x.strip() for x in have.split(" import ", 1)[1].split(",")]
        repl[first.lineno - 1] = have.split(" import ", 1)[0] + " import " + ", ".join(names + [x for x in extra if x not in names])
        drop.add(n.lineno - 1)
    if not drop:
        return text
    return "\n".join(repl.get(i, l) for i, l in enumerate(lines) if i not in drop)


def dotted_prefix(name: str, M: dict[str, str]) -> tuple[str, str] | None:
    """pam.a.b.c 里最长的、在映射表里的模块前缀 → (旧, 新)。name 不含 "pam." 前缀。"""
    parts = name.split(".")
    for k in range(len(parts), 0, -1):
        cand = ".".join(parts[:k])
        if cand in M:
            return cand, M[cand]
    return None


class PyRewriter:
    def __init__(self, cfg: Config, plan: Plan, M: dict[str, str], entries: frozenset[str] = frozenset()):
        self.cfg, self.plan, self.M = cfg, plan, M
        self.rules = Rules(M, entries)
        self.touched: set[str] = set()

    # ---- 一个文件
    def rewrite(self, rel: str, text: str, cur: tuple[str, bool] | None, fut: str | None, moving_from: str | None) -> str:
        """cur = 文件现在的 (模块名, 是否包)，fut = 搬完以后的模块名；moving_from = 这次要搬走时的旧模块名。"""
        data = text.encode("utf-8")
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as e:
            self.plan.warnings.append(f"{rel}: 语法错误，跳过（{e.msg} 第 {e.lineno} 行）")
            return text
        starts = line_starts(data)
        edits: list[Edit] = []
        self.touched = set()
        in_fstring = {id(c) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for c in ast.walk(n) if isinstance(c, ast.Constant)}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self._from(rel, data, starts, node, cur, fut, edits)
            elif isinstance(node, ast.Import):
                self._import(rel, data, starts, node, edits)
            elif isinstance(node, ast.Call):
                self._call(data, starts, node, edits, moving_from)
            elif isinstance(node, ast.Subscript):
                self._modules_key(data, starts, node, edits)
            elif isinstance(node, (ast.List, ast.Tuple)):
                self._dash_m(data, starts, node, edits)
            elif isinstance(node, ast.Assign) and isinstance(node.value, (ast.List, ast.Tuple)) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) and {f"{rel}:{node.targets[0].id}", f"{rel}:{node.targets[0].id}:dots"} & set(self.cfg.name_lists):
                self._name_list(data, starts, node.value, edits, dots=f"{rel}:{node.targets[0].id}:dots" in self.cfg.name_lists)
            elif isinstance(node, ast.For) and isinstance(node.iter, (ast.List, ast.Tuple)):
                for el in node.iter.elts:
                    if isinstance(el, ast.Constant) and isinstance(el.value, str) and el.value.startswith(PKG + "."):
                        self._str_edit(data, starts, el, edits, self._swap_prefix)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in in_fstring:
                self._text_const(data, starts, node, edits)
        self._file_nav(data, starts, tree, cur, edits)
        if self.rules.entry and "pam." in text:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT and "pam." in tok.string:
                    new = text_rules(tok.string, self.rules, strict_py=True)
                    if new != tok.string:
                        s0 = starts[tok.start[0] - 1] + len(text.splitlines(True)[tok.start[0] - 1][: tok.start[1]].encode("utf-8"))
                        edits.append(Edit(s0, s0 + len(tok.string.encode("utf-8")), new))
                        self.plan.bump("strings")
        out = apply_edits(data, edits).decode("utf-8")
        self.plan.bump("py_edits", len(edits))
        return merge_same_module(out, self.touched) if self.touched and rel.startswith(SRC_REL + "/") else out

    # ---- 用被搬模块的 __file__ 找目录：搬进子包后目录深度变了，换成按旧位置算的 pkg_file(...)，.parent 仍是原来的目录
    def _file_nav(self, data, starts, tree, cur, edits):
        alias: dict[str, str] = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                base = resolve_from(cur[0], cur[1], n.level, n.module) if cur else resolve_from("", False, n.level, n.module) if not n.level else "\0"
                if base.startswith("\0"):
                    continue
                for a in n.names:
                    full = f"{base}.{a.name}" if base else a.name
                    if full in self.M and "." not in full:
                        alias[a.asname or a.name] = full
            elif isinstance(n, ast.Import):
                for a in n.names:
                    full = a.name[len(PKG) + 1:] if a.name.startswith(PKG + ".") else ""
                    if a.asname and full in self.M and "." not in full:
                        alias[a.asname] = full
        if not alias:
            return

        def target(call):
            if not (isinstance(call, ast.Call) and len(call.args) == 1):
                return None
            f = call.func
            if isinstance(f, ast.Attribute) and f.attr == "resolve" and isinstance(f.value, ast.Call):
                return target(f.value)
            fname = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            a0 = call.args[0]
            if fname == "Path" and isinstance(a0, ast.Attribute) and a0.attr == "__file__" and isinstance(a0.value, ast.Name) and a0.value.id in alias:
                return a0
            return None
        hits = []
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and n.attr in ("parent", "parents", "with_name"):
                v = n.value
                a0 = target(v)
                if a0 is not None and alias[a0.value.id].count(".") == 0:
                    hits.append(a0)
        if not hits:
            return
        done = set()
        for a0 in hits:
            if id(a0) in done:
                continue
            done.add(id(a0))
            sp, ep = span(starts, a0)
            edits.append(Edit(sp, ep, f'pkg_file("{alias[a0.value.id]}")'))
            self.plan.bump("strings")
        if not any(isinstance(n, ast.ImportFrom) and n.module == "pam.respath" and any(a.name == "pkg_file" for a in n.names) for n in ast.walk(tree)):
            imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
            anchor = next((n for n in imports if not (isinstance(n, ast.ImportFrom) and n.module == "__future__")), None)
            if anchor is None:
                self.plan.problems.append("找不到可以插入 pkg_file 导入的位置")
                return
            edits.insert(0, Edit(starts[anchor.lineno - 1], starts[anchor.lineno - 1], "from pam.respath import pkg_file\n"))

    # ---- import 语句
    def _from(self, rel, data, starts, node: ast.ImportFrom, cur, fut, edits):
        if cur is None and node.level:
            return                                         # pam 外的文件没有相对 import 的解析基准
        cur_mod, is_pkg = cur if cur else ("", False)
        mod_abs = resolve_from(cur_mod, is_pkg, node.level, node.module)
        if mod_abs.startswith("\0"):
            return
        fut_mod = fut if fut is not None else cur_mod
        fut_pkg = fut_mod.split(".") if is_pkg else fut_mod.split(".")[:-1]
        fut_pkg = [p for p in fut_pkg if p]
        groups: list[tuple[str, list[tuple[str, str | None]]]] = []   # (目标模块, [(名, as)])
        changed = False
        for a in node.names:
            full = f"{mod_abs}.{a.name}" if mod_abs else a.name
            if a.name != "*" and full in self.M:
                tm_new = self.M[full]
                head, _, leaf = tm_new.rpartition(".")
                name, asname = leaf, a.asname
                if leaf != a.name:
                    asname = a.asname or a.name
                target = head
                changed = True
            else:
                target, name, asname = self.M.get(mod_abs, mod_abs), a.name, a.asname
                if target != mod_abs:
                    changed = True
            hit = next((g for g in groups if g[0] == target), None)
            if hit:
                hit[1].append((name, asname))
            else:
                groups.append((target, [(name, asname)]))
        relative = node.level > 0
        if not changed and not (relative and fut_pkg != (cur_mod.split(".") if is_pkg else cur_mod.split(".")[:-1])):
            return
        s, e = span(starts, node)
        seg = data[s:e].decode("utf-8")
        new_specs = [render_spec(fut_pkg, g[0], relative) for g in groups]
        old_spec = "." * node.level + (node.module or "")
        self.touched.update(new_specs)
        same_names = len(groups) == 1 and [(a.name, a.asname) for a in node.names] == groups[0][1]
        if same_names:
            if new_specs[0] == old_spec:
                return
            m = re.match(r"(from\s+)(\S+)(\s+import\b)", seg)
            if not m:
                self.plan.problems.append(f"{rel}:{node.lineno} 认不出 from 语句的模块部分：{seg[:60]!r}")
                return
            edits.append(Edit(s + len(m.group(1).encode()), s + len((m.group(1) + m.group(2)).encode()), new_specs[0]))
            self.plan.bump("imports")
            return
        if "#" in seg:
            self.plan.problems.append(f"{rel}:{node.lineno} import 语句里带注释，工具不重排，请人工处理：{seg[:60]!r}")
            return
        indent = " " * node.col_offset
        lines = []
        for spec, (_, names) in zip(new_specs, groups):
            lines.append(f"from {spec} import " + ", ".join(n + (f" as {a}" if a else "") for n, a in names))
        absorb = 0
        if node.col_offset and rel.startswith(SRC_REL + "/"):
            tail, grow = data[e:], len(lines) - (seg.count("\n") + 1)
            while absorb < grow and tail[:absorb + 2] == b"\n" * (absorb + 2):
                absorb += 1
        edits.append(Edit(s, e + absorb, ("\n" + indent).join(lines)))
        self.plan.bump("imports")

    def _import(self, rel, data, starts, node: ast.Import, edits):
        s, e = span(starts, node)
        seg = data[s:e].decode("utf-8")
        new = seg
        for a in node.names:
            if not a.name.startswith(PKG + "."):
                continue
            hit = dotted_prefix(a.name[len(PKG) + 1:], self.M)
            if not hit or hit[0] != a.name[len(PKG) + 1:]:
                continue
            if not a.asname:
                rest = (data[:s] + data[e:]).decode("utf-8")
                if re.search(r"(?<![\w.])" + re.escape(a.name) + r"(?![\w])", rest):
                    self.plan.problems.append(f"{rel}:{node.lineno} `import {a.name}` 没有 as，搬了以后 {a.name}.xxx 会断：改成 from … import 或加 as 再搬")
                    continue
            new = re.sub(r"(?<![\w.])" + re.escape(a.name) + r"(?![\w])", f"{PKG}.{hit[1]}", new)
        if new != seg:
            edits.append(Edit(s, e, new))
            self.plan.bump("imports")

    def _name_list(self, data, starts, node, edits, dots: bool = False):
        """dots=True：列表里写的是点号模块名（importlib 用），原样保持点号；默认是路径写法（可带 /）。"""
        for el in node.elts:
            if isinstance(el, ast.Constant) and isinstance(el.value, str) and el.value.replace("/", ".") in self.M:
                s_, e_ = span(starts, el)
                q = data[s_:s_ + 1].decode()
                new = self.M[el.value.replace("/", ".")]
                edits.append(Edit(s_, e_, q + (new if dots else new.replace(".", "/")) + q))
                self.plan.bump("strings")

    # ---- 字符串
    def _swap_prefix(self, seg: str) -> str:
        """字符串字面量源码片段里，开头的 pam.旧模块 换成 pam.新模块。"""
        m = re.search(r"pam\.([A-Za-z0-9_.]+)", seg)
        if not m or seg[:m.start()].strip("rRbBuUfF'\"") != "":
            return seg
        hit = dotted_prefix(m.group(1), self.M)
        if not hit:
            return seg
        return seg[:m.start()] + f"{PKG}.{hit[1]}" + m.group(1)[len(hit[0]):] + seg[m.end():]

    def _str_edit(self, data, starts, node, edits, fn):
        s, e = span(starts, node)
        seg = data[s:e].decode("utf-8")
        new = fn(seg)
        if new != seg:
            edits.append(Edit(s, e, new))
            self.plan.bump("strings")

    def _call(self, data, starts, node: ast.Call, edits, moving_from):
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        if name in PY_CALLS and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str) \
                and node.args[0].value.startswith(PKG + "."):
            self._str_edit(data, starts, node.args[0], edits, self._swap_prefix)
        if name == "getLogger" and moving_from and len(node.args) == 1 and isinstance(node.args[0], ast.Name) and node.args[0].id == "__name__":
            s, e = span(starts, node.args[0])
            edits.append(Edit(s, e, f'"{PKG}.{moving_from}"'))
            self.plan.bump("loggers")

    def _modules_key(self, data, starts, node: ast.Subscript, edits):
        v = node.value
        if isinstance(v, ast.Attribute) and v.attr == "modules" and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str) \
                and node.slice.value.startswith(PKG + "."):
            self._str_edit(data, starts, node.slice, edits, self._swap_prefix)

    def _dash_m(self, data, starts, node, edits):
        el = node.elts
        for i in range(len(el) - 1):
            a, b = el[i], el[i + 1]
            if isinstance(a, ast.Constant) and a.value == "-m" and isinstance(b, ast.Constant) and isinstance(b.value, str) and b.value.startswith(PKG + "."):
                self._str_edit(data, starts, b, edits, self._swap_prefix)

    def _text_const(self, data, starts, node, edits):
        if "pam" not in node.value:
            return
        self._str_edit(data, starts, node, edits, lambda seg: text_rules(seg, self.rules, strict_py=True))


# ---------------------------------------------------------------- 文本规则
def _alt(names) -> str:
    return "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))


class Rules:
    def __init__(self, M: dict[str, str], entries: frozenset[str] = frozenset()):
        self.M = M
        self.entry = re.compile(r"(?<![A-Za-z0-9_.])pam\.(" + _alt(entries) + r")(?![A-Za-z0-9_])") if entries else None
        a_dot = _alt(M)
        a_path = _alt(rel_path(k) for k in M)
        self.path = re.compile(r"(?<![A-Za-z0-9_])pam/(" + a_path + r")(?![A-Za-z0-9_])") if M else None
        self.dash_m = re.compile(r"(-m[\"',\s]+)pam\.(" + a_dot + r")(?![A-Za-z0-9_])") if M else None
        self.from_imp = re.compile(r"\b(from|import)(\s+)pam\.(" + a_dot + r")(?![A-Za-z0-9_])") if M else None
        self.colon = re.compile(r"(?<![A-Za-z0-9_.])pam\.(" + a_dot + r"):") if M else None
        self.hook = re.compile(r"(?<=[\"'])pam\.(" + a_dot + r"):") if M else None
        self.bare = re.compile(r"(?<![A-Za-z0-9_.-])(?<!pam/)(" + a_path + r")(?=[\"']|::)") if M else None


def _bare(text: str, r: Rules) -> str:
    M = r.M

    def one(m):
        before = text[m.start() - 1] if m.start() else ""
        mod = m.group(1)[:-3].replace("/", ".")
        if before not in "\"'/ (" or _at_new_location(text, m.start(), mod, M):
            return m.group(0)
        if before == "/" and m.start() > 1 and (text[m.start() - 2].isalnum() or text[m.start() - 2] == "_"):
            return m.group(0)
        return rel_path(M[mod])
    return r.bare.sub(one, text)


def text_rules(text: str, r: Rules, strict_py: bool = False, structured: bool = False, bare: bool = False) -> str:
    """文本上的确定写法。strict_py=True 是在 Python 字符串字面量片段里用：只做 from/import 与 -m。"""
    M = r.M
    if not M:
        return text
    new_of = lambda mod: M[mod]
    if bare:
        text = _bare(text, r)
    if not strict_py:
        text = r.path.sub(lambda m: "pam/" + rel_path(M[m.group(1)[:-3].replace("/", ".")]), text)
    text = r.dash_m.sub(lambda m: m.group(1) + "pam." + new_of(m.group(2)), text)
    if r.entry:
        text = r.entry.sub(lambda m: m.group(0) if text[max(0, m.start() - 4):m.start()] == "# 由 " else "pam." + new_of(m.group(1)), text)
    text = r.from_imp.sub(lambda m: m.group(1) + m.group(2) + "pam." + new_of(m.group(3)), text)
    if not structured and not strict_py:
        text = r.hook.sub(lambda m: "pam." + new_of(m.group(1)) + ":", text)
    if structured:
        text = r.colon.sub(lambda m: "pam." + new_of(m.group(1)) + ":", text)
    return text


def name_table(text: str, r: Rules) -> str:
    """("passphrase", "") 这种按相对 pam 的模块名登记的元组：第一个元素是搬家表里的旧名就改成新名；tables.py 的 Table / _p("U06", "auth", …) 的属主模块同理。"""
    if not r.M:
        return text
    pat = re.compile(r"((?<![\w.=])\(\"|[A-Za-z_]+\(\"U[0-9]+\",\s*\")(" + _alt(r.M) + r")\"(?=\s*[,)])")
    return pat.sub(lambda m: m.group(1) + r.M[m.group(2)] + '"', text)


def _at_new_location(text: str, start: int, mod: str, M: dict[str, str]) -> bool:
    """匹配到的 auth.py 其实已经是 identity/auth.py 的后半截（重跑时不能再改一遍）。"""
    old_rel, new_rel = rel_path(mod), rel_path(M[mod])
    return new_rel.endswith("/" + old_rel) and text[:start + len(old_rel)].endswith(new_rel)


def bare_candidates(text: str, r: Rules):
    if not r.M:
        return
    for m in r.bare.finditer(text):
        before = text[m.start() - 1] if m.start() else ""
        if before in "\"'/ (" and not _at_new_location(text, m.start(), m.group(1)[:-3].replace("/", "."), r.M):
            yield m.group(1), text.count("\n", 0, m.start()) + 1


def resort_json_files(text: str) -> str:
    """proto/events.json：一行一个对象，files 列表按字典序（contract_export 的口径）。"""
    out = []
    for ln in text.split("\n"):
        s = ln.strip()
        if s.startswith("{") and '"files"' in s:
            try:
                obj = json.loads(s.rstrip(","))
            except ValueError:
                out.append(ln)
                continue
            if isinstance(obj.get("files"), list):
                obj["files"] = sorted(obj["files"])
                tail = "," if s.endswith(",") else ""
                ln = ln[: len(ln) - len(ln.lstrip())] + json.dumps(obj, ensure_ascii=False) + tail
        out.append(ln)
    return "\n".join(out)


# ---------------------------------------------------------------- UNITS.toml
def rewrite_units(text: str, M: dict[str, str], shim: bool, drop: set[str] = frozenset()) -> str:
    # 单元里的模块登记：逐个 [[unit]] 块处理
    blocks = re.split(r"(?m)^(?=\[\[unit\]\])", text)
    registered = {t for b in blocks for t in re.findall(r'"([^"]+)"', "".join(ln for ln in b.splitlines(True) if ln.lstrip().startswith('"')))}
    new_blocks = []
    for b in blocks:
        toks = set(re.findall(r'"([^"]+)"', "".join(ln for ln in b.splitlines(True) if ln.lstrip().startswith('"') or re.match(r"\s*(modules|also_forbid)\s*=", ln))))
        hit = [t for t in toks if t in M]
        if hit:
            want = []
            for t in hit:
                parts = M[t].split(".")
                want += [".".join(parts[:i]) for i in range(1, len(parts))]
            want = sorted({w for w in want if w not in registered})
            if want:
                registered |= set(want)
                b = re.sub(r'(?m)^(\s*modules\s*=\s*\[\n\s*)', lambda m: m.group(1) + ", ".join(f'"{w}"' for w in want) + ", ", b, count=1)
            lines = []
            for ln in b.splitlines(True):
                if ln.lstrip().startswith('"') or re.match(r"\s*(modules|also_forbid)\s*=", ln):
                    ln = re.sub(r'"([^"]+)"', lambda m: (f'"{m.group(1)}", "{M[m.group(1)]}"' if shim else f'"{M[m.group(1)]}"') if m.group(1) in M else m.group(0), ln)
                    for d in drop:
                        ln = re.sub(r'"' + re.escape(d) + r'",\s*', "", ln)
                lines.append(ln)
            b = "".join(lines)
        new_blocks.append(b)
    return "".join(new_blocks)


# ---------------------------------------------------------------- 计划
def find_modules(src: Path) -> dict[str, Path]:
    """相对 pam 的模块名 -> 文件。包的 __init__.py 记成包名，pam/__init__.py 记成 "__init__"。"""
    modules: dict[str, Path] = {}
    for directory, subdirectories, filenames in os.walk(src):
        subdirectories[:] = sorted(name for name in subdirectories if name != "__pycache__")
        for filename in sorted(filenames):
            if filename.endswith(".py"):
                path = Path(directory) / filename
                dotted = path.relative_to(src).with_suffix("").as_posix().replace("/", ".")
                modules[dotted[:-9] if dotted.endswith(".__init__") else dotted] = path
    return modules


def file_ref_problems(rel: str, text: str) -> list[str]:
    """被搬文件里不许有的写法：用 __file__ 拼路径、resources.files(__package__)。"""
    out = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    parents = {id(c): n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id == "__file__":
            p = parents.get(id(n))
            while p is not None and isinstance(p, (ast.Attribute, ast.Call, ast.BinOp, ast.Subscript)):
                if isinstance(p, ast.Call):
                    f = p.func
                    nm = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
                    if nm in {"Path", "dirname", "abspath", "realpath", "join", "resolve", "files"}:
                        out.append(f"{rel}:{n.lineno} 用 __file__ 拼路径：先改成 pam.respath 的函数（X13 第 0 步）再搬")
                        break
                p = parents.get(id(p))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "files" and n.args \
                and isinstance(n.args[0], ast.Name) and n.args[0].id == "__package__":
            out.append(f"{rel}:{n.lineno} resources.files(__package__)：先改成 pam.respath 的函数再搬")
    return out


def has_main_block(text: str) -> bool:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return False
    for n in tree.body:
        if isinstance(n, ast.If) and isinstance(n.test, ast.Compare) and isinstance(n.test.left, ast.Name) and n.test.left.id == "__name__":
            return True
    return False


def read_entrypoints(root: Path) -> list[list[str]]:
    p = root / ENTRY_REL
    if not p.is_file():
        return []
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if ln.strip() and not ln.lstrip().startswith("#"):
            rows.append([c.strip() for c in ln.split("→")])
    return rows


def build_plan(cfg: Config) -> Plan:
    plan = Plan()
    root, src = cfg.root, cfg.src
    M = dict(cfg.mapping)
    files = [f for f in list_files(root) if not excluded(cfg, f)]
    fileset = set(files)
    # --- 映射表自检
    seen: dict[str, str] = {}
    for o, n in M.items():
        if n in seen:
            plan.problems.append(f"{seen[n]} 和 {o} 都映射到 {n}")
        seen[n] = o
        if o == n:
            plan.problems.append(f"{o} 映射到自己")
        if (root / mod_path(o).replace(".py", "/__init__.py")).exists() or (root / mod_path(n).replace(".py", "/__init__.py")).exists():
            plan.problems.append(f"{o} → {n}：目前只支持搬单个 .py 模块，不支持搬整个包")
        top = n.split(".")[0]
        if len(n.split(".")) > 1 and (root / f"{SRC_REL}/{top}.py").exists():
            plan.problems.append(f"{n}：同名模块 {top}.py 已存在，不能再当包用")
    entry_old = {r[0].removeprefix("pam.") for r in read_entrypoints(root) if r}
    # --- 逐条状态
    state: dict[str, str] = {}
    moving: dict[str, str] = {}                 # 旧相对路径 → 新相对路径
    shims_to_remove: list[str] = []
    for o, n in M.items():
        op, np_ = mod_path(o), mod_path(n)
        o_exists, n_exists = op in fileset, np_ in fileset
        o_text = read_text(root / op) if o_exists else None
        if o_exists and not n_exists:
            if o_text is not None and is_shim_text(o_text):
                plan.problems.append(f"{op} 是垫片但 {np_} 不存在：先人工确认")
                continue
            state[o] = "move"
            moving[op] = np_
        elif o_exists and n_exists:
            if o_text is not None and is_shim_text(o_text):
                state[o] = "shim"
                if not cfg.shim:
                    shims_to_remove.append(op)
            else:
                plan.problems.append(f"{op} 和 {np_} 同时存在且旧位置不是垫片：目标路径已有别的文件，搬不了")
                state[o] = "conflict"
        elif n_exists:
            state[o] = "done"
        else:
            state[o] = "missing"
            plan.warnings.append(f"{o} → {n}：旧新位置都不存在（上游已删？），跳过")
    # --- 搬前检查
    for op, np_ in moving.items():
        text = read_text(root / op) or ""
        plan.problems += file_ref_problems(op, text)
        o = module_of(op)[0]
        if cfg.shim and (o in entry_old or has_main_block(text)):
            plan.problems.append(f"{op} 是 -m 入口（或有 __main__ 入口段）：垫片不能让 `python -m pam.{o}` 继续工作，必须不带 --shim 搬，并同时改全仓调用方")
        if "getLogger" in text and re.search(r"getLogger\(\s*__name__\s*\)", text):
            plan.notes.append(f"{op}: getLogger(__name__) 自动改成写死的原名 \"pam.{o}\"")
    if plan.problems:
        return plan
    rw = PyRewriter(cfg, plan, M, frozenset(entry_old & set(M)))
    structured_ext = STRUCT_EXT
    shim_scope = set(moving) if cfg.shim else None
    new_files: dict[str, str] = {}
    # --- 逐文件改写
    for rel in files:
        text = read_text(root / rel)
        if text is None:
            continue
        final = moving.get(rel, rel)
        if rel in shims_to_remove:
            continue
        orig_text = text
        if rel.endswith(".py"):
            if shim_scope is not None and rel not in shim_scope:
                continue
            cur = module_of(rel)
            fut = module_of(final)[0] if cur else None
            moving_from = cur[0] if (cur and rel in moving) else None
            text = rw.rewrite(rel, text, cur, fut, moving_from)
            text = text_rules(text, rw.rules, bare=rel in cfg.bare_files)
            if rel in cfg.name_tables:
                text = name_table(text, rw.rules)
        else:
            if shim_scope is not None:
                continue
            if rel in (UNITS_REL, SHIMS_REL, ENTRY_REL):
                continue
            text = text_rules(text, rw.rules, structured=rel.endswith(structured_ext), bare=rel in cfg.bare_files)
            if rel in cfg.json_sorted:
                text = resort_json_files(text)
        for pt in cfg.patches:
            if pt["file"] != rel or (pt.get("unit") and pt["unit"] not in cfg.units):
                continue
            old, new = (pt["new"], pt["old"]) if cfg.reverse else (pt["old"], pt["new"])
            if old in text:
                text = text.replace(old, new)
            elif new not in text:
                plan.warnings.append(f"{rel}: patch 没命中（旧写法和新写法都不在）：{old[:50]!r}")
        if cfg.shim is False and rel not in cfg.bare_files:
            for tok, ln in bare_candidates(orig_text, rw.rules):
                if rel in cfg.bare_ignore or f"{rel}:{tok}" in cfg.bare_ignore:
                    continue
                plan.warnings.append(f"{rel}:{ln} 疑似按文件名引用 {tok}（没登记在 bare_files，也不在 bare_ignore）：确认后加进 ops/ci/move_map/_common.toml")
        if text != orig_text or rel in moving:
            new_files[final] = text
    # --- 垫片
    if cfg.shim:
        for op, np_ in moving.items():
            new_files.pop(op, None)
        for op, np_ in moving.items():
            new_files[op] = SHIM_BODY.format(new=module_of(np_)[0])
    # --- 新包 __init__
    for op, np_ in moving.items():
        d = np_.rsplit("/", 1)[0]
        init = d + "/__init__.py"
        if init not in fileset and init not in new_files and d != SRC_REL:
            new_files[init] = "# 本包由 ops/ci/move_module.py 创建；不做再导出。\n"
    # --- UNITS / 垫片清单 / 入口清单
    units = root / UNITS_REL
    mods_after: set[str] = set()
    if units.is_file():
        mods_after = set(find_modules(src))
        for o, n in M.items():
            if state.get(o) == "move":
                if not cfg.shim:
                    mods_after.discard(o)
                mods_after.add(n)
            elif state.get(o) == "shim" and not cfg.shim:
                mods_after.discard(o)
        auto_marker = "# 本包由 ops/ci/move_module.py 创建"
        for o, n in M.items():                      # 搬进来的包（正向）要登记；搬空的自建包（反向）要摘掉
            parts = n.split(".")
            if state.get(o) in ("move", "done", "shim"):
                mods_after |= {".".join(parts[:i]) for i in range(1, len(parts))}
        for o in M:
            parts = o.split(".")
            for i in range(1, len(parts)):
                c = ".".join(parts[:i])
                init = src / c.replace(".", "/") / "__init__.py"
                if c in mods_after and not any(m.startswith(c + ".") for m in mods_after) and init.is_file() and read_text(init).startswith(auto_marker):
                    mods_after.discard(c)
        t0 = units.read_text(encoding="utf-8")
        eff = {k: v for k, v in M.items() if state.get(k) in ("move", "shim", "done")}
        containers = {".".join(m.split(".")[:i]) for m in list(M) + list(M.values()) for i in range(1, len(m.split(".")))}
        t1 = rewrite_units(t0, eff, cfg.shim, {c for c in containers if c not in mods_after})
        if t1 != t0:
            new_files[UNITS_REL] = t1
            plan.regen_il = True
    if cfg.shim:
        p = root / SHIMS_REL
        lines = set(p.read_text(encoding="utf-8").splitlines()) if p.is_file() else set()
        lines |= {f"{module_of(o)[0]} {module_of(n)[0]}" for o, n in moving.items()}
        t1 = "".join(f"{ln}\n" for ln in sorted(x for x in lines if x))
        if (p.read_text(encoding="utf-8") if p.is_file() else "") != t1:
            new_files[SHIMS_REL] = t1
    if cfg.mark_entrypoints and not cfg.reverse and (root / ENTRY_REL).is_file():
        t0 = (root / ENTRY_REL).read_text(encoding="utf-8")
        out = []
        for ln in t0.splitlines():
            cells = [c.strip() for c in ln.split("→")]
            if ln.strip() and not ln.lstrip().startswith("#") and len(cells) >= 3:
                old = cells[0].removeprefix("pam.")
                if old in M and state.get(old) in ("move", "done") and not cells[-1].endswith("已完成"):
                    cells[1] = f"pam.{M[old]}"
                    cells[-1] = cells[-1] + " 已完成"
                    ln = " → ".join(cells)
            out.append(ln)
        t1 = "\n".join(out) + ("\n" if t0.endswith("\n") else "")
        if t1 != t0:
            new_files[ENTRY_REL] = t1
    # --- 比较，得到真正要写的
    for rel, text in new_files.items():
        cur = read_text(root / rel) if (root / rel).exists() else None
        src_old = next((o for o, n in moving.items() if n == rel), None)
        if cur == text and src_old is None:
            continue
        if rel.endswith(".py"):
            try:
                compile(text, rel, "exec")
            except SyntaxError as e:
                plan.problems.append(f"{rel}: 改写后 compile 不过（第 {e.lineno} 行：{e.msg}）")
        plan.writes[rel] = text
    plan.moves = sorted(moving.items())
    plan.deletes = sorted(shims_to_remove)
    # 搬走的文件内容没有变化时，仍要 git mv（writes 里已经有，因为 src_old 不为空）
    return plan


# ---------------------------------------------------------------- 执行
def git_mv(root: Path, old: str, new: str) -> None:
    (root / new).parent.mkdir(parents=True, exist_ok=True)
    if (root / ".git").exists():
        r = subprocess.run(["git", "-C", str(root), "mv", old, new], capture_output=True, text=True, encoding="utf-8")
        if r.returncode == 0:
            return
    os.replace(root / old, root / new)


def apply_plan(cfg: Config, plan: Plan) -> None:
    root = cfg.root
    for old, new in plan.moves:
        git_mv(root, old, new)
    for rel in plan.deletes:
        if (root / ".git").exists():
            r = subprocess.run(["git", "-C", str(root), "rm", "-q", "-f", rel], capture_output=True, text=True, encoding="utf-8")
            if r.returncode == 0:
                continue
        (root / rel).unlink(missing_ok=True)
    for rel, text in plan.writes.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))
    # 搬空的自建包（只剩本工具写的 __init__.py）清掉：反向搬家用得上
    if True:
        for old, _ in plan.moves:
            d = (root / old).parent
            while d != cfg.src and d.is_dir():
                rest = [f for f in d.iterdir() if f.name != "__pycache__"]
                if len(rest) == 1 and rest[0].name == "__init__.py" and rest[0].read_text(encoding="utf-8").startswith("# 本包由 ops/ci/move_module.py 创建"):
                    rest[0].unlink()
                    for f in d.glob("__pycache__"):
                        import shutil
                        shutil.rmtree(f, ignore_errors=True)
                    d.rmdir()
                    d = d.parent
                else:
                    break


def summarize(plan: Plan) -> str:
    lines = []
    if plan.moves:
        lines.append(f"搬文件 {len(plan.moves)} 个：" + "、".join(f"{o.split('core/src/pam/')[-1]}→{n.split('core/src/pam/')[-1]}" for o, n in plan.moves[:12]) + (" …" if len(plan.moves) > 12 else ""))
    if plan.deletes:
        lines.append(f"删垫片 {len(plan.deletes)} 个")
    n_other = len([w for w in plan.writes if w not in {n for _, n in plan.moves}])
    lines.append(f"改写文件 {n_other} 个（另有被搬走的文件 {len(plan.moves)} 个）" if plan.writes or plan.moves else "没有需要改的")
    if plan.stats:
        lines.append("明细：" + "，".join(f"{k} {v}" for k, v in sorted(plan.stats.items())))
    if plan.regen_il:
        lines.append("core/UNITS.toml 会改写")
    for n in plan.notes:
        lines.append("提示：" + n)
    for w in plan.warnings:
        lines.append("警告：" + w)
    for p in plan.problems:
        lines.append("拒绝：" + p)
    return "\n".join(lines)


def run(cfg: Config, mode: str = "plan", quiet: bool = False) -> int:
    """mode: plan（只打印）| apply | check（有改动退出码 1）。"""
    plan = build_plan(cfg)
    if not quiet:
        print(summarize(plan))
    if plan.problems:
        return 2
    if mode == "check":
        if not plan.empty:
            print("check：还有改动没做（重跑 --apply）", file=sys.stderr)
        return 0 if plan.empty else 1
    if mode == "apply" and not plan.empty:
        apply_plan(cfg, plan)
    return 0


def normalize(name: str) -> str:
    return name.removeprefix(PKG + ".").strip()


def load_toml(path: Path) -> dict:
    import tomllib
    return tomllib.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="搬模块并改全仓引用（详见文件头注释和 ops/ci/README.md）", formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="垫片只让 import / 字符串补丁继续有效，不能让 `python -m pam.旧名` 继续工作；-m 入口模块不要带 --shim。")
    ap.add_argument("pairs", nargs="*", help="旧模块 新模块 [旧模块 新模块 ...]")
    ap.add_argument("--from-file", type=Path, help="toml：[map] 旧 = 新（一次搬一个单元的清单）")
    ap.add_argument("--shim", action="store_true", help="旧位置留两行垫片（过渡用），其它文件的引用不改")
    ap.add_argument("--no-shim", action="store_true", help="（默认）不留垫片，改全仓引用；写出来只为和任务书同名")
    ap.add_argument("--apply", action="store_true", help="真的执行（默认只打印计划）")
    ap.add_argument("--check", action="store_true", help="有任何待改动就退出码 1")
    ap.add_argument("--root", type=Path, default=REPO)
    ap.add_argument("--common", type=Path, help="bare_files / exclude 等公共配置（默认 <root>/ops/ci/move_map/_common.toml）")
    a = ap.parse_args(argv)
    if len(a.pairs) % 2:
        ap.error("参数要成对：旧模块 新模块")
    cfg = Config(root=a.root.resolve(), shim=a.shim and not a.no_shim)
    for o, n in zip(a.pairs[::2], a.pairs[1::2]):
        cfg.mapping[normalize(o)] = normalize(n)
    if a.from_file:
        cfg.mapping.update({normalize(k): normalize(v) for k, v in load_toml(a.from_file).get("map", {}).items()})
    if not cfg.mapping:
        ap.error("没有给要搬的模块")
    common = a.common or cfg.root / "ops/ci/move_map/_common.toml"
    if common.is_file():
        c = load_toml(common)
        cfg.bare_files, cfg.bare_ignore = list(c.get("bare_files", [])), list(c.get("bare_ignore", []))
        cfg.name_tables = list(c.get("name_tables", []))
        cfg.exclude, cfg.json_sorted = list(c.get("exclude", [])), list(c.get("json_sorted", []))
        cfg.name_lists = list(c.get("name_lists", []))
        cfg.patches
    return run(cfg, "check" if a.check else "apply" if a.apply else "plan")


if __name__ == "__main__":
    sys.exit(main())
