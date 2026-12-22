# X05 回调反转：作业账 / 运行环境 / 模块开关 / 关停 不再 import 手机代操和浏览器，而是由 App 装配时登记进低层的登记口。
# 每个登记口：登记后能用 / 没登记按「没有」、不抛错 / 重复登记同名覆盖；shutdown.on_exit 额外：一个抛异常不挡下一个、clear 后为空。
# 跑：uv run pytest tests/test_layer_callbacks.py
from __future__ import annotations

import asyncio

import pytest

from pam.jobs import delegated, run_center
from pam.entry import layer_wiring
from pam.runtime import shutdown
from pam.jobs import delegation
from pam.modules import halt
from pam.runtime import pools, reconcile


@pytest.fixture(autouse=True)
def _empty():
    layer_wiring.reset_all()
    yield
    layer_wiring.reset_all()


class Src:
    def __init__(self, tag="a"):
        self.tag, self.stopped = tag, []

    def items(self, app, sid):
        return [delegated.row("phone", "k1", self.tag, 1.0, "running")]

    def started_by_user(self, app, key):
        return True

    def mark_stopped(self, app, key, by):
        self.stopped.append((key, by))

    async def stop(self, app, key, why):
        if key != "k1":
            raise KeyError(key)
        return {"status": "stopped"}


class FakeApp:  # delegated.items 里别的种类都用 getattr 兜底
    class _Db:
        def one(self, *a, **k):
            return None

        def all(self, *a, **k):
            return []

    db = _Db()


def test_delegated_source_register_missing_override():
    app = FakeApp()
    assert delegated.items(app, "s") == []
    delegated.register_source("phone", Src("a"))
    assert [r["title"] for r in delegated.items(app, "s")] == ["a"]
    delegated.register_source("phone", Src("b"))
    assert [r["title"] for r in delegated.items(app, "s")] == ["b"]
    assert delegated.items(app, "s", phone=False) == []


@pytest.mark.asyncio
async def test_delegated_stop_by_registered_source():
    app = FakeApp()
    with pytest.raises(ValueError):
        await delegated.stop(app, "phone", "k1")
    src = Src()
    delegated.register_source("phone", src)
    assert await delegated.stop(app, "phone", "k1") == {"status": "stopped"}
    with pytest.raises(KeyError):
        await delegated.stop(app, "phone", "nope")


def test_dispatch_probe():
    assert delegation.dispatch_tier(None, "phone", "k") is None
    delegation.register_probe("phone", lambda key: 2 if key == "k" else None)
    assert delegation.dispatch_tier(None, "phone", "k") == 2
    assert delegation.dispatch_tier(None, "phone", "x") is None
    delegation.register_probe("phone", lambda key: 3)
    assert delegation.dispatch_tier(None, "phone", "k") == 3


def test_halter_register_missing_override():
    assert halt._phone(None, ["phone_control"], "why") == 0
    halt.register_halter("phone_control", lambda app, why: 1)
    halt.register_halter("phone_control", lambda app, why: 5)
    assert halt._phone(None, ["phone_control"], "why") == 5
    assert halt._phone(None, ["browser"], "why") == 0  # 这个模块没关就不停


def test_pool_counter():
    assert pools._used("browser_slots") == 0
    pools.register_counter("browser_slots", lambda: 3)
    pools.register_counter("browser_slots", lambda: 4)
    assert pools._used("browser_slots") == 4
    pools.register_counter("browser_slots", lambda: 1 / 0)
    assert pools._used("browser_slots") == 0  # 计数器坏了不抛错


def test_reconcile_scanner(tmp_path):
    assert reconcile._bases() is None
    assert reconcile._residue_files([], [], tmp_path, tmp_path, 0.0) == []  # 没登记：跳过这一类，不抛错

    class Spec:
        display_base = staticmethod(lambda: 10)
        vnc_base = staticmethod(lambda: 20)
        ws_base = staticmethod(lambda: 30)

    reconcile.register_scanner("browser", Spec())
    assert reconcile._bases() == (10, 20, 30)

    class Spec2(Spec):
        display_base = staticmethod(lambda: 11)

    reconcile.register_scanner("browser", Spec2())
    assert reconcile._bases() == (11, 20, 30)


def test_shutdown_on_exit(monkeypatch):
    calls: list[str] = []

    def bad():
        calls.append("bad")
        raise RuntimeError("x")

    def good():
        calls.append("good")

    shutdown._run_exit_hooks()  # 没登记：不抛错
    shutdown.on_exit(bad)
    shutdown.on_exit(good)
    shutdown.on_exit(good)  # 同一个函数只算一次
    shutdown._run_exit_hooks()
    assert calls == ["bad", "good"]
    shutdown.reset()  # 进程状态复位不清登记（gateway.serve 开头的 reset 在 App 装配之后）
    assert len(shutdown._exit_hooks) == 2
    shutdown.clear_exit_hooks()
    calls.clear()
    shutdown._run_exit_hooks()
    assert calls == []


def test_arm_calls_registered_hooks():
    hit, ex = [], []
    shutdown.on_exit(lambda: hit.append(1))
    t = shutdown.arm(0.01, exit=lambda c: ex.append(c))
    t.join(1)
    shutdown._armed = None
    assert hit == [1] and ex == [1]


def test_app_wires_all_seven(app):
    """起一个 App：七处登记都到位；端口基数在启动对账之前就有。"""
    assert "phone" in delegated._sources
    assert "phone" in delegation._probes
    assert "phone_control" in halt._halters
    assert "browser_slots" in pools._counters
    assert reconcile._bases() is not None
    assert shutdown._exit_hooks
    from pam.browser import runtime as br

    assert reconcile._bases() == (br.display_base(), br.vnc_base(), br.ws_base())


def test_phone_module_off_means_none(app):
    """手机代操没有任务（关着）：委派列表没有手机项、查不到派发档位、总览没有手机来源。"""
    assert [r for r in delegated.items(app, "main") if r["kind"] == "phone"] == []
    assert delegation.dispatch_tier(app, "phone", "nope") is None
    assert [r for r in run_center.delegated_rows(app) if r.get("kind") == "phone"] == []
