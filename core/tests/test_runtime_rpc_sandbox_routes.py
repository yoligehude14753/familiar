# test.* 三条评测沙箱路由的**注册闸**（B2-test-routes）：把 entry/runtime_rpc.py 的
# test.reset_case / test.set_clock / test.world_seed 从「无条件注册」改成「按显式开关注册」。
#
# 为什么：无条件注册时这三条在**产品进程**的方法表里也在（proto/methods.json 可见），只靠 handler 里查
# PAM_TEST_MODE 挡——调用得到 forbidden，等于对外承认「这个方法存在，只是你没权限」。评审结论是改成
# 「不设开关就根本不登记」：调用走「没有方法」那条路（unknown_method），与 enterprise 版 / 无 Group 变体同一口径。
#
# 覆盖三种组合，断言的是**方法表本身**（Rpc 的 Route 表，就是 proto/methods.json 的来源），不发一个字节、不起服务：
#   ① 两个变量都不设   → 三条都不在表里，调用 unknown_method；
#   ② 只有 PAM_TEST_MODE=1   → 在表里，调用真跑（执行闸与注册闸同一个变量）；
#   ③ 只有 PAM_EVAL_SANDBOX=1 → 在表里（注册闸单开），调用仍 forbidden（**双闸的第二道没被拆掉**）。
# 另加一条：proto/methods.json / methods.nogroup.json 里这三条带 sandbox_only，且没有别的条目带它。
#
# 装配方式跟 test_route_table.py 一样（同一份 app 夹具 + Rpc(app, background=...)）：注册闸读的是建表那一刻的
# 环境变量，所以三种组合各建一次 Rpc 就够。conftest 默认给 PAM_EVAL_SANDBOX=1（测试进程就是沙箱装置），
# 要测「产品进程没有这个方法」的用例自己 delenv 两个变量。
# 跑：core/.venv/bin/python -m pytest core/tests/test_runtime_rpc_sandbox_routes.py -q
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pam.base.rpc_base import RpcError
from pam.entry import runtime_rpc
from pam.entry.rpc import Rpc

# 不写 module 级 asyncio 标记：pyproject 里 asyncio_mode = "auto"（async 用例自动跑），而这个文件还有两个同步用例。

# 三条沙箱路由（名字写死是刻意的：改名字就该连方法和契约表一起改，这里当钉子）
SANDBOX_METHODS = ("test.reset_case", "test.set_clock", "test.world_seed")
CONTROL_METHOD = "runtime.status"  # 对照：同一个域里的产品方法，三种组合下都必须在（不许把整个域关掉）
ROOT = Path(__file__).resolve().parents[2]


def _rpc(app) -> Rpc:
    """整张方法表重新装配一次：与起核走同一条路（entry/rpc.py 的 DOMAINS → runtime_rpc.routes(app)）。"""
    return Rpc(app, background=lambda c: None)


def _off(monkeypatch) -> None:
    """产品进程的样子：两个开关都没有（conftest 会预设 PAM_EVAL_SANDBOX=1，所以这里必须显式删）。"""
    monkeypatch.delenv(runtime_rpc.TEST_MODE_ENV, raising=False)
    monkeypatch.delenv(runtime_rpc.EVAL_SANDBOX_ENV, raising=False)


def _registered(app) -> set[str]:
    """域模块自己给出的登记名单（不经过 Rpc）：闸就写在 runtime_rpc.routes(app) 里，这里直接看它。"""
    return {r.name for r in runtime_rpc.routes(app)}


async def test_no_switch_registers_nothing(app, monkeypatch):
    """① 两个变量都不设：三条都不在方法表里 —— 产品进程就是这样。"""
    _off(monkeypatch)
    assert _registered(app).isdisjoint(SANDBOX_METHODS), "不设开关时 runtime_rpc.routes() 不该给出沙箱路由"
    names = set(_rpc(app).route_names())
    missing = set(SANDBOX_METHODS) - names
    assert missing == set(SANDBOX_METHODS), f"不设开关时这几条不该进方法表：{sorted(set(SANDBOX_METHODS) & names)}"
    assert CONTROL_METHOD in names, "同一个域里的产品方法必须还在（别把 runtime.* 一起关掉）"


async def test_no_switch_call_is_unknown_method_not_forbidden(app, monkeypatch):
    """① 续：调用得到「方法不存在」（unknown_method），不是 forbidden —— 不承认这个方法存在。"""
    _off(monkeypatch)
    r = _rpc(app)
    for method in SANDBOX_METHODS:
        with pytest.raises(RpcError) as e:
            await r.call(method, {}, None)
        assert e.value.code == "unknown_method", f"{method} 在没开开关时必须回 unknown_method，实际 {e.value.code}"


async def test_test_mode_registers_and_runs(app, monkeypatch):
    """② 只有 PAM_TEST_MODE=1：在表里，并且真能跑（执行闸与注册闸同一个变量，双闸的第一道本来就在）。"""
    _off(monkeypatch)
    monkeypatch.setenv(runtime_rpc.TEST_MODE_ENV, "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-09T09:00:00")  # 让 handler 的写入由 monkeypatch 收尾，不留给后面的用例
    assert set(SANDBOX_METHODS) <= _registered(app)
    r = _rpc(app)
    assert set(SANDBOX_METHODS) <= set(r.route_names())
    got = await r.call("test.set_clock", {"now": "2026-12-10T09:00:00"}, None)
    assert got["ok"] is True and got["now"] == "2026-12-10T09:00:00"


async def test_eval_sandbox_registers_but_execution_still_needs_test_mode(app, monkeypatch):
    """③ 只有 PAM_EVAL_SANDBOX=1：路由在方法表里（注册闸单开），调用仍 forbidden —— 双闸的第二道没被拆掉。"""
    _off(monkeypatch)
    monkeypatch.setenv(runtime_rpc.EVAL_SANDBOX_ENV, "1")
    assert set(SANDBOX_METHODS) <= _registered(app)
    r = _rpc(app)
    assert set(SANDBOX_METHODS) <= set(r.route_names())
    for method in SANDBOX_METHODS:
        with pytest.raises(RpcError) as e:
            await r.call(method, {}, None)
        assert e.value.code == "forbidden", f"{method} 只开注册闸时必须回 forbidden，实际 {e.value.code}"


def test_registered_routes_carry_the_sandbox_marker(app, monkeypatch):
    """登记的那三条 Route 自己带 sandbox_only=True：契约表里那个标记的源头就是它（导出器直接取 Route）。"""
    _off(monkeypatch)
    monkeypatch.setenv(runtime_rpc.EVAL_SANDBOX_ENV, "1")
    marked = {r.name: r.sandbox_only for r in runtime_rpc.routes(app) if r.sandbox_only}
    assert set(marked) == set(SANDBOX_METHODS), f"标了 sandbox_only 的路由不对：{sorted(marked)}"


def test_methods_json_marks_exactly_these_and_keeps_the_entries():
    """契约表：这三条**留着**（不要直接删），但带 sandbox_only；别的条目一律不带（标记不许扩散）。"""
    for filename in ("methods.json", "methods.nogroup.json"):
        entries = json.loads((ROOT / "proto" / filename).read_text(encoding="utf-8"))["methods"]
        marked = {e["name"] for e in entries if e.get("sandbox_only")}
        assert marked == set(SANDBOX_METHODS), f"{filename} 里标 sandbox_only 的条目不对：{sorted(marked)}"
