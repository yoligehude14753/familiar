# agent 工具 setup（pam.tools.setup，docs/design/onboarding.md §3.2）：让模型帮用户把这台机器配好。
# 覆盖：哪些动作要用户确认（程序强制）、status 的逐项结论、connect / test / tune、读日志、起停引擎的命令只从探测结果来、
# 用户的话像在说配置时预加载这一组。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import re

import pytest

from pam.base import design
from pam.model import engines
from pam.tools import setup as setup_tools
from pam.base.tool_api import ToolContext, bind
from test_engines import FakeEngine, _rpc, app, fleet, user_sources  # noqa: F401 —— 同一套假引擎和夹具

CTX = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


@pytest.fixture(autouse=True)
def _no_background(monkeypatch):
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: coro.close())


def tool(app, action: str):  # noqa: F811
    return bind(app.tools.get("setup"), action)


async def call(app, action: str, **a):  # noqa: F811
    ctx = CTX if action != "module" else ToolContext(session_id="main", turn={"input_id": app.session_store.add_message("main", "user", "把它关了")}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)  # 开关功能要有本轮用户的消息（来源校验）
    return await tool(app, action).handler(app, ctx, {"action": action, **a})


def approval(app, action: str, **a) -> str:  # noqa: F811
    t = tool(app, action)
    return t.approval_fn(app, {"action": action, **a}) if t.approval_fn else t.approval


def test_dangerous_actions_always_ask_and_reads_never_do(app):  # noqa: F811
    for op in ("install", "upgrade", "start", "stop", "restart"):
        assert approval(app, "engine", op=op, engine="ollama") == "ask"  # 装软件、改系统服务：每次都要他确认
    assert approval(app, "engine", op="plan") == "never"
    assert approval(app, "entry", op="relay_on") == "ask" and approval(app, "entry", op="relay_off") == "ask"
    assert approval(app, "entry", op="get") == "never" and approval(app, "entry") == "never"
    assert approval(app, "connect", base_url="http://127.0.0.1:11434/v1") == "never"  # 自己机器 / 局域网的引擎直接接
    assert approval(app, "connect", base_url="http://192.168.1.20:8000/v1") == "never"
    assert approval(app, "connect", base_url="https://api.example.com/v1") == "ask"  # 对话会发到公网地址：要确认
    for act in ("status", "probe", "logs", "test", "tune", "module"):
        assert approval(app, act) == "never"
    t = app.tools.get("setup")
    assert not t.resident and t.audiences == frozenset({"chat", "side"})  # 懒加载；后台任务和子 agent 拿不到


async def test_status_then_connect_then_status(fleet, app):  # noqa: F811
    e = await fleet(FakeEngine("ollama", ["qwen2.5:7b"]))
    s = await call(app, "status")
    by = {c["item"]: c for c in s["checks"]}
    assert by["模型"]["result"] == "FAIL" and by["本机引擎"]["result"] == "PASS" and "Ollama 在运行（qwen2.5:7b）" in by["本机引擎"]["detail"]
    assert "有问题" in s["summary"]
    p = await call(app, "probe")
    assert p["engines"][0]["base_url"] == e.url + "/v1" and p["engines"][0]["registered"] is False
    r = await call(app, "connect", base_url=p["engines"][0]["base_url"])
    assert r["saved"] and r["ok"] and r["model"] == "qwen2.5:7b" and [c["id"] for c in r["checks"]] == ["reply", "tools", "json_schema", "vision"]
    s = await call(app, "status")
    by = {c["item"]: c for c in s["checks"]}
    assert by["模型"]["result"] == "PASS" and "Ollama（qwen2.5:7b）" in by["模型"]["detail"] and by["来源 Ollama"]["result"] == "PASS"
    assert s["sources"][0]["id"] == r["id"]


async def test_test_reports_each_check(fleet, app):  # noqa: F811
    e = await fleet(FakeEngine("ollama", ["qwen2.5:7b"]))
    assert "没有这个模型来源" in (await call(app, "test"))["error"]
    await call(app, "connect", base_url=e.url)
    r = await call(app, "test", level="basic")  # id 不给 = 正在用的
    assert r["ok"] and r["name"] == "Ollama" and {c["id"] for c in r["checks"]} == {"reply", "tools", "json_schema", "vision"}
    assert "level" in (await call(app, "test", level="deep"))["error"]


