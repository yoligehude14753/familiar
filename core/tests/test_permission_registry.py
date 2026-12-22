# 权限登记表（pam/data/permission_registry.toml，docs/design/permissions.md）：13 类权限各登记一项以上，
# 谁来判、记在哪、用户在哪看和改、改它的接口要什么身份；再用 7 项只读源码的检查把现状冻住——旁路只许减、不许加。
# 全是读源码 / 读表：不起 Core、不调模型（只有「有后果的工具」那一项用测试夹具建一个工具注册表）。
# 基线在 tests/data/permission_baseline.json：别的包每删一处旁路，在同一个分支里把对应基线收紧一格（多了或少了都失败，少了的提示「基线可以收紧」）。
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import tomllib
from collections import Counter
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAM = ROOT / "core/src/pam"
POLICIES = PAM / "prompts/policies"
REGISTRY = PAM / "data/permission_registry.toml"
BASELINE = ROOT / "core/tests/data/permission_baseline.json"

CLASSES = ("consent", "source", "caller", "admission", "switch", "os", "credential", "share")
CALLERS = ("unchecked", "owner_device", "internal_ok", "n/a")  # 改它的接口要什么身份；没查写 unchecked
UNATTENDED = ("held", "deny", "carry", "n/a")  # 没人在场时：停下不出卡 / 直接拒 / 照常 / 与此无关
OWNER = re.compile(r"^(?:[MNVX]\d{2}(?:/[MNVX]\d{2})*|暂缓|无)$")  # 后续由哪个统一编号的包动；写统一编号，不写规划的 WP 号

# 出卡的入口：审批模块之外调用这三个方法的点（receiver 是 sentinel）
GATE_METHODS = ("gate", "gate_for_turn", "gate_for_task", "request", "audit")
# 来源校验的正路：「是不是用户本人」只在工具框架文件里的 _source_check 判一次（source_error / source_ok 都走它）；X35 把 tools.py 变成 tools/__init__.py 后同样不算
SOURCE_ROAD = {("tools.py", "_source_check"), ("tools/__init__.py", "_source_check")}
# 权限类键值：登记表的 ledger 里必须都有（"前缀*" 管一整类）
PERMISSION_KV = ("network.mode", "models.bg_paid", "loop.cloud_daily_tokens", "modules.overrides", "modules.tool_overrides", "proactive.dont",
                 "jobs.registry", "secrets.vault", "data_sources:", "owner.", "devices.")
# 改权限的接口里「调了角色检查」的记号：调了 trust.require，或经过只调 trust.require 的本地小函数
ROLE_CHECKS = {"require", "_own", "_me", "owner", "_owner"}
# 策略文件里属于权限的段：None = 整个文件的每个顶层键都要登记（features.toml 一行 "features.toml:*" 就算登记）
POLICY_UNITS = {"approvals.toml": None, "tools.toml": ("approval",), "safety.toml": ("injection", "local_net", "chat_credentials"),
                "runs.toml": ("admission",), "features.toml": None, "subagent.toml": ("types",)}
WHOLE_FILE = {"features.toml"}

BASELINE_KEYS = ("consequential_tools", "gate_entries", "direct_approval_writes", "bare_user_driven", "unchecked_rpc")


# ---------- 读源码 ----------
@lru_cache(maxsize=4)
def trees(pam: str) -> dict[str, ast.Module]:
    out = {}
    for p in sorted(Path(pam).rglob("*.py")):
        out[str(p.relative_to(pam))] = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
    return out


def scoped(tree: ast.AST):
    """逐个节点产出（限定名, 节点）：限定名 = 外层 class / def 名用点连起来，模块层写 <module>。"""
    def visit(node, scope):
        for child in ast.iter_child_nodes(node):
            yield ".".join(scope) or "<module>", child
            yield from visit(child, scope + [child.name] if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else scope)
    yield from visit(tree, [])


