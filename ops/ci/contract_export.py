#!/usr/bin/env python3
"""干什么：生成 proto/methods.json、proto/events.json、proto/http.json 三张机器可读的接口表，并提供对账测试用的解析函数。
  methods.json：Core 方法表（Rpc 里的 Route 名单）里的每个方法一项 {name, owner, kind, audience, params, returns[, category][, sandbox_only]}。
    owner / kind / audience / category / sandbox_only 直接取自各个 Route（登记时写在域模块的 routes() 里），导出不再有默认值。
    params / returns 是键名单（不写类型）：从处理函数源码里静态读出（p["x"] / p.get("x") / need(p, …)；顺着把 p 整个传下去的辅助函数最多追两层；
    返回值读 return {…} 字面量的键）。静态看不全的方法记进 proto/contract_baseline.json 的白名单（只许减，不许加）。
  events.json：Core 源码里的事件名（events.py 常量 + 静态 emit 的第一个参数）、在哪些文件发、是否推给端。
  http.json：网关实际路由表（方法 + 路径）。
怎么用：core/tests/test_contract_sync.py 里调 build_*()，和仓库里的文件逐字比对。
  改了接口（加方法 / 参数 / 事件 / 路由）后重新生成：在 daheng 的测试目录里 `PAM_CONTRACT_WRITE=1 uv run python -m pytest tests/test_contract_sync.py -k write`，
  把生成的 proto/*.json 拷回来；owner / kind / audience / category / sandbox_only 写在 Route 上，不在这里改。
依赖：只用标准库；build_methods / build_http 需要在 Core 测试环境里传入运行时对象（Rpc 的 export_table()、路由表）。
"""
from __future__ import annotations

import ast
import functools
import inspect
import json
import re
import textwrap
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PROTO = ROOT / "proto"
PAM_SRC = ROOT / "core" / "src" / "pam"

AUDIENCES = ("client", "core", "node", "cli", "internal")
KINDS = ("read", "write", "stream")
CATEGORIES = ("ops",)
NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z0-9_]+)*$")


# ───────────────────────── 读写 ─────────────────────────
def dump_methods(entries: list[dict]) -> str:
    """一个方法一行，按名字排序：多个包各改各的条目时 git 合并不撞。"""
    rows = ",\n".join("  " + json.dumps(e, ensure_ascii=False, sort_keys=False) for e in sorted(entries, key=lambda e: e["name"]))
    return '{"methods": [\n' + rows + "\n]}\n"


def dump_rows(key: str, entries: list[dict]) -> str:
    rows = ",\n".join("  " + json.dumps(e, ensure_ascii=False, sort_keys=False) for e in entries)
    return '{"' + key + '": [\n' + rows + "\n]}\n"


def load(name: str) -> Any:
    return json.loads((PROTO / name).read_text(encoding="utf-8"))


def load_methods() -> dict[str, dict]:
    p = PROTO / "methods.json"
    if not p.exists():
        return {}
    return {e["name"]: e for e in json.loads(p.read_text(encoding="utf-8"))["methods"]}


# ───────────────────────── 方法：处理函数静态分析 ─────────────────────────
def _unwrap(fn: Any) -> Any:
    """partial 带位置参数（一个处理函数服务多个方法名）→ None；其余剥掉 partial / wraps 外壳。"""
    while isinstance(fn, functools.partial):
        if fn.args:
            return None
        fn = fn.func
    try:
        return inspect.unwrap(fn)
    except ValueError:
        return fn


