# pam setup（cli_setup.py）：经回环调正在运行的 Core 已有的 models.* RPC；Core 没在跑时说清楚；输出给人和 AI 助手看得懂。
# B10-003：有 core.json 的本机回环口令就优先交给 Core 自己跑（X-Pam-Local），不看 [auth] auto_login。
import asyncio
import json
import os
import socket

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam import cli_local, cli_setup
from pam.cli import build_parser
from pam.entry.gateway import Gateway, wire_gateway
from pam.runtime.core_lock import INFO_NAME
from conftest import gw_tasks


@pytest.fixture
async def port(app, tmp_path):
    (tmp_path / "webdist").mkdir()
    gw = Gateway(app, tmp_path / "webdist")
    wire_gateway(gw)
    c = TestClient(TestServer(gw.make_app(), host="127.0.0.1"))
    await c.start_server()
    (app.cfg.data_dir / INFO_NAME).write_text(
        json.dumps({"pid": os.getpid(), "role": "serve", "port": c.port, "token": app.local_token}), encoding="utf-8")
    yield c.port
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


async def test_status_calls_running_core_and_lists_sources(app, port, capsys):
    ns = build_parser().parse_args(["--data-dir", str(app.cfg.data_dir), "setup", "--json", "status"])
    assert await asyncio.to_thread(cli_setup.main, ns) == 0
    res = json.loads(capsys.readouterr().out)
    assert "sources" in res and "usable" in res


async def test_unknown_method_says_upgrade(app, port, monkeypatch, capsys):
    # 只替换命令要请求的方法名，仍由真实网关鉴权并返回 unknown_method。
    monkeypatch.setattr(cli_setup, "call_of", lambda a: ("models.no_such_thing", {}))
    ns = build_parser().parse_args(["--data-dir", str(app.cfg.data_dir), "setup", "status"])
    assert await asyncio.to_thread(cli_setup.main, ns) == 1
    err = capsys.readouterr().err
    assert "models.no_such_thing" in err and "升级 Core" in err
    # 测试进程同时扮演服务端和终端，另验跨进程返回帧，防止误把服务端 stderr 当成用户收到的错误。
    frames = [frame async for frame in cli_local.run_in_core(app, cli_setup.argv_of(ns), None)]
    assert frames[-1] == {"exit": 1, "error": err.strip()}


async def test_loopback_without_credentials_is_rejected(app, port):
    assert app.cfg.auto_login
    with pytest.raises(cli_setup.SetupError, match="HTTP 401") as exc:
        await cli_setup.rpc(port, [("models.list", {})])
    assert "--data-dir" in str(exc.value) and "关了免登录" not in str(exc.value)


async def test_core_not_running_is_explained():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    free = s.getsockname()[1]
    s.close()
    with pytest.raises(cli_setup.SetupError, match="没在运行"):
        await cli_setup.rpc(free, [("models.list", {})])


def test_show_autosetup_and_adopt_are_readable():
    eng = {"name": "Ollama", "base_url": "http://192.168.1.20:11434", "model": "qwen3:8b", "where": "lan", "registered": False, "state": "running"}
    t = cli_setup.show("autosetup", {}, {"status": "choose", "candidates": [eng], "reason": ""})
    assert "pam setup adopt" in t and "http://192.168.1.20:11434" in t and "qwen3:8b" in t
    t = cli_setup.show("autosetup", {}, {"status": "ok", "adopted": {"name": "Ollama", "model": "qwen3:8b", "base_url": "http://127.0.0.1:11434"}})
    assert t.startswith("已接上")
    t = cli_setup.show("adopt", {}, {"saved": False, "error": "这个地址上没有找到在运行的模型引擎", "checks": []})
    assert "没登记上" in t and "没有找到" in t


def test_argv_of_round_trips_every_documented_command():
    """回环口令那条路只认 argv：把解析好的参数还原回去，解析结果必须一模一样（命令名 / 子操作 / 各自的开关）。"""
    for argv in (["setup", "status"], ["setup", "discover", "--lan"], ["setup", "autosetup", "--lan"],
                 ["setup", "adopt", "http://127.0.0.1:11434", "--model", "qwen3:8b"],
                 ["--data-dir", "/tmp/x", "setup", "--json", "status"]):
        a = build_parser().parse_args(argv)
        again = build_parser().parse_args(cli_setup.argv_of(a))
        got = lambda n: (n.cmd, n.op, n.json, getattr(n, "lan", None), getattr(n, "base_url", None), getattr(n, "model", None), n.port)  # noqa: E731
        assert got(again) == got(a)


def test_no_core_json_means_fall_back_to_login(tmp_path):
    """没有 <数据目录>/core.json（Core 没在跑 / 老版本没写）→ 不接管，退回本机免登录那条路。"""
    ns = build_parser().parse_args(["--data-dir", str(tmp_path), "setup", "status"])
    assert cli_setup.run_via_local(ns) is None


@pytest.mark.cfg(auto_login=False)
async def test_setup_runs_in_core_via_local_token(app, port, capsys):
    """本机口令独立于免登录开关，错误口令不能当作登录成功。"""
    a = build_parser().parse_args(["--data-dir", str(app.cfg.data_dir), "setup", "status"])
    assert await asyncio.to_thread(cli_setup.main, a) == 0
    out = capsys.readouterr().out
    assert out.startswith("Core 在运行") and "模型：" in out
    (app.cfg.data_dir / INFO_NAME).write_text(
        json.dumps({"pid": os.getpid(), "role": "serve", "port": port, "token": "stale"}), encoding="utf-8")
    assert await asyncio.to_thread(cli_setup.main, a) == 1
    assert "HTTP 403" in capsys.readouterr().err


def test_parser_accepts_documented_commands():
    p = build_parser()
    for argv in (["setup", "status"], ["setup", "discover", "--lan"], ["setup", "autosetup", "--lan"],
                 ["setup", "adopt", "http://127.0.0.1:11434", "--model", "qwen3:8b"], ["--data-dir", "/tmp/x", "setup", "--json", "status"]):
        a = p.parse_args(argv)
        assert a.cmd == "setup"