async def test_tune_source_options_survive_retest(fleet, app):  # noqa: F811
    e = await fleet(FakeEngine("ollama", ["qwen2.5:7b", "llama3.2:3b"]))
    sid = (await call(app, "connect", base_url=e.url))["id"]
    r = await call(app, "tune", max_tokens=2048, thinking=False)
    assert r["id"] == sid and r["retest"]["ok"] and len(r["done"]) == 2
    opts = user_sources(app)[0]["model_options"]
    assert opts["max_tokens"] == 2048 and opts["chat_template_kwargs"] == {"enable_thinking": False}
    assert app.cfg.model_options["src:" + sid]["max_tokens"] == 2048  # 真的会带进请求
    r = await call(app, "tune", id=sid, model="llama3.2:3b")
    assert "模型换成 llama3.2:3b" in r["done"] and user_sources(app)[0]["model"] == "llama3.2:3b"
    r = await call(app, "tune", id=sid, max_tokens=0)
    assert "max_tokens" not in user_sources(app)[0]["model_options"]
    assert "64 到 200000" in (await call(app, "tune", id=sid, max_tokens=5))["error"]
    assert "没有给要改的参数" in (await call(app, "tune"))["error"]


async def test_tune_refuses_model_that_fails_checks(fleet, app):  # noqa: F811
    e = await fleet(FakeEngine("ollama", ["qwen2.5:7b", "tiny"], notools=("tiny",)))
    await call(app, "connect", base_url=e.url)
    r = await call(app, "tune", model="tiny")
    assert "没有改" in r["error"] and user_sources(app)[0]["model"] == "qwen2.5:7b"


async def test_tune_order_and_enabled(fleet, app):  # noqa: F811
    a, b = await fleet(FakeEngine("ollama", ["qwen2.5:7b"]), FakeEngine("vllm", ["qwen3-8b"]))
    ia, ib = (await call(app, "connect", base_url=a.url))["id"], (await call(app, "connect", base_url=b.url))["id"]
    assert [s["id"] for s in user_sources(app)] == [ia, ib]
    await call(app, "tune", id=ib, first=True)
    assert [s["id"] for s in user_sources(app)] == [ib, ia]
    r = await call(app, "tune", id=ia, enabled=False)
    assert r["done"] == ["停用"] and "retest" not in r and not next(s for s in user_sources(app) if s["id"] == ia)["enabled"]


async def test_tune_global_knobs_take_effect_and_persist(app):  # noqa: F811
    r = await call(app, "tune", context_chars=48000, first_token_timeout_s=180)
    assert len(r["done"]) == 2 and "原来 默认" in r["done"][0] and "原来 " in r["done"][1]  # 带上原来的值，不满意能改回去
    assert design.policy("context").get("fit.max_chars") == 48000  # 下一轮就按这个裁
    assert app.cfg.first_token_timeout_s == 180
    assert "first_token_timeout_s = 180" in (app.cfg.data_dir / "config.toml").read_text()  # 重启后还在
    assert "原来 48000" in (await call(app, "tune", context_chars=0))["done"][0]
    assert "至少 8000" in (await call(app, "tune", context_chars=100))["error"]
    assert "10 到 900" in (await call(app, "tune", first_token_timeout_s=5))["error"]


async def test_logs_core_install_and_engine(app, monkeypatch):  # noqa: F811
    logs = app.cfg.data_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "core.log").write_text("\n".join(f"line {i} {'ERROR boom' if i % 10 == 0 else 'ok'}" for i in range(200)))
    r = await call(app, "logs", lines=5)
    assert r["text"].splitlines() == [f"line {i} ok" for i in range(195, 200)]
    r = await call(app, "logs", target="core", grep="error", lines=3)
    assert r["text"].splitlines() == ["line 170 ERROR boom", "line 180 ERROR boom", "line 190 ERROR boom"]
    assert "还没装过引擎" in (await call(app, "logs", target="install"))["error"]
    ran = []

    async def sh(*cmd, timeout=20):
        ran.append(list(cmd))
        return (0, "Nov 11 model loaded\nNov 11 OOM killed\n") if cmd[0] == "journalctl" else (1, "")

    monkeypatch.setattr(setup_tools, "_sh", sh)
    r = await call(app, "logs", target="unit:vllm.service", grep="oom")
    assert r["text"] == "Nov 11 OOM killed" and ran[0][:3] == ["journalctl", "-u", "vllm.service"]
    assert "没找到" in (await call(app, "logs", target="unit:bad name;rm -rf"))["error"]  # 单元名不合法：不拼进命令
    assert len(ran) == 1