def _parse(fn: Any) -> tuple[ast.AST | None, str | None]:
    """(函数节点, 接收 params 的形参名)；拿不到源码或是 lambda 时 (None, None)。"""
    try:
        src = textwrap.dedent(inspect.getsource(fn))
        tree = ast.parse(src)
    except (OSError, TypeError, SyntaxError, IndentationError):
        return None, None
    node = next((n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
    if node is None:
        return None, None
    names = [a.arg for a in node.args.posonlyargs + node.args.args if a.arg not in ("self", "cls")]
    return node, (names[0] if names else None)


def _resolve(expr: ast.AST, fn: Any) -> Any:
    """Name / self.x.y 这样的调用目标在运行时对应哪个函数；找不到返回 None。"""
    chain: list[str] = []
    cur = expr
    while isinstance(cur, ast.Attribute):
        chain.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name):
        return None
    chain.reverse()
    base: Any = None
    try:
        cv = inspect.getclosurevars(fn)
        # getclosurevars 只列本层字节码用到的全局名。闭包独自调用的辅助函数也在同一模块。
        if cur.id not in fn.__code__.co_varnames and cur.id not in fn.__code__.co_cellvars:
            base = cv.nonlocals.get(cur.id, fn.__globals__.get(cur.id))
    except (TypeError, ValueError):
        pass
    if base is None and cur.id == "self":
        base = getattr(fn, "__self__", None)
    if base is None:
        return None
    for a in chain:
        base = getattr(base, a, None)
        if base is None:
            return None
    return base if callable(base) else None


class _Scan:
    """一个处理函数里读了 params 的哪些键 / 返回了哪些键；opaque = 有一部分没法静态看清。"""

    def __init__(self) -> None:
        self.keys: set[str] = set()
        self.ret: set[str] = set()
        self.opaque_params = False
        self.opaque_ret = False
        self.seen_ret_dict = False


def _is_p(expr: ast.AST, p: str) -> bool:
    """expr 就是 params，或是 `p or {}` / `p if p else {}` 这类原样透传（透传型外壳 `fn(p or {}, conn)` 很常见，漏掉它整个处理函数的键都看不见）。"""
    if isinstance(expr, ast.Name):
        return expr.id == p
    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.Or):
        return any(_is_p(v, p) for v in expr.values)
    if isinstance(expr, ast.IfExp):
        return _is_p(expr.body, p) or _is_p(expr.orelse, p)
    return False


def _loop_consts(node: ast.AST) -> dict[str, list[str]]:
    """{循环变量: 它取遍的字符串常量}：for k in ("a", "b") / [... for k in ("a", "b")]（迭代对象是纯字符串常量的元组 / 列表 / 集合）。"""
    out: dict[str, list[str]] = {}
    pairs: list[tuple[ast.AST, ast.AST]] = []
    for n in ast.walk(node):
        if isinstance(n, ast.For):
            pairs.append((n.target, n.iter))
        elif isinstance(n, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            pairs.extend((g.target, g.iter) for g in n.generators)
    for t, it in pairs:
        if isinstance(t, ast.Name) and isinstance(it, (ast.Tuple, ast.List, ast.Set)) and it.elts and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in it.elts):
            out.setdefault(t.id, []).extend(e.value for e in it.elts)
    return out


def _has_vararg(fn: Any) -> bool:
    try:
        return any(q.kind is inspect.Parameter.VAR_POSITIONAL for q in inspect.signature(_unwrap(fn) or fn).parameters.values())
    except (TypeError, ValueError):
        return True


def _is_const_obj(x: Any) -> bool:
    return not inspect.isfunction(x) and not inspect.ismethod(x) and not isinstance(x, functools.partial)


def _const_strs(args: list[ast.expr]) -> list[str]:
    return [a.value for a in args if isinstance(a, ast.Constant) and isinstance(a.value, str)]


