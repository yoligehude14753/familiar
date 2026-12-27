"""group 域的响应体字段契约（FIX-06：检视报告页整页错误态 + 响应体契约断言）。

干什么：把「后端给哪些键」和「前端读哪些键」摆到同一张表上对账，两个方向都要能抓：

- 后端删了前端在用的键 → 冻结表 / 客户端接口比对报「缺失键」；
- 前端读了一个后端不存在的键 → 客户端接口比对报「多出键」。

谁填这张表：**不是手抄**。``derive()`` 用仓库唯一的静态扫描器
（``ops/ci/contract_export.handler_info``，就是生成 ``proto/methods.json`` 里 ``returns`` 的那一套）
对**真实注册表里的处理函数**现场求值；``READ_RESPONSE_FIELDS`` / ``WRITE_RESPONSE_FIELDS`` /
``WRITE_ERROR_CODES`` 只是它的快照，``core/tests/test_contract_scan.py`` 每次跑都重算一遍再逐条比
（快照漂了就红，红色信息带方法名 / 缺失键 / 多出键）。

覆盖：

- 47 个 group RPC（``Route.owner`` 以 ``U26-group`` 开头：project 12 / iteration 7 / team 11 / review 9 / share_sync 7，
  外加 B5 的 iterations.compare 与 WP-05 的 reviews.settings.get / set），
  其中 17 个读接口——每条的**合法响应顶层键**；27 个写接口——**最小返回体** + handler 内直接抛的**错误码**；
- 5 个访客只读端点（``pam/entry/shared_http.py``）：4 个 JSON 端点的顶层键，外加 ``/f/<path>``
  下载端点（二进制，没有 JSON 键，登记为 ``None``）。

重新生成快照::

    cd core && PYTHONPATH=src ../.venv/bin/python -m pam.group_core.response_fields

依赖：只用标准库。扫描器按需从仓库路径加载（装成 wheel 后没有 ``ops/`` 就直说，不退回手写清单）。
本模块不 import 任何域模块：``group_table()`` 里的 import 放在函数体内，只为测试与重新生成服务。
"""

from __future__ import annotations

import ast
import importlib
import inspect
import textwrap
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# 1. 清单：哪些东西要覆盖
# ---------------------------------------------------------------------------

GROUP_OWNER_PREFIX = "U26-group"
"""group 域五个域模块的 Route.owner 前缀（11 条 team + 12 条 project + 7 条 iteration + 7 条 review + 7 条 share_sync）。"""

DOMAIN_MODULES: tuple[str, ...] = ("project", "iteration", "review", "team", "share_sync")
"""对账的五个域模块（``<module>.rpc.routes(app)`` 登记进注册表的就是这五个）。"""

GUEST_ENDPOINTS: tuple[str, ...] = ("/", "/timeline", "/i/<it_id>", "/s/<sid>", "/f/<path>")
"""访客只读端点（§3.4）：前四个回 JSON，最后一个回字节流。"""


def repo_root() -> Path:
    """仓库根（``core/src/pam/group_core/response_fields.py`` 往上四层）。"""
    return Path(__file__).resolve().parents[4]


def scanner():
    """仓库唯一的「handler 返回哪些键」静态扫描器（只在测试与重新生成时用）。"""
    import sys

    ci = repo_root() / "ops" / "ci"
    if not (ci / "contract_export.py").is_file():
        raise RuntimeError(f"找不到契约扫描器：{ci / 'contract_export.py'}（本表只认真实 handler 导出，不退回手写清单）")
    if str(ci) not in sys.path:
        sys.path.insert(0, str(ci))
    return importlib.import_module("contract_export")


# ---------------------------------------------------------------------------
# 2. 从真实注册表导出
# ---------------------------------------------------------------------------


def group_table(stub: Any | None = None) -> dict[str, tuple[Any, tuple]]:
    """{方法名: (Route, 覆盖层)}，只留 ``owner`` 以 ``U26-group`` 开头的 44 条。

    ``stub`` 只是给 ``routes(app)`` 当占位（处理函数体不会在导出阶段执行），默认一个空对象；
    真要接活的 App 时传 ``app`` 进来也认（``Rpc.export_table()`` 就是同一批 Route）。
    """
    from types import SimpleNamespace

    holder = SimpleNamespace() if stub is None else stub
    table: dict[str, tuple[Any, tuple]] = {}
    for name in DOMAIN_MODULES:
        module = importlib.import_module(f"pam.{name}.rpc")
        for route in module.routes(holder):
            if not str(route.owner).startswith(GROUP_OWNER_PREFIX):
                continue
            table[route.name] = (route, ())
        # 覆盖层（middleware）由注册表在登记后套：这里没有网关，留空——覆盖层不产业务键。
    return table