async def test_engine_ops_use_commands_from_discovery_only(app, monkeypatch):  # noqa: F811
    ran = []

    async def sh(*cmd, timeout=20):
        ran.append(list(cmd))
        return 0, "ok"

    async def discover(app_, lan=False):
        return {"engines": [{"kind": "vllm", "name": "vLLM", "where": "local", "state": "stopped", "port": None, "base_url": "",
                             "start_cmd": "sudo systemctl start qwen-vllm.service", "model": None, "note": ""},
                            {"kind": "ollama", "name": "Ollama", "where": "local", "state": "stopped", "port": None, "base_url": "",
                             "start_cmd": "docker start my-ollama", "model": None, "note": ""}], "machine": {}}

    monkeypatch.setattr(setup_tools, "_sh", sh)
    monkeypatch.setattr(engines, "discover", discover)
    r = await call(app, "engine", op="start", engine="vllm")
    assert r["ok"] and ran[-1] == ["sudo", "-n", "systemctl", "start", "qwen-vllm.service"]
    r = await call(app, "engine", op="restart", engine="Ollama")
    assert ran[-1] == ["docker", "restart", "my-ollama"]
    assert "没找到引擎" in (await call(app, "engine", op="stop", engine="rm -rf /"))["error"] and len(ran) == 2  # 不认识的名字不执行任何命令
    assert "op 只能是" in (await call(app, "engine", op="exec", engine="vllm"))["error"]

    async def sudo_needs_password(*cmd, timeout=20):
        return 1, "sudo: a password is required"

    monkeypatch.setattr(setup_tools, "_sh", sudo_needs_password)
    r = await call(app, "engine", op="stop", engine="vllm")
    assert r["ok"] is False and "sudo systemctl stop qwen-vllm.service" in r["note"]  # 要密码：告诉他自己跑哪一条


async def test_engine_install_only_known_engines(app, monkeypatch):  # noqa: F811
    started = []
    async def fake_start(cmd, **kw):
        started.append(cmd)

    monkeypatch.setattr(setup_tools.subproc, "start", fake_start)
    assert "只会装 Strata 和 Ollama" in (await call(app, "engine", op="install", engine="vllm"))["error"] and not started
    r = await call(app, "engine", op="install", engine="ollama")
    assert r["started"] and started == [["bash", "-lc", "curl -fsSL https://ollama.com/install.sh | sh"]]
    assert "写法不对" in (await call(app, "engine", op="install", engine="strata", model="x; rm -rf /"))["error"] and len(started) == 1
    assert (app.cfg.data_dir / "logs" / "engine-install.log").is_file()


def test_start_command_parsing():
    f = setup_tools._from_start_cmd
    assert f("sudo systemctl start qwen35-vllm.service") == {"unit": "qwen35-vllm.service", "user": False}
    assert f("systemctl --user start strata.service") == {"unit": "strata.service", "user": True}
    assert f("docker start paper-ollama-18300") == {"container": "paper-ollama-18300"}
    assert f("") == {} and f("./run.sh") == {}


async def test_module_and_entry(app):  # noqa: F811
    mods = (await call(app, "module"))["modules"]
    assert any(m["id"] == "model_sources" for m in mods)
    assert app.modules.enabled("search")  # 关一个默认开、不用确认的：直接改（打开实验项要确认，见 test_module_switch）
    r = await call(app, "module", id="search", enabled=False)
    assert r["enabled"] is False and app.modules.enabled("search") is False and r["embed_token"]
    assert "没有模块" in (await call(app, "module", id="nope", enabled=True))["error"]
    e = await call(app, "entry")
    assert e["roster"] and "relay" in e and e["access"]
    assert "op 只能是" in (await call(app, "entry", op="pair"))["error"]  # 不给模型生成设备加入码的能力


# ---------- 装 Strata：后台跑 install_engine.sh，进度从日志读（proto/CONTRACT.md「装推理引擎」） ----------
FAKE_INSTALL = r"""#!/usr/bin/env bash
if [ "$1" = --plan ]; then echo '==> [detect] 检测'; echo '{"ok":true,"download_gb":69,"minutes":77,"text":"要下载约 69 GB"}'; exit 0; fi
echo '==> [detect] 检测显卡'; echo STEP:start:detect; echo STEP:done:detect
echo STEP:start:model
echo 'PROGRESS:{"step":"model","done_gb":3.0,"total_gb":69,"text":"已下 3.0 / 69 GB，当前 17.0 MB/s，还要约 73 分钟"}'
[ -f "$(dirname "$0")/hold" ] && sleep 30
if [ -f "$(dirname "$0")/fail" ]; then echo 'STEP:fail:model:strata install 没成功（退出码 3）：not enough disk'; exit 3; fi
echo STEP:done:model; echo STEP:start:wait; echo STEP:done:wait
"""


async def _settle(app, pid_wait=10.0):  # noqa: F811
    import asyncio

    _, pid = engines._install_files(app)
    for _ in range(int(pid_wait * 20)):
        if not engines._alive(pid):
            return
        await asyncio.sleep(0.05)