def _scan_fn(fn: Any, depth: int, want_pidx: int | None = None, pname: str | None = None, seen: set | None = None, direct_only: bool = False,
             mw: bool = False) -> _Scan:
    """mw=True：fn 是覆盖层（inner, params, conn）：params 是第 2 个形参；对 inner(...) 的调用不追（里面那层另外扫）。"""
    out = _Scan()
    seen = seen if seen is not None else set()
    base = _unwrap(fn)
    if base is None or id(base) in seen:
        out.opaque_params = out.opaque_ret = True
        return out
    seen = seen | {id(base)}
    node, p = _parse(base)
    if node is None:
        out.opaque_params = out.opaque_ret = True
        return out
    inner_name = None
    if mw:
        names = [a.arg for a in node.args.posonlyargs + node.args.args if a.arg not in ("self", "cls")]
        inner_name = names[0] if names else None
        p = names[1] if len(names) > 1 else None
    elif want_pidx is not None:  # 被别的函数调用：第 want_pidx 个位置参数 / 名为 pname 的形参才是 params
        names = [a.arg for a in node.args.posonlyargs + node.args.args if a.arg not in ("self", "cls")]
        p = pname if pname in names else (names[want_pidx] if want_pidx < len(names) else None)
    if p is None:
        return out  # 不收 params：没有键可读
    loopvars = _loop_consts(node)
    for n in ast.walk(node):  # 闭包里对 params 的读取也算，返回值则按作用域单独追踪。
        if isinstance(n, ast.Subscript) and _is_p(n.value, p) and isinstance(n.slice, ast.Name) and n.slice.id in loopvars:
            out.keys.update(loopvars[n.slice.id])  # {k: p[k] for k in ("name", "avatar") if k in p}：k 取遍常量元组
        elif isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id in loopvars \
                and any(isinstance(op, (ast.In, ast.NotIn)) for op in n.ops) and any(_is_p(c, p) for c in n.comparators):
            out.keys.update(loopvars[n.left.id])
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and _is_p(n.func.value, p) and n.func.attr in ("get", "pop", "setdefault") \
                and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id in loopvars:
            out.keys.update(loopvars[n.args[0].id])
            continue
        if isinstance(n, ast.Subscript) and _is_p(n.value, p) and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str):
            out.keys.add(n.slice.value)
        elif isinstance(n, ast.Compare) and isinstance(n.left, ast.Constant) and isinstance(n.left.value, str) \
                and any(isinstance(op, (ast.In, ast.NotIn)) for op in n.ops) and any(_is_p(c, p) for c in n.comparators):
            out.keys.add(n.left.value)
        elif isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Attribute) and _is_p(f.value, p):
                if f.attr in ("get", "pop", "setdefault") and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                    out.keys.add(n.args[0].value)
                elif f.attr in ("get", "pop", "setdefault"):
                    out.opaque_params = True
                elif f.attr in ("items", "keys", "values", "copy", "update"):
                    out.opaque_params = True
                continue
            if inner_name is not None and isinstance(f, ast.Name) and f.id == inner_name:
                continue  # 交给里面那一层（那一层另外扫）
            if isinstance(f, ast.Name) and f.id == "need" and n.args and _is_p(n.args[0], p):
                out.keys.update(_const_strs(n.args[1:]))
                continue
            # p 整个交给别的函数：追进去读（最多两层）
            hit = [(i, a) for i, a in enumerate(n.args) if _is_p(a, p)]
            hitkw = [k for k in n.keywords if _is_p(k.value, p)]
            star = any(isinstance(a, ast.Starred) and isinstance(a.value, ast.Name) and a.value.id == p for a in n.args) \
                or any(k.arg is None and isinstance(k.value, ast.Name) and k.value.id == p for k in n.keywords)
            if star:
                out.opaque_params = True
            if (hit or hitkw) and not (isinstance(f, ast.Name) and f.id in ("dict", "len", "bool", "isinstance", "str", "repr", "print", "json_dumps", "any", "all")):
                if direct_only or depth <= 0:
                    out.opaque_params = True
                    continue
                target = _resolve(f, base)
                # 「把处理函数当实参、params 跟在它后面」的执行外壳：run(app, fn, p, conn) / to_thread(fn, p, conn) / run_in_executor(None, fn, p)。
                # 目标收 *args 或是标准库函数时，真正读 params 的是那个 fn：从它后面的第一个实参起算 params 的位置。
                if hit and (target is None or _has_vararg(target)):
                    cal = [(i, _resolve(a, base)) for i, a in enumerate(n.args) if i < hit[0][0] and isinstance(a, ast.Name) and a.id != p]
                    cal = [(i, c) for i, c in cal if c is not None and not _is_const_obj(c)]
                    if cal:
                        ci, cfn = cal[-1]
                        sub = _scan_fn(cfn, depth - 1, want_pidx=hit[0][0] - ci - 1, seen=seen)
                        out.keys |= sub.keys
                        out.opaque_params |= sub.opaque_params
                        continue
                if target is None:
                    out.opaque_params = True
                    continue
                if hit:
                    sub = _scan_fn(target, depth - 1, want_pidx=hit[0][0], seen=seen)
                else:
                    sub = _scan_fn(target, depth - 1, want_pidx=0, pname=hitkw[0].arg, seen=seen)
                out.keys |= sub.keys
                out.opaque_params |= sub.opaque_params
        elif isinstance(n, ast.For) and _is_p(n.iter, p):
            out.opaque_params = True
        elif isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if k is None and isinstance(v, ast.Name) and v.id == p:
                    out.opaque_params = True
    _scan_returns(node, base, depth, out, seen, skip=inner_name)
    return out