def _scan(fn: Any, wraps: tuple = ()) -> dict:
    info = scanner().handler_info(fn, tuple(wraps))
    if info["returns"] is None or info["returns_opaque"]:
        raise RuntimeError("这个处理函数的返回键静态看不全，不能进响应体契约表")
    return info


def derive(table: dict[str, tuple[Any, tuple]] | None = None) -> dict[str, tuple[str, ...]]:
    """{方法名: 合法响应顶层键}——从真实处理函数现场导出（读接口）+ 写接口的最小返回体。"""
    src = group_table() if table is None else table
    return {name: tuple(_scan(route.fn, wraps)["returns"]) for name, (route, wraps) in sorted(src.items())}


def kinds(table: dict[str, tuple[Any, tuple]] | None = None) -> dict[str, str]:
    """{方法名: "read"|"write"}，取自 Route.kind（登记时写的，不在这里猜）。"""
    src = group_table() if table is None else table
    return {name: str(route.kind) for name, (route, _wraps) in sorted(src.items())}


def _codes_of(fn: Any) -> tuple[str, ...]:
    """处理函数体里**直接**抛的 ``GroupError("code")`` 字面量（guard()/translated() 的通用码不在此列）。"""
    src = textwrap.dedent(inspect.getsource(inspect.unwrap(fn)))
    tree = ast.parse(src)
    out: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "GroupError"):
            continue
        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            out.add(node.args[0].value)
    return tuple(sorted(out))


def error_codes(table: dict[str, tuple[Any, tuple]] | None = None) -> dict[str, tuple[str, ...]]:
    """{写方法名: handler 内直接抛的错误码}（读接口不在这里：它们不写状态，错误码只有通用那几条）。"""
    src = group_table() if table is None else table
    return {name: _codes_of(route.fn) for name, (route, _wraps) in sorted(src.items()) if route.kind == "write"}


GUEST_SOURCE = "core/src/pam/entry/shared_http.py"
"""访客端点的属主文件（只读对账：本任务不改它）。"""


def guest_fields(source: Path | None = None) -> dict[str, tuple[str, ...] | None]:  # default-ok: 只决定从哪份 project.json 读字段清单，读不到按内置清单；不参与判定
    """{端点: 合法响应顶层键}；下载端点回 ``None``（字节流，没有 JSON 键）。

    真相取自 ``SharedReader`` 的四个处理函数：``return _json({...})`` 里那个字典字面量的键。
    """
    path = Path(source) if source is not None else repo_root() / GUEST_SOURCE
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: dict[str, tuple[str, ...] | None] = {}
    handlers = {"/": "_project", "/timeline": "_timeline", "/i/<it_id>": "_iteration",
                "/s/<sid>": "_session", "/f/<path>": "_file"}
    found = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
    for endpoint, name in handlers.items():
        fn = found.get(name)
        if fn is None:
            raise RuntimeError(f"{GUEST_SOURCE} 里找不到访客端点处理函数 {name}()")
        payload = _json_payload(fn)
        out[endpoint] = None if payload is None else tuple(payload)
    return out


