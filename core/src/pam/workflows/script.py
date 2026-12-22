# 工作流脚本的静态分析（不执行脚本）：取模块级纯字面量 meta、估算会派几个 agent、找出脚本读了哪些 args。
# 审批卡、已存列表、参数框都只靠这里，脚本本身只在子进程里跑（child.py）。
# 用法：info = analyze(source)  -> {"meta": {...}, "agents_estimate": int|None, "args": [{"name", "default"?, "required"}]}
from __future__ import annotations

import ast
import hashlib
import re
from typing import Any

NAME_RE = re.compile(r"^[A-Za-z0-9_\-一-鿿]{1,64}$")
API = ("agent", "parallel", "pipeline", "phase", "log", "args", "meta")


class ScriptError(ValueError):
    """脚本写法不对（meta 不是纯字面量、语法错误等）：工具结果原样给模型，让它改。"""


def sha(source: str) -> str:
    return hashlib.sha256(source.encode()).hexdigest()


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name or ""))


def parse(source: str) -> ast.Module:
    try:
        return ast.parse(source, "<workflow>")
    except SyntaxError as e:
        raise ScriptError(f"脚本语法错误（第 {e.lineno} 行）：{e.msg}") from None


def meta_of(tree: ast.Module) -> dict:
    """模块级 `meta = {...}`：必须是纯字面量（ast.literal_eval 能求值），有 name；phases 是 [{title, detail?}]。"""
    node = next((n for n in tree.body if isinstance(n, ast.Assign) and len(n.targets) == 1
                 and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "meta"), None)
    if node is None:
        raise ScriptError("脚本开头要有模块级 meta = {\"name\": ..., \"description\": ..., \"phases\": [{\"title\": ...}]}")
    try:
        meta = ast.literal_eval(node.value)
    except (ValueError, SyntaxError, TypeError):
        raise ScriptError("meta 必须是纯字面量（只能有字符串、数字、列表、字典），不能引用变量或调用函数") from None
    if not isinstance(meta, dict) or not str(meta.get("name") or "").strip():
        raise ScriptError("meta 必须是 dict，且有非空的 name")
    phases = []
    for p in meta.get("phases") or []:
        if isinstance(p, str):
            p = {"title": p}
        if not isinstance(p, dict) or not str(p.get("title") or "").strip():
            raise ScriptError("meta.phases 的每一项要有 title")
        phases.append({"title": str(p["title"]), **({"detail": str(p["detail"])} if p.get("detail") else {})})
    return {"name": str(meta["name"]).strip(), "description": str(meta.get("description") or ""), "phases": phases}


def _const_len(node: ast.AST, assigns: dict[str, ast.AST], args: dict) -> int | None:
    """循环 / pipeline 的项数：字面量列表、range(常量)、指向字面量的变量、args 里给了的列表。认不出返回 None。"""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return len(node.elts)
    if isinstance(node, ast.Dict):
        return len(node.keys)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "range":
        try:
            vals = [ast.literal_eval(a) for a in node.args]
            return len(range(*vals))
        except (ValueError, TypeError, SyntaxError):
            return None
    if isinstance(node, ast.Name) and node.id in assigns:
        return _const_len(assigns[node.id], {k: v for k, v in assigns.items() if k != node.id}, args)
    key = _args_key(node)
    if key is not None and isinstance(args.get(key[0]), (list, tuple, dict)):
        return len(args[key[0]])
    return None


def _args_key(node: ast.AST) -> tuple[str, Any] | None:
    """args["k"] / args.get("k", 默认) -> ("k", 默认)；不是就 None。"""
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "args":
        sl = node.slice
        if isinstance(sl, ast.Constant) and isinstance(sl.value, str):
            return sl.value, ...
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "args" and node.args
            and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
        try:
            default = ast.literal_eval(node.args[1]) if len(node.args) > 1 else None
        except (ValueError, SyntaxError, TypeError):
            default = None
        return node.args[0].value, default
    return None


class _Estimator:
    """预计 agent 数 = 每处 agent( 调用 × 它所在循环 / 推导式 / pipeline 的项数 × 包着它的函数被调用的次数。
    while、项数认不出、递归：整体返回 None（卡上写「不确定」）。"""

    def __init__(self, tree: ast.Module, args: dict):
        self.tree, self.args = tree, args
        self.parent: dict[ast.AST, ast.AST] = {}
        for n in ast.walk(tree):
            for c in ast.iter_child_nodes(n):
                self.parent[c] = n
        self.assigns: dict[str, ast.AST] = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                self.assigns[n.targets[0].id] = n.value
        self.funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def total(self) -> int | None:
        calls = [n for n in ast.walk(self.tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "agent"]
        out = 0
        for c in calls:
            m = self.mult(c, frozenset())
            if m is None:
                return None
            out += m
        return out

    def mult(self, node: ast.AST, stack: frozenset) -> int | None:
        m = 1
        cur = node
        while cur in self.parent:
            p = self.parent[cur]
            if isinstance(p, (ast.For, ast.AsyncFor)) and cur is not p.iter:
                if cur in p.orelse:
                    pass
                else:
                    n = _const_len(p.iter, self.assigns, self.args)
                    if n is None:
                        return None
                    m *= n
            elif isinstance(p, ast.While) and cur is not p.test:
                return None
            elif isinstance(p, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                if cur in (getattr(p, "elt", None), getattr(p, "key", None), getattr(p, "value", None)):
                    for g in p.generators:
                        n = _const_len(g.iter, self.assigns, self.args)
                        if n is None:
                            return None
                        m *= n
            elif isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if p.name in stack:
                    return None  # 递归
                uses = self.uses(p.name, stack | {p.name})
                if uses is None:
                    return None
                return m * uses
            cur = p
        return m

    def uses(self, fname: str, stack: frozenset) -> int | None:
        """函数 fname 一共会被调多少次：直接调用、写进 parallel 列表、作为 pipeline 的步骤（× 项数）。"""
        total = 0
        for n in ast.walk(self.tree):
            if not (isinstance(n, ast.Name) and n.id == fname and isinstance(n.ctx, ast.Load)):
                continue
            p = self.parent.get(n)
            k = 1
            if (isinstance(p, ast.Call) and isinstance(p.func, ast.Name) and p.func.id == "pipeline" and n in p.args[1:] and p.args):
                k = _const_len(p.args[0], self.assigns, self.args)
                if k is None:
                    return None
                site = p
            else:
                site = n
            m = self.mult(site, stack)
            if m is None:
                return None
            total += k * m
        return total


def agents_estimate(tree: ast.Module, args: dict | None = None) -> int | None:
    try:
        return _Estimator(tree, args or {}).total()
    except RecursionError:
        return None


def args_of(tree: ast.Module) -> list[dict]:
    """脚本读了哪些 args：args["k"] 必填，args.get("k", 默认) 选填（带默认值）。客户端据此出参数框。"""
    seen: dict[str, dict] = {}
    for n in ast.walk(tree):
        key = _args_key(n)
        if key is None:
            continue
        name, default = key
        if default is ...:
            seen[name] = {"name": name, "required": True}
        elif name not in seen:
            seen[name] = {"name": name, "required": False, "default": default}
    return list(seen.values())


def analyze(source: str, args: dict | None = None, max_chars: int | None = None) -> dict:
    if max_chars and len(source) > max_chars:
        raise ScriptError(f"脚本太长（{len(source)} 字，上限 {max_chars}）：数据放进 args 或工作区文件，脚本里只写编排")
    tree = parse(source)
    return {"meta": meta_of(tree), "agents_estimate": agents_estimate(tree, args), "args": args_of(tree), "sha": sha(source)}