def _dict_keys(d: ast.Dict, out: _Scan) -> None:
    out.seen_ret_dict = True
    for k, v in zip(d.keys, d.values):
        if k is None:
            if isinstance(v, ast.Dict):
                _dict_keys(v, out)
            else:
                out.opaque_ret = True
        elif isinstance(k, ast.Constant) and isinstance(k.value, str):
            out.ret.add(k.value)
        else:
            out.opaque_ret = True


def _scan_returns(node: ast.AST, fn: Any, depth: int, out: _Scan, seen: set, skip: str | None = None) -> None:
    """只取本层 return。局部函数可能定义在 try 等块内，只有返回它的调用结果时才进入它。"""
    local = {}
    assigned = {}
    returns = []
    todo = list(node.body)
    while todo:
        n = todo.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local[n.name] = n
        elif isinstance(n, ast.Return):
            returns.append(n.value)
        elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            name = n.targets[0].id
            assigned[name] = n.value if name not in assigned else None
        elif not isinstance(n, (ast.ClassDef, ast.expr)):
            todo.extend(ast.iter_child_nodes(n))
    for v in returns:
        # 回调结果先存入局部变量、补充条目后再返回（如 chat.history）。
        if isinstance(v, ast.Name) and (expr := assigned.get(v.id)) is not None:
            if any(isinstance(x, ast.Name) and x.id in local for x in ast.walk(expr)):
                v = expr
        _scan_return(v, fn, depth, out, seen, local, skip)


def _scan_return(v: ast.AST | None, fn: Any, depth: int, out: _Scan, seen: set, local: dict, skip: str | None = None) -> None:
    if v is None or (isinstance(v, ast.Constant) and v.value is None):
        return
    if isinstance(v, ast.Await):
        v = v.value
    if skip is not None and isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id == skip:
        return  # 覆盖层把结果原样交回里面那一层
    if isinstance(v, ast.Dict):
        _dict_keys(v, out)
    elif isinstance(v, ast.IfExp):
        _scan_return(v.body, fn, depth, out, seen, local, skip)
        _scan_return(v.orelse, fn, depth, out, seen, local, skip)
    elif isinstance(v, ast.BoolOp):
        for x in v.values:
            _scan_return(x, fn, depth, out, seen, local, skip)
    elif isinstance(v, ast.Call) and depth > 0:
        f = v.func
        shell = (f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else "")
        # 线程执行器原样返回回调结果。普通的 thread(p) 则是业务函数。
        if shell == "run_in_executor" and len(v.args) > 1:
            f = v.args[1]
        elif v.args and (shell in ("to_thread", "write_off_loop", "control_read") or
                         (shell == "thread" and ast.unparse(f) == "bg.current().thread")):
            f = v.args[0]
        node = local.get(f.id) if isinstance(f, ast.Name) else None
        if node is not None:
            base, key = fn, id(node)
        else:
            base = _unwrap(_resolve(f, fn))
            key = id(base)
            node, _ = _parse(base) if base is not None and key not in seen else (None, None)
        if node is None or key in seen:
            out.opaque_ret = True
            return
        sub = _Scan()
        _scan_returns(node, base, depth - 1, sub, seen | {key})
        out.ret |= sub.ret
        out.opaque_ret |= sub.opaque_ret
        out.seen_ret_dict |= sub.seen_ret_dict
        if not sub.seen_ret_dict:
            out.opaque_ret = True
    else:
        out.opaque_ret = True