async def test_strata_install_runs_in_background_and_reports_progress(app, tmp_path, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from pam.base.rpc_base import RpcError

    script = tmp_path / "install_engine.sh"
    script.write_text(FAKE_INSTALL)
    monkeypatch.setattr(engines, "INSTALL_SCRIPT", script)
    assert (await call(app, "engine", op="progress"))["state"] == "idle"
    plan = await call(app, "engine", op="plan")
    assert plan["ok"] and plan["text"] == "要下载约 69 GB"  # 取最后一行 JSON，前面的步骤行不影响
    assert approval(app, "engine", op="progress") == "never" and approval(app, "engine", op="install", engine="strata") == "ask"

    (tmp_path / "hold").touch()
    r = await call(app, "engine", op="install", engine="strata")
    assert r["started"] and "progress" in r["note"]
    import asyncio

    for _ in range(100):
        p = await call(app, "engine", op="progress")
        if p["step"] == "model":
            break
        await asyncio.sleep(0.05)
    assert p["state"] == "running" and p["text"].startswith("已下 3.0 / 69 GB") and p["step_label"] == "下载引擎和模型"
    again = await app.rpc_call("models.engine_install", {})
    assert again["started"] is False and again["running"]  # 在装就不起第二个
    (tmp_path / "hold").unlink()
    _, pid = engines._install_files(app)
    import os
    import signal

    os.kill(int(pid.read_text()), signal.SIGTERM)  # 中途被结束：日志停在 model，没有 fail 行
    await _settle(app)
    p = await app.rpc_call("models.engine_progress", {})
    assert p["state"] == "failed" and "接着已经下好的部分继续" in p["text"]

    (tmp_path / "fail").touch()
    await app.rpc_call("models.engine_install", {})
    await _settle(app)
    p = await app.rpc_call("models.engine_progress", {})
    assert p["state"] == "failed" and "not enough disk" in p["error"] and p["step"] == "model"

    (tmp_path / "fail").unlink()
    await app.rpc_call("models.engine_install", {"model": "gyro-s"})
    await _settle(app)
    p = await app.rpc_call("models.engine_progress", {})
    assert p["state"] == "done" and p["text"] == "推理引擎装好了，正在接上"  # 只看最后一次安装，前面失败的不算
    log = (app.cfg.data_dir / "logs" / "engine-install.log").read_text()
    assert log.count(engines.RUN_MARK.strip()) == 3 and "--yes --model gyro-s" in log

    guest = SimpleNamespace(who={"platform": "web", "node_id": "drv-chat"}, platform="web")
    for m in ("models.engine_plan", "models.engine_install", "models.engine_progress"):
        with pytest.raises(RpcError) as e:
            await app._test_rpc.call(m, {}, guest)
        assert e.value.code == "forbidden"


async def test_strata_install_can_be_cancelled_and_resumes_watch_after_restart(app, tmp_path, monkeypatch):  # noqa: F811
    """T-324：装推理引擎能取消（整个进程组都停、按失败显示、可重试）；Core 重启时上次起的安装还在跑就接着盯。"""
    import asyncio

    script = tmp_path / "install_engine.sh"
    script.write_text(FAKE_INSTALL)
    monkeypatch.setattr(engines, "INSTALL_SCRIPT", script)
    assert (await app.rpc_call("models.engine_cancel", {}))["cancelled"] is False  # 没在装
    (tmp_path / "hold").touch()
    assert (await app.rpc_call("models.engine_install", {}))["started"]
    for _ in range(100):
        if (await app.rpc_call("models.engine_progress", {}))["step"] == "model":
            break
        await asyncio.sleep(0.05)
    _, pid = engines._install_files(app)
    pgid = int(pid.read_text())

    watched = []
    monkeypatch.setattr(engines.bg, "spawn", lambda coro, **kw: (watched.append(coro.cr_code.co_name), coro.close()))
    engines.attach(app)  # 模拟 Core 重启：还在装就接着盯
    assert "_watch_install" in watched

    r = await app.rpc_call("models.engine_cancel", {})
    assert r["cancelled"] and r["state"] == "failed" and r["step"] == "model"
    assert "已取消安装" in r["text"] and "接着下" in r["text"]
    import os

    def group_alive() -> bool:
        try:
            os.killpg(pgid, 0)
            return True
        except OSError:
            return False

    for _ in range(100):
        if not group_alive():
            break
        await asyncio.sleep(0.05)
    assert not group_alive(), "脚本和它起的子进程（sleep）都要停"
    watched.clear()
    engines.attach(app)
    assert "_watch_install" not in watched  # 没在装就不盯
    guest = __import__("types").SimpleNamespace(who={"platform": "web", "node_id": "drv-chat"}, platform="web")
    from pam.base.rpc_base import RpcError

    with pytest.raises(RpcError) as e:
        await app._test_rpc.call("models.engine_cancel", {}, guest)
    assert e.value.code == "forbidden"