def defined(tree: ast.Module) -> set[str]:
    """模块里定义的函数、类和赋值的限定名（Sentinel.gate、RISKS、EVERY_TIME）。"""
    names = set()
    for scope, node in scoped(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(f"{scope}.{node.name}" if scope != "<module>" else node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for t in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                if isinstance(t, ast.Name):
                    names.add(f"{scope}.{t.id}" if scope != "<module>" else t.id)
    return names


def sentinel_aliases(tree: ast.Module) -> set[str]:
    return {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Attribute) and n.value.attr == "sentinel"
            for t in n.targets if isinstance(t, ast.Name)}


def is_sentinel(expr: ast.AST, aliases: set[str]) -> bool:
    return (isinstance(expr, ast.Attribute) and expr.attr == "sentinel") or (isinstance(expr, ast.Name) and (expr.id == "sentinel" or expr.id in aliases))


def gate_entries(pam: Path = PAM) -> list[str]:
    """sentinel.py 之外调 sentinel.gate / request / audit 的点：「文件::所在函数::方法」，一处一项（同一函数里调两次记两项）。"""
    out = []
    for rel, tree in trees(str(pam)).items():
        if rel == "tasking/sentinel.py":
            continue
        aliases = sentinel_aliases(tree)
        for scope, node in scoped(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in GATE_METHODS \
                    and is_sentinel(node.func.value, aliases):
                out.append(f"{rel}::{scope}::{node.func.attr}")
    return sorted(out)


APPROVAL_INSERT = re.compile(r"\b(?:INSERT(?:\s+OR\s+\w+)?|REPLACE)\s+INTO\s+approvals\b", re.I)


def direct_approval_writes(pam: Path = PAM) -> list[str]:
    """不经审批模块、直接往 approvals 表插行的点：「文件::所在函数」。"""
    out = []
    for rel, tree in trees(str(pam)).items():
        if rel in ("tasking/sentinel.py", "store/db.py"):
            continue
        for scope, node in scoped(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and APPROVAL_INSERT.search(node.value):
                out.append(f"{rel}::{scope}")
    return sorted(out)


def bare_user_driven(pam: Path = PAM) -> list[str]:
    """裸 user_driven( 的调用点：「文件::所在函数」（定义本身、source_error 里那一处正路不算）。"""
    out = []
    for rel, tree in trees(str(pam)).items():
        for scope, node in scoped(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if (isinstance(f, ast.Name) and f.id == "user_driven") or (isinstance(f, ast.Attribute) and f.attr == "user_driven"):
                if (rel, scope) not in SOURCE_ROAD:
                    out.append(f"{rel}::{scope}")
    return sorted(out)


def source_error_calls(pam: Path = PAM) -> list[str]:
    """代码里调 source_error 的点传的工具名（第三个位置参数，必须是字符串字面量）。"""
    out = []
    for rel, tree in trees(str(pam)).items():
        for scope, node in scoped(tree):
            if isinstance(node, ast.Call) and ((isinstance(node.func, ast.Name) and node.func.id == "source_error")
                                               or (isinstance(node.func, ast.Attribute) and node.func.attr == "source_error")):
                out.append((rel, scope, node.args[2] if len(node.args) > 2 else None))
    return out


def source_tool_names(pam: Path = PAM) -> set[str]:
    """source_error 调用里出现过的工具名：字面量，或 `A if c else A + ".off"` 这类（取里面所有的字符串字面量和同文件里的 TOOL 常量）。"""
    names: set[str] = set()
    for rel, scope, a in source_error_calls(pam):
        if rel in ("tools.py", "tools/__init__.py"):
            continue  # 定义本身
        assert a is not None, f"{rel}::{scope}：source_error 的第三个参数要写工具名"
        consts = {n.value for n in ast.walk(a) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        if any(isinstance(n, ast.Name) for n in ast.walk(a)):  # 引用了本文件的常量（module_switch.TOOL）：按它的值展开
            tree = trees(str(pam))[rel]
            env = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                   for t in n.targets if isinstance(t, ast.Name)}
            base = {env[n.id] for n in ast.walk(a) if isinstance(n, ast.Name) and n.id in env}
            consts = {c for c in consts if not c.startswith(".")} | base | {b + c for b in base for c in consts if c.startswith(".")}
        names |= consts
    return names


def find_def(module: str, qual: str, pam: Path = PAM) -> bool:
    """「模块:限定名」指的函数 / 类 / 常量存在（用 ast 找，不 import 业务模块）。"""
    rel = module.removeprefix("pam.").replace(".", "/")
    for cand in (f"{rel}.py", f"{rel}/__init__.py"):
        tree = trees(str(pam)).get(cand)
        if tree is not None:
            return qual in defined(tree)
    return False


@lru_cache(maxsize=4)
def dict_keys_index(pam: str) -> dict[str, list]:
    """方法名 -> [(文件, 所在 ast 树, Route 调用节点, 处理函数节点)]：方法表的显式名单（Route("方法名", 处理函数, …)）从这里查。"""
    out: dict[str, list] = {}
    for rel, tree in trees(pam).items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Route" and len(node.args) >= 2:
                k, v = node.args[0], node.args[1]
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    out.setdefault(k.value, []).append((rel, tree, node, v))
    return out


def rpc_handler(method: str, pam: Path = PAM) -> ast.AST:
    """方法名 -> 处理函数的 ast：在源码里找以它为方法名的 Route 登记，处理函数是 rpc.xxx（Rpc 的方法）或同一个函数里嵌套定义的函数（外面可以包一层 guard(...) 之类）。"""
    hits = dict_keys_index(str(pam)).get(method, [])
    assert len(hits) == 1, f"接口 {method} 在源码里登记了 {len(hits)} 处，应该正好 1 处"
    rel, tree, dict_node, v = hits[0]
    funcs = (ast.FunctionDef, ast.AsyncFunctionDef)
    while isinstance(v, ast.Call) and len(v.args) == 1:  # wrap(fn) / guard(fn) / checked(fn)：看里面那个函数
        v = v.args[0]
    if isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name) and v.value.id in ("self", "rpc"):  # rpc.approval_decide：Rpc 类里的方法
        for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
            for fn in cls.body:
                if isinstance(fn, funcs) and fn.name == v.attr:
                    return fn
    if isinstance(v, ast.Name):  # 嵌套函数：到Route 所在的那个顶层函数里找
        for top in (n for n in tree.body if isinstance(n, funcs)):
            if any(n is dict_node for n in ast.walk(top)):
                for fn in ast.walk(top):
                    if isinstance(fn, funcs) and fn.name == v.id:
                        return fn
    raise AssertionError(f"接口 {method}（{rel}）的处理函数找不到：Route 的第二个参数要写成 rpc.<方法> 或同一个函数里嵌套定义的函数名")


def checks_caller(fn: ast.AST) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Name) and n.id in ROLE_CHECKS:
            return True
        if isinstance(n, ast.Attribute) and n.attr in ROLE_CHECKS:
            return True
    return False


def unchecked_rpc(methods, pam: Path = PAM) -> list[str]:
    return sorted(m for m in methods if not checks_caller(rpc_handler(m, pam)))


@lru_cache(maxsize=1)
def source_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(PAM.rglob("*.py")))


@lru_cache(maxsize=1)
def created_tables() -> frozenset[str]:
    return frozenset(re.findall(r"CREATE TABLE(?: IF NOT EXISTS)?\s+(\w+)", source_text()))


# ---------- 登记表与基线 ----------
def load_registry() -> list[dict]:
    return tomllib.loads(REGISTRY.read_text(encoding="utf-8")).get("permission", [])


def load_baseline() -> dict:
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def ledger_of(entries) -> list[str]:
    return [x for e in entries for x in e["ledger"]]


def ratchet(what: str, actual, base) -> str | None:
    """基线只许减：源码里多出来的失败（旁路只许减不许加）；基线里有、源码里已经没有的也失败（提示收紧基线）。"""
    a, b = Counter(actual), Counter(base)
    added, stale = sorted((a - b).elements()), sorted((b - a).elements())
    msg = []
    if added:
        msg.append(f"{what}多了 {added}：旁路只许减不许加。改走正路；确要新增，先在 permission_registry.toml 登记再和牵头人确认，不要直接往基线里加")
    if stale:
        msg.append(f"基线可以收紧：{what}里这些已经不在源码里了 {stale}，把它们从 core/tests/data/permission_baseline.json 的对应列表里删掉（和删旁路的改动放同一个分支）")
    return "\n".join(msg) or None


def policy_value(ref: str):
    """「文件:段」指到策略文件里的一段（点号分层）；不存在返回 KeyError。"""
    fname, _, path = ref.partition(":")
    doc = tomllib.loads((POLICIES / fname).read_text(encoding="utf-8"))
    if path == "*":
        assert fname in WHOLE_FILE, f"{ref}：只有 {sorted(WHOLE_FILE)} 允许整份登记"
        return doc
    cur = doc
    for part in path.split("."):
        cur = cur[part]
    return cur


def tool_patterns_match(name: str, patterns) -> bool:
    return any(name == p or (p.endswith("*") and name.startswith(p[:-1])) for p in patterns)


# ---------- 1 表本身 ----------
def test_registry_table_is_well_formed():
    entries = load_registry()
    assert entries, "登记表是空的"
    ids = [e["id"] for e in entries]
    assert len(set(ids)) == len(ids), f"id 重复：{[i for i, n in Counter(ids).items() if n > 1]}"
    for e in entries:
        i = e["id"]
        for k in ("id", "class", "cat", "what", "decide", "ledger", "policy", "change_by", "caller", "unattended", "user_where", "owner", "merge"):
            assert k in e, f"{i}: 缺字段 {k}"
        assert e["class"] in CLASSES, f"{i}: class 取 {CLASSES}"
        assert isinstance(e["cat"], int) and 1 <= e["cat"] <= 13, f"{i}: cat 是 1～13（P9 §2.1 的编号）"
        assert e["what"].strip(), f"{i}: what 为空"
        assert e["caller"] in CALLERS and e["unattended"] in UNATTENDED, f"{i}: caller 取 {CALLERS}；unattended 取 {UNATTENDED}"
        assert OWNER.match(e["owner"]), f"{i}: owner 写统一编号（M65、M66/M36）、暂缓或无，不写规划的 WP 号：{e['owner']!r}"
        assert isinstance(e["merge"], bool), f"{i}: merge 是 true / false"
        assert e["merge"] or e.get("why", "").strip(), f"{i}: merge = false 要带一句 why"
        uw = e["user_where"].strip()
        assert uw and (not uw.startswith("none") or (":" in uw and len(uw.split(":", 1)[1].strip()) >= 4)), f"{i}: user_where 没有写 none: 理由"
        assert e["ledger"] and all(isinstance(x, str) for x in e["ledger"] + e["policy"] + e["change_by"]), f"{i}: ledger / policy / change_by 是字符串列表，ledger 不能空"
        assert (e["caller"] == "n/a") == (not any(x.startswith("rpc:") for x in e["change_by"])), \
            f"{i}: 有 rpc: 改法的项 caller 写 unchecked / owner_device / internal_ok，没有的写 n/a"
        decide = e["decide"]
        if decide.startswith("client:"):
            assert (ROOT / decide.removeprefix("client:")).is_file(), f"{i}: decide 指的端上文件不存在：{decide}"
        elif decide != "system":
            module, _, qual = decide.partition(":")
            assert qual and find_def(module, qual), f"{i}: decide 指的函数 / 常量不存在：{decide}"
        for x in e["ledger"]:
            kind, _, name = x.partition(":")
            assert kind in ("table", "kv", "local", "memory"), f"{i}: ledger 项 {x!r} 要写 table: / kv: / local: / memory:"
            if kind == "table":
                assert name in created_tables(), f"{i}: 源码的建表语句里没有表 {name}"
            elif kind == "kv":
                assert name.rstrip("*") in source_text(), f"{i}: 源码里找不到键 {name}"
            else:
                assert name.strip(), f"{i}: {x!r} 没写在哪"
        for ref in e["policy"]:
            try:
                policy_value(ref)
            except (KeyError, FileNotFoundError, AssertionError) as exc:
                raise AssertionError(f"{i}: 策略段 {ref} 在 prompts/policies 里找不到（{exc}）") from None
        for x in e["change_by"]:
            kind, _, name = x.partition(":")
            assert kind in ("rpc", "tool", "local", "code") and name.strip(), f"{i}: change_by 项 {x!r} 要写 rpc: / tool: / local: / code:"
        assert all(isinstance(t, str) for t in e.get("tools", [])), f"{i}: tools 是字符串列表"
    cats = {e["cat"] for e in entries}
    assert cats == set(range(1, 14)), f"13 类每类至少一项，缺 {sorted(set(range(1, 14)) - cats)}"
    assert {e["class"] for e in entries} == set(CLASSES), "八种性质（consent / source / caller / admission / switch / os / credential / share）每种至少一项"


# ---------- 2 有后果的工具都在表里 ----------
def consequential_names(app) -> set[str]:
    from pam.mesh import nodes
    from pam.phone import phone_use
    from pam.tasking import sentinel
    from pam.base.tool_api import bind

    out: set[str] = set()
    for t in list(app.tools._tools.values()):  # noqa: SLF001
        bound = [(t.name, t)] if not t.actions else [(f"{t.name}.{n}", bind(t, n)) for n in t.actions]
        for name, b in bound:
            if b.approval != "never" or b.approval_fn is not None or sentinel.effective_approval(name, b.approval) != "never":
                out.add(name)
    out |= set(sentinel.EVERY_TIME) | set(sentinel.GATED)
    out |= {str(x).split(":", 1)[0] for x in tomllib.loads((POLICIES / "approvals.toml").read_text(encoding="utf-8")).get("outside_ask", [])}
    out |= {f"risk:{k}" for k in phone_use.RISKS}
    out |= {f"cmd:{c}" for c in nodes.OUTWARD}  # 设备上代表用户对外的命令（nodes.OUTWARD）：不是模型工具，但同样是有后果的名字
    return out


def all_tool_names(app) -> set[str]:
    out = set()
    for t in list(app.tools._tools.values()):  # noqa: SLF001
        out |= {t.name, *(f"{t.name}.{n}" for n in (t.actions or {}))}
    return out


def test_every_consequential_tool_is_in_the_table(app):
    actual = consequential_names(app)
    base = load_baseline()["consequential_tools"]
    msg = ratchet("有后果的工具", sorted(actual), base)
    assert msg is None, msg.replace("旁路只许减不许加", "新增的工具先去 permission_registry.toml 加一项（tools 字段），再把名字加进基线")
    entries = load_registry()
    patterns = [p for e in entries for p in e.get("tools", [])]
    unregistered = sorted(n for n in actual if not tool_patterns_match(n, patterns))
    assert not unregistered, f"有后果的工具没在登记表里露面（permission_registry.toml 某一项的 tools 里加上）：{unregistered}"
    dead = sorted(p for p in patterns if not any(tool_patterns_match(n, [p]) for n in actual))
    assert not dead, f"登记表 tools 里的这些名字已经不是有后果的工具了，删掉：{dead}"
    known = all_tool_names(app) | set(actual)
    for e in entries:
        for x in e["change_by"]:
            if x.startswith("tool:"):
                assert x[5:] in known, f"{e['id']}: change_by 的工具 {x[5:]} 不存在"


# ---------- 3 出卡的入口只许减 ----------
def test_gate_entry_points_only_shrink():
    msg = ratchet("审批模块之外的出卡调用", gate_entries(), load_baseline()["gate_entries"])
    assert msg is None, msg
    msg = ratchet("不经审批模块、直接往 approvals 表插行的点", direct_approval_writes(), load_baseline()["direct_approval_writes"])
    assert msg is None, msg


def test_conditional_asks_match_registered_deciders(app):
    """每个条件审批只能在表中登记的判断函数调用一次，且不能作为模型动作直接调用。"""
    expected = []
    for entry in load_registry():
        if "conditional_ask" in entry:
            assert entry["class"] == "consent" and entry["conditional_ask"].strip()
            assert app.sentinel.approval_of(entry["id"]) == "ask"
            assert entry["id"] not in all_tool_names(app)
            expected.append((entry["id"], entry["decide"]))
    actual = []
    for rel, tree in trees(str(PAM)).items():
        module = "pam." + rel.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        for scope, node in scoped(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "ask_registered":
                assert node.args and isinstance(node.args[0], ast.Constant), f"{module}:{scope} 须写明审批项名称"
                actual.append((node.args[0].value, f"{module}:{scope}"))
    assert sorted(actual) == sorted(expected)
    assert app.sentinel.approval_of("exec.run") == app.sentinel.approval_of("web_fetch.open") == "never"


async def test_unregistered_conditional_ask_fails_closed(app):
    import pytest

    from pam.base.tool_api import ALLOW_ALL, ToolContext

    ctx = ToolContext("main", origin="chat", turn_id="t", allow=ALLOW_ALL)
    with pytest.raises(KeyError, match="exec.unknown"):
        await app.sentinel.ask_registered("exec.unknown", {}, ctx)
    assert not app.db.one("SELECT 1 FROM approvals")


# ---------- 4 来源校验只许减 ----------
def test_bare_user_driven_only_shrink():
    msg = ratchet("裸的 user_driven 调用", bare_user_driven(), load_baseline()["bare_user_driven"])
    assert msg is None, msg


def test_source_tiers_match_code():
    """登记表里标了档位的工具，代码里必须调 source_error；调了的必须登记；档位只有 strict / loose。"""
    tiers = {}
    for e in load_registry():
        for item in e.get("source_tiers", []):
            name, _, tier = item.rpartition(":")
            assert tier in ("strict", "loose"), f"{e['id']}: {item!r} 的档位只有 strict / loose"
            assert name not in tiers, f"{name} 登记了两次"
            tiers[name] = tier
    called = source_tool_names()
    assert called - set(tiers) == set(), f"代码里调了 source_error 但没在登记表 source_tiers 里标档位：{sorted(called - set(tiers))}"
    assert set(tiers) - called == set(), f"登记表 source_tiers 里的工具代码里没有调 source_error：{sorted(set(tiers) - called)}"
    from pam.tools import source_tiers

    assert source_tiers() == tiers


# ---------- 5 权限类键值都在表里 ----------
def test_permission_kv_keys_are_in_the_table():
    ledger = [x[3:] for x in ledger_of(load_registry()) if x.startswith("kv:")]
    assert PERMISSION_KV and ledger
    for key in PERMISSION_KV:
        assert any(l == key or (l.endswith("*") and key.startswith(l[:-1])) for l in ledger), f"权限类键值 {key} 没在登记表的 ledger 里（kv:{key}）"


# ---------- 6 改权限的接口都标了要什么身份 ----------
def test_permission_rpcs_declare_caller_check():
    entries = load_registry()
    methods = sorted({x[4:] for e in entries for x in e["change_by"] if x.startswith("rpc:")})
    actual = unchecked_rpc(methods)
    msg = ratchet("没查调用方身份的改权限接口", actual, load_baseline()["unchecked_rpc"])
    assert msg is None, msg.replace("旁路只许减不许加。改走正路", "名单只许减不许加。给处理函数补身份检查")
    for e in entries:
        rpcs = [x[4:] for x in e["change_by"] if x.startswith("rpc:")]
        if rpcs:
            assert (e["caller"] == "unchecked") == any(m in actual for m in rpcs), \
                f"{e['id']}: caller 要和实际一致（有没查的接口写 unchecked，都查了写 owner_device / internal_ok）：{[m for m in rpcs if m in actual]}"


# ---------- 7 策略文件里的权限段都在表里 ----------
def test_policy_sections_are_in_the_table():
    refs = {x for e in load_registry() for x in e["policy"]}
    for fname, units in POLICY_UNITS.items():
        doc = tomllib.loads((POLICIES / fname).read_text(encoding="utf-8"))
        for unit in (units if units is not None else sorted(doc)):
            if units is None and f"{fname}:*" in refs:
                continue
            assert unit in doc, f"{fname} 里已经没有 {unit} 这一段：从 POLICY_UNITS 里去掉"
            assert any(r == f"{fname}:{unit}" or r.startswith(f"{fname}:{unit}.") for r in refs), \
                f"策略文件 {fname} 的 [{unit}] 是权限段，没在登记表的 policy 里（{fname}:{unit}）"


# ---------- 自检：故意加旁路会失败、基线没收紧会失败 ----------
def copy_sources(dst: Path) -> Path:
    pam = dst / "pam"
    for p in PAM.rglob("*.py"):
        q = pam / p.relative_to(PAM)
        q.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, q)
    return pam


def test_every_gate_caller_uses_the_spoke_wrappers():
    """sentinel.py 之外不许直接调 gate：必须走 gate_for_turn（主回合，点卡 / 说话能叫醒）或 gate_for_task（后台任务，由 approval.decide 叫醒），
    谁也不会再因为忘了 spoke_ok 让「点拒绝」叫不醒等卡（M65 回归）。"""
    direct = [e for e in gate_entries() if e.endswith("::gate")]
    assert not direct, f"这些地方直接调了 sentinel.gate，改用 gate_for_turn / gate_for_task：{direct}"


def test_selfcheck_new_bypass_fails(tmp_path):
    pam = copy_sources(tmp_path)
    base = load_baseline()
    assert ratchet("出卡调用", gate_entries(pam), base["gate_entries"]) is None, "复制出来的源码应该和真源码一致"
    (pam / "sneaky.py").write_text("async def go(app, tool, args, ctx):\n    return await app.sentinel.gate(tool, args, ctx)\n", encoding="utf-8")
    trees.cache_clear()
    msg = ratchet("审批模块之外的出卡调用", gate_entries(pam), base["gate_entries"])
    print(msg)
    assert msg and "sneaky.py::go::gate" in msg and "旁路只许减不许加" in msg
    (pam / "sneaky.py").write_text("def go(app, ctx):\n    return user_driven(ctx)\n", encoding="utf-8")
    trees.cache_clear()
    msg = ratchet("裸的 user_driven 调用", bare_user_driven(pam), base["bare_user_driven"])
    print(msg)
    assert msg and "sneaky.py::go" in msg
    (pam / "sneaky.py").write_text("def go(db):\n    db.execute('INSERT INTO approvals(approval_id) VALUES(?)', (1,))\n", encoding="utf-8")
    trees.cache_clear()
    msg = ratchet("直接往 approvals 表插行的点", direct_approval_writes(pam), base["direct_approval_writes"])
    print(msg)
    assert msg and "sneaky.py::go" in msg
    trees.cache_clear()


def test_selfcheck_stale_baseline_fails():
    base = load_baseline()
    for key, actual in (("gate_entries", gate_entries()), ("bare_user_driven", bare_user_driven()), ("direct_approval_writes", direct_approval_writes())):
        msg = ratchet("x", actual, [*base[key], "gone.py::removed_function"])  # 基线里留着源码里已经没有的一项
        print(msg)
        assert msg and "基线可以收紧" in msg and "gone.py::removed_function" in msg
        assert ratchet("x", actual, base[key]) is None
        if actual:
            msg = ratchet("x", actual, base[key][1:])  # 基线里少一项而源码没改 = 源码里多了一处，照样失败
            assert msg and "旁路只许减不许加" in msg


def test_baseline_file_shape():
    base = load_baseline()
    assert set(BASELINE_KEYS) <= set(base)
    for k in BASELINE_KEYS:
        assert isinstance(base[k], list) and all(isinstance(x, str) for x in base[k]), k
    assert base["consequential_tools"] == sorted(set(base["consequential_tools"])), "consequential_tools 要排好序、不重复"
    assert os.path.isfile(REGISTRY)