def handler_info(fn: Any, wraps: tuple = ()) -> dict:
    """{"params": [键]|None, "returns": [键]|None, "direct_params": [键], "params_opaque": bool, "returns_opaque": bool, "module": str}
    wraps = 套在 fn 外面的覆盖层函数（里 → 外）：它们读的键、返回的键并进来。"""
    base = _unwrap(fn)
    inner = fn.func if isinstance(fn, functools.partial) else fn
    module = getattr(base, "__module__", None) or getattr(inner, "__module__", "") or ""
    if base is None:
        return {"params": None, "returns": None, "direct_params": [], "params_opaque": True, "returns_opaque": True, "module": module}
    deep = _scan_fn(base, 2)
    direct = _scan_fn(base, 0, direct_only=True)
    node, _ = _parse(base)
    if node is None:
        return {"params": None, "returns": None, "direct_params": [], "params_opaque": True, "returns_opaque": True, "module": module}
    for w in wraps:
        wd = _scan_fn(w, 2, mw=True)
        wdirect = _scan_fn(w, 0, direct_only=True, mw=True)
        deep.keys |= wd.keys
        deep.ret |= wd.ret
        deep.opaque_params |= wd.opaque_params
        deep.opaque_ret |= wd.opaque_ret
        deep.seen_ret_dict |= wd.seen_ret_dict
        direct.keys |= wdirect.keys
    return {
        "params": sorted(deep.keys),
        "returns": sorted(deep.ret) if deep.seen_ret_dict else None,
        "direct_params": sorted(direct.keys),
        "params_opaque": deep.opaque_params,
        "returns_opaque": (not deep.seen_ret_dict) or deep.opaque_ret,  # 有一条 return 带 **别处 / 调不出去的函数：键不全，不能当「全部返回键」
        "module": module,
    }


def build_methods(table: dict[str, tuple[Any, tuple]]) -> tuple[list[dict], dict]:
    """table = Rpc.export_table()：方法名 -> (Route, 套在外面的覆盖层函数，里 → 外)。owner / kind / audience / category / sandbox_only 直接取自 Route。
    返回 (methods.json 的条目列表, {"params_unseen": […], "returns_unseen": […], "direct": 各方法的 direct_params 供测试用})。"""
    entries, params_unseen, returns_unseen = [], [], []
    direct: dict[str, list[str]] = {}
    for name in sorted(table):
        route, wraps = table[name]
        info = handler_info(route.fn, tuple(wraps))
        e: dict[str, Any] = {
            "name": name,
            "owner": route.owner,
            "kind": route.kind,
            "audience": route.audience,
            "params": info["params"],
            "returns": info["returns"],
        }
        if route.category:
            e["category"] = route.category
        if getattr(route, "sandbox_only", False):
            # 仅评测沙箱装置里登记的方法：条目留着（契约要能看到它），但带上标记，读的人不会把它当产品接口。
            # 取 getattr 是因为导出器也可能拿到外面塞进来的鸭子类型 Route（测试里的替身）。
            e["sandbox_only"] = True
        entries.append(e)
        direct[name] = info["direct_params"]
        if info["params"] is None or info["params_opaque"]:
            params_unseen.append(name)
        if info["returns"] is None or info["returns_opaque"]:
            returns_unseen.append(name)
    return entries, {"params_unseen": params_unseen, "returns_unseen": returns_unseen, "direct": direct}


# ───────────────────────── 事件：静态扫 Core 源码 ─────────────────────────
EMIT_ATTRS = ("emit", "emit_ephemeral", "emit_local", "emit_live", "_emit")
FRAME_ATTRS = ("send", "_frame")  # conn.send({...}) / Session._frame({...})：类型帧的发送口
NOT_PUSHED_PREFIXES = ("tool.", "session.", "invoke.")  # gateway._pump：专用 Core 帧不进普通端事件流