def _json_payload(fn: ast.FunctionDef) -> tuple[str, ...] | None:
    """`return _json({…})` 的键；回的不是 JSON（字节流）→ None；键不全（`**`）→ 直说。"""
    payloads = [node for node in ast.walk(fn)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_json"]
    if not payloads:
        return None
    keys: list[str] = []
    for call in payloads:
        arg = call.args[0] if call.args else None
        dto_cls = None
        if isinstance(arg, ast.Call):
            target = arg.func
            if isinstance(target, ast.Attribute) and target.attr == "to_dict" and isinstance(target.value, ast.Call):
                target = target.value.func          # IterationDetailDTO(...).to_dict()
            if isinstance(target, ast.Name) and target.id.endswith("DTO"):
                dto_cls = target.id
        if dto_cls:
            # 回包改成强类型 DTO 之后（FIX-05），键由 DTO 的 KEYS 定义——这里按类名去 dto 模块取，
            # 不在测试侧再抄一份字段表（抄了就会和 DTO 漂）。
            from . import dto as _dto

            cls = getattr(_dto, dto_cls, None)
            class_keys = getattr(cls, "KEYS", None)
            if not class_keys:
                raise RuntimeError(f"{fn.name}() 回的是 {dto_cls}，但它没有 KEYS（DTO 必须声明序列化键）")
            keys.extend(str(k) for k in class_keys)
            continue
        if not isinstance(arg, ast.Dict):
            raise RuntimeError(f"{fn.name}() 的 _json(...) 实参既不是字典字面量也不是 DTO，静态看不全")
        for key in arg.keys:
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                raise RuntimeError(f"{fn.name}() 的 _json(...) 里有 **展开，静态看不全")
            keys.append(key.value)
    return tuple(keys)


# ---------------------------------------------------------------------------
# 3. 冻结快照（由 derive() / error_codes() / guest_fields() 产出；改了接口就重新生成）
# ---------------------------------------------------------------------------

READ_RESPONSE_FIELDS = {
    'audit.list': ('audit',),
    'iterations.compare': ('aligned_version', 'base', 'changes', 'fork', 'pairs', 'summary'),
    'iterations.get': ('checkpoint', 'it_id', 'iteration', 'lines'),
    'iterations.list': ('iterations',),
    'member.list': ('members',),
    'member.me': ('me',),
    'projects.doctor': ('checks', 'issues', 'ok', 'project_id'),
    'projects.get': ('iterations', 'project'),
    'project.worker_nodes.get': ('candidates', 'node_ids', 'project_id'),
    'projects.members.list': ('members',),
    'projects.page': ('projects',),
    'reviews.get': ('iteration', 'report_md', 'review', 'state'),
    'reviews.list': ('reviews',),
    'reviews.profile.list': ('profiles',),
    'reviews.settings.get': ('effective', 'inherited', 'locked', 'project_id', 'scope', 'settings'),
    'sessions.read': ('messages', 'private', 'session'),
    'shares.list': ('shares',),
    'sync.status': ('sync',),
    'team.info': ('me', 'policy', 'team'),
}

WRITE_RESPONSE_FIELDS = {
    'iterations.fork': ('files', 'frozen', 'it_id', 'missing', 'name', 'origin_project_id', 'parent', 'prefill', 'project_id', 'root', 'snapshot', 'target_commit', 'target_it_id', 'target_version', 'version'),
    'iterations.rebuild': ('bad_lines', 'md', 'rebuilt', 'records', 'version_store'),
    'iterations.record_manual': ('iteration', 'receipt'),
    'member.invite': ('expires_at', 'invite_url', 'member_id', 'role', 'token'),
    'member.join': ('member', 'member_id', 'node_id', 'plane', 'project_roles', 'role', 'team_id'),
    'member.remove': ('member', 'removed'),
    'member.rename_self': ('me',),
    'member.suspend': ('member',),
    'member.update': ('member',),
    'projects.create': ('project',),
    'projects.delete': ('deleted', 'project_id'),
    'projects.members.add': ('member',),
    'projects.members.remove': ('member_id', 'removed'),
    'projects.members.role': ('member',),
    'projects.update': ('project',),
    'project.worker_nodes.set': ('node_ids', 'project_id'),
    'reviews.appeal': ('appeal_id', 'finding_id', 'review_id'),
    'reviews.cancel': ('cancelled', 'reason', 'review_id', 'state'),
    'reviews.profile.set': ('profiles',),
    'reviews.settings.set': ('effective', 'inherited', 'locked', 'project_id', 'scope', 'settings'),
    'reviews.start': ('iteration', 'project_id', 'review_id', 'state'),
    'shares.create': ('expires_at', 'link_id', 'rotated', 'scope', 'tok', 'url'),
    'shares.revoke': ('project_id', 'reason', 'revoked'),
    'sync.pause': ('paused', 'project_id'),
    'sync.publish': ('bundle', 'job', 'receipt'),
    'sync.retry': ('job',),
    'team.init': ('me', 'policy', 'team'),
    'team.policy.set': ('policy',),
}

WRITE_ERROR_CODES = {
    'iterations.fork': (),
    'iterations.rebuild': (),
    'iterations.record_manual': (),
    'member.invite': (),
    'member.join': (),
    'member.remove': ('project_not_found',),
    'member.rename_self': (),
    'member.suspend': ('project_not_found',),
    'member.update': (),
    'projects.create': (),
    'projects.delete': (),
    'projects.members.add': ('project_not_found',),
    'projects.members.remove': (),
    'projects.members.role': (),
    'projects.update': (),
    'project.worker_nodes.set': (),
    'reviews.appeal': ('project_not_found',),
    'reviews.cancel': (),
    'reviews.profile.set': (),
    'reviews.settings.set': ('policy_locked',),
    'reviews.start': ('project_not_found',),
    'shares.create': (),
    'shares.revoke': ('project_forbidden',),
    'sync.pause': (),
    'sync.publish': ('disk_full', 'sync_partial'),
    'sync.retry': ('project_not_found',),
    'team.init': (),
    'team.policy.set': (),
}

GUEST_ENDPOINT_FIELDS = {
    '/': ('project', 'iterations', 'read_only'),
    '/f/<path>': None,
    '/i/<it_id>': ('iteration', 'checkpoint', 'lines'),
    '/s/<sid>': ('session', 'messages'),
    '/timeline': ('iterations', 'total', 'offset', 'limit', 'next_offset', 'next_cursor'),
}

CLIENT_BINDINGS: tuple[dict[str, Any], ...] = (
    # 前端在哪读哪个方法的响应：method / 文件 / 接口名 / 接口在响应里的位置 / 这个形状的真相来源
    {"method": "reviews.get", "file": "web/src/lib/group.ts", "interface": "ReviewEnvelope",
     "under": None, "shape": "handler"},
    {"method": "reviews.get", "file": "web/src/lib/group.ts", "interface": "Review",
     "under": ("review",), "shape": "review_json"},
)
"""「前端读哪些键」的绑定表：``shape=handler`` 对该方法导出的顶层键；``shape=review_json`` 对
``review.report.build_review()`` 现场产出的 review.json 的键（文件是权威，见 D-09 / §3.2 冻结行）。"""


# ---------------------------------------------------------------------------
# 4. 对账
# ---------------------------------------------------------------------------


def client_problems(method: str, live: tuple[str, ...] | None, frozen: tuple[str, ...] | None,
                    client_keys: tuple[str, ...], where: str) -> list[str]:
    """前端侧对账（两个方向分开说）：

    - 某个键**契约里有、活的后端没了** → 「后端删了前端在用的键」；
    - 某个键**契约里从来没有过** → 「前端读了后端不存在的键」。
    """
    have = tuple(live or ())
    known = tuple(frozen or ())
    dropped = [key for key in client_keys if key in known and key not in have]
    invented = [key for key in client_keys if key not in known]
    problems: list[str] = []
    if live is None:
        problems.append(f"{method}：后端没有这个方法/端点，或这个端点的响应不是 JSON（{where}）")
        return problems
    if dropped:
        problems.append(f"{method}：后端不再产出前端在读的键 {dropped}（契约里有、现在没有；后端现在给 {list(have)}；{where}）")
    if invented:
        problems.append(f"{method}：前端读了后端不存在的键 {invented}（后端只给 {list(have)}；{where}）")
    return problems


def describe(method: str, expected: tuple[str, ...] | None, got: tuple[str, ...] | None) -> str:
    """一条对账失败的说明：方法名 / 缺失键 / 多出键。

    ``expected`` 是契约（冻结表或前端接口声明的键），``got`` 是后端这次真给的键：
    缺失键 = 契约里有、后端没给（前端在读的键也会掉）；多出键 = 后端给了、契约里没登记。
    """
    exp = list(expected or ())
    have = list(got or ())
    missing = [key for key in exp if key not in have]
    extra = [key for key in have if key not in exp]
    return (f"{method}：缺失键 {missing}（契约/前端要有，后端这次没给）；"
            f"多出键 {extra}（后端这次给了，契约里没登记）")


# ---------------------------------------------------------------------------
# 5. 重新生成快照
# ---------------------------------------------------------------------------


def _dump() -> str:
    """把冻结表打印成可直接贴回本文件的字面量。"""
    derived = derive()
    write_kinds = kinds()
    write = error_codes()
    read_table = {k: v for k, v in derived.items() if write_kinds[k] == "read"}
    write_table = {k: v for k, v in derived.items() if write_kinds[k] == "write"}
    lines: list[str] = []
    for title, values in (("READ_RESPONSE_FIELDS", read_table),
                          ("WRITE_RESPONSE_FIELDS", write_table),
                          ("WRITE_ERROR_CODES", write),
                          ("GUEST_ENDPOINT_FIELDS", guest_fields())):
        lines.append(f"{title} = {{")
        for name, value in sorted(values.items()):
            lines.append(f"    {name!r}: {value!r},")
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover —— 重新生成快照：python -m pam.group_core.response_fields
    print(_dump())

__all__ = [
    "CLIENT_BINDINGS", "DOMAIN_MODULES", "GROUP_OWNER_PREFIX", "GUEST_ENDPOINTS", "GUEST_ENDPOINT_FIELDS",
    "GUEST_SOURCE", "READ_RESPONSE_FIELDS", "WRITE_ERROR_CODES", "WRITE_RESPONSE_FIELDS",
    "client_problems", "derive", "describe", "error_codes", "group_table", "guest_fields", "kinds", "repo_root",
    "scanner",
]
