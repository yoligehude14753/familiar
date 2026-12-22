# 沙箱 / 资源限额被环境变量关掉时不再静默：pam serve 启动日志记一条「沙箱已关」，core.status 带 sandbox_off（开发者选项显示）（T-200）。
import asyncio
import inspect

import pytest

from pam.entry import status_rpc
from pam.entry import gateway
from pam.runtime import procs
from pam.entry.rpc import Rpc

SWITCHES = procs.SANDBOX_SWITCHES


@pytest.fixture
def all_on(monkeypatch):
    for k in SWITCHES:
        monkeypatch.delenv(k, raising=False)


def test_all_on_reports_nothing(all_on, monkeypatch):
    assert procs.sandbox_off() == []
    monkeypatch.setenv("PAM_EXEC_BWRAP", "1")
    assert procs.sandbox_off() == []


def test_each_switch_set_to_zero_is_reported(all_on, monkeypatch):
    monkeypatch.setenv("PAM_EXEC_BWRAP", "0")
    monkeypatch.setenv("PAM_BROWSER_SANDBOX", "0")
    assert procs.sandbox_off() == ["PAM_EXEC_BWRAP=0", "PAM_BROWSER_SANDBOX=0"]
    for k in SWITCHES:
        monkeypatch.setenv(k, "0")
    assert procs.sandbox_off() == [f"{k}=0" for k in SWITCHES]


async def test_core_status_carries_sandbox_off(app, all_on, monkeypatch):
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    status_rpc.prime_relay(app)  # 不去探测模型 provider
    assert (await r.call("core.status", {}))["sandbox_off"] == []
    monkeypatch.setenv("PAM_RESOURCE_LIMITS", "0")
    assert (await r.call("core.status", {}))["sandbox_off"] == ["PAM_RESOURCE_LIMITS=0"]


@pytest.mark.parametrize("off", [False, True])
def test_startup_log_says_sandbox_off(all_on, monkeypatch, caplog, off):
    if off:
        monkeypatch.setenv("PAM_EXEC_BWRAP", "0")
    with caplog.at_level("WARNING", logger="pam.entry.gateway"):
        gateway.log_sandbox_off()
    said = [x.getMessage() for x in caplog.records if "沙箱已关" in x.getMessage()]
    assert said == (["沙箱已关：PAM_EXEC_BWRAP=0（环境变量关掉的，命令和浏览器少了这层保护）"] if off else [])


def test_serve_logs_it_once_ports_are_up():
    svc = {s.name: s for s in gateway.services()}
    assert svc["gateway.ready"].after == ("gateway.sites", "gateway.lan") and "log_sandbox_off()" in inspect.getsource(gateway._ready)  # lan 首拍先落定