def _module_name(path: Path) -> str:
    rel = path.relative_to(PAM_SRC).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _is_event_str(v: Any) -> bool:
    return isinstance(v, str) and bool(NAME_RE.match(v)) and v != ""


def _module_consts(tree: ast.Module) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in tree.body:
        targets = []
        if isinstance(n, ast.Assign):
            targets, value = n.targets, n.value
        elif isinstance(n, ast.AnnAssign) and n.value is not None:
            targets, value = [n.target], n.value
        else:
            continue
        if isinstance(value, ast.Constant) and _is_event_str(value.value):
            for t in targets:
                if isinstance(t, ast.Name) and t.id.isupper():
                    out[t.id] = value.value
        elif isinstance(value, ast.Tuple) and len(targets) == 1 and isinstance(targets[0], ast.Tuple) and len(targets[0].elts) == len(value.elts):
            for t, v in zip(targets[0].elts, value.elts):  # UPDATED, TYPING = "a.b", "a.c"
                if isinstance(t, ast.Name) and t.id.isupper() and isinstance(v, ast.Constant) and _is_event_str(v.value):
                    out[t.id] = v.value
    return out


def _imports(tree: ast.Module, mod: str, is_pkg: bool) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """({本地名: (模块, 原名)} 来自 from X import Y, {本地名: 模块} 来自 from . import mod as alias)"""
    names: dict[str, tuple[str, str]] = {}
    mods: dict[str, str] = {}
    pkg = mod if is_pkg else mod.rpartition(".")[0]
    for n in ast.walk(tree):
        if not isinstance(n, ast.ImportFrom):
            continue
        if n.level:
            base = pkg.split(".") if pkg else []
            base = base[: len(base) - (n.level - 1)] if n.level > 1 else base
            target = ".".join(base + ([n.module] if n.module else []))
        else:
            target = n.module or ""
            if not target.startswith("pam"):
                continue
            target = target[4:] if target.startswith("pam.") else ""
        for a in n.names:
            local = a.asname or a.name
            names[local] = (target, a.name)
            mods[local] = f"{target}.{a.name}" if target else a.name
    return names, mods


def build_events(src: Path = PAM_SRC) -> tuple[list[dict], dict]:
    """(events.json 条目, {"dynamic_emits": 变量当事件名的 emit 数, "internal": 只在进程内传的事件})"""
    parsed: dict[str, tuple[Path, ast.Module, bool]] = {}
    for p in sorted(src.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        parsed[_module_name(p)] = (p, tree, p.name == "__init__.py")
    consts = {m: _module_consts(t) for m, (_, t, _) in parsed.items()}
    ev_consts = consts.get("store.events", {})
    by_attr: dict[str, set[str]] = {}
    for c in consts.values():
        for k, v in c.items():
            by_attr.setdefault(k, set()).add(v)
    events: dict[str, dict] = {}
    dynamic = 0

    def add(name: str, path: Path) -> None:
        e = events.setdefault(name, {"name": name, "const": None, "files": set()})
        e["files"].add(str(path.relative_to(ROOT)))

    for cname, val in ev_consts.items():  # events.py 里的常量全是事件名
        events.setdefault(val, {"name": val, "const": cname, "files": set()})
    for mod, (path, tree, is_pkg) in parsed.items():
        local = consts.get(mod, {})
        names, mods = _imports(tree, mod, is_pkg)
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and (n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")) in FRAME_ATTRS and n.args and isinstance(n.args[0], ast.Dict):
                # 直接发给某条连接的类型帧 {"type": "voice.transcript", …}：不经事件总线，端上照样当事件认
                for k, v in zip(n.args[0].keys, n.args[0].values):
                    if isinstance(k, ast.Constant) and k.value == "type" and isinstance(v, ast.Constant) and _is_event_str(v.value):
                        add(v.value, path)
                continue
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in EMIT_ATTRS and n.args):
                continue
            a = n.args[0]
            val: str | None = None
            if isinstance(a, ast.Constant) and isinstance(a.value, str):
                val = a.value
            elif isinstance(a, ast.Name):
                if a.id in local:
                    val = local[a.id]
                elif a.id in names:
                    tm, orig = names[a.id]
                    val = consts.get(tm, {}).get(orig)
                if val is None and len(by_attr.get(a.id, ())) == 1:
                    val = next(iter(by_attr[a.id]))
            elif isinstance(a, ast.Attribute):
                if isinstance(a.value, ast.Name) and a.value.id in mods:
                    val = consts.get(mods[a.value.id], {}).get(a.attr)
                if val is None and len(by_attr.get(a.attr, ())) == 1:
                    val = next(iter(by_attr[a.attr]))
            if val is not None:
                if _is_event_str(val):
                    add(val, path)
            elif isinstance(a, ast.Constant):
                continue  # 非字符串常量：不是事件名
            else:
                dynamic += 1
    # 只在进程内传的事件（events.INTERNAL）
    internal: set[str] = set()
    ev_tree = parsed["store.events"][1]
    for n in ev_tree.body:
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "INTERNAL" for t in n.targets):
            for x in ast.walk(n.value):
                if isinstance(x, ast.Constant) and isinstance(x.value, str):
                    internal.add(x.value)
                elif isinstance(x, ast.Name) and x.id in ev_consts:
                    internal.add(ev_consts[x.id])
    rows = []
    for name in sorted(events):
        e = events[name]
        pushed = name not in internal and not name.startswith(NOT_PUSHED_PREFIXES)
        rows.append({"name": name, "const": e["const"], "files": sorted(e["files"]), "push": pushed})
    return rows, {"dynamic_emits": dynamic, "internal": sorted(internal)}


# ───────────────────────── HTTP：网关实际路由表 ─────────────────────────
def build_http(routes: Any) -> list[dict]:
    """routes = aiohttp 的 app.router.routes()。add_get 会顺带登记 HEAD，同一路径有 GET 时不单列。"""
    seen: set[tuple[str, str]] = set()
    for r in routes:
        res = getattr(r, "resource", None)
        path = getattr(res, "canonical", None)
        if not path:
            continue
        seen.add((r.method, path))
    rows = [{"method": m, "path": p} for m, p in sorted(seen, key=lambda x: (x[1], x[0])) if not (m == "HEAD" and ("GET", p) in seen)]
    return rows


# ───────────────────────── 文档（proto/CONTRACT.md）解析 ─────────────────────────
DOC = PROTO / "CONTRACT.md"
_TOKEN = re.compile(r"`([^`]+)`")


def doc_method_names(text: str | None = None) -> set[str]:
    """方法表第一列里的方法名。一行写两三个名字时（`a.b.get` / `.set`）：以点开头的当作同级后缀，替换前一个全名的最后一段。"""
    text = DOC.read_text(encoding="utf-8") if text is None else text
    out: set[str] = set()
    for line in text.splitlines():
        if not line.startswith("| `"):
            continue
        first = line.split("|")[1]
        prev_full = ""
        for tok in _TOKEN.findall(first):
            tok = tok.strip()
            if tok.startswith(".") and prev_full:
                tok = prev_full.rsplit(".", 1)[0] + tok if "." in prev_full else tok
            if NAME_RE.match(tok) and ("." in tok or tok in ("search", "goal_prompt")):
                out.add(tok)
                prev_full = tok
    return out


_ROUTE_ROW = re.compile(r"^\|\s*`(GET|POST|PUT|DELETE|PATCH)`\s*\|\s*`(/[^`]*)`\s*\|")


def doc_http_routes(text: str | None = None) -> set[tuple[str, str]]:
    """文档「HTTP 路由总表」里的 (方法, 路径)。"""
    text = DOC.read_text(encoding="utf-8") if text is None else text
    return {(m.group(1), m.group(2)) for line in text.splitlines() if (m := _ROUTE_ROW.match(line))}
