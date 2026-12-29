# 一个数据目录一个 Core（T-084，docs/design/one-core.md）：单实例锁在启动恢复之前、serve / daemon 互斥、
# Core 在跑时命令行经本机回环请它执行（不自己开 App、不跑恢复）、命令行发的事件 Core 里的观察者收得到。
from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam import cli, cli_local
from pam.app import App
from pam.runtime.core_lock import CoreLock, Held, holder, read_info
from pam.entry.gateway import Gateway


def test_second_holder_is_refused_with_pid(tmp_path):
    a = CoreLock.try_acquire(tmp_path, role="serve", cmd="serve")
    try:
        with pytest.raises(Held) as e:
            CoreLock.try_acquire(tmp_path, role="daemon", cmd="daemon")
        assert e.value.info["pid"] > 0 and e.value.info["role"] == "serve"
        assert holder(tmp_path)["role"] == "serve"
    finally:
        a.release()
    assert holder(tmp_path) is None
    b = CoreLock.try_acquire(tmp_path, role="daemon")
    b.release()


def test_acquire_waits_only_for_stopping_or_cli(tmp_path):
    a = CoreLock.try_acquire(tmp_path, role="serve")
    slept = []
    with pytest.raises(Held):  # 在正常跑的 Core：不等，直接说
        CoreLock.acquire(tmp_path, role="serve", wait_s=5, sleep=slept.append)
    assert slept == []
    a.update(stopping=True)  # 正在退出：等它
    calls = []

    def sleep(s):
        calls.append(s)
        if len(calls) == 2:
            a.release()

    lock = CoreLock.acquire(tmp_path, role="serve", wait_s=30, sleep=sleep)
    assert len(calls) == 2 and lock.info["role"] == "serve"
    lock.release()


@pytest.mark.parametrize("cmd", ["serve", "daemon"])
def test_second_core_says_who_and_does_not_touch_db(tmp_path, cmd, capsys):
    d = tmp_path / "pam"
    first = CoreLock.try_acquire(d, role="serve", cmd="serve")
    try:
        assert cli.main(["--data-dir", str(d), cmd]) == 3
    finally:
        first.release()
    err = capsys.readouterr().err
    assert f"已经有一个 Core 在跑（pid {first.info['pid']}）" in err
    assert not (d / "pam.db").exists() and not (d / "config.toml").exists()


def test_only_core_runs_startup_recovery(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(App, "init", lambda self, recover=True: seen.append(recover))

    async def noop(app, a):
        assert holder(app.cfg.data_dir)["role"] == ("daemon" if a.cmd == "daemon" else "cli")

    monkeypatch.setitem(cli.HANDLERS, "daemon", noop)
    monkeypatch.setitem(cli.HANDLERS, "init", noop)
    d = str(tmp_path / "pam")
    assert cli.main(["--data-dir", d, "init"]) == 0
    assert cli.main(["--data-dir", d, "daemon"]) == 0
    assert seen == [False, True]
    assert holder(d) is None and read_info(tmp_path / "pam") == {}


def test_cli_hands_off_to_running_core(tmp_path, monkeypatch):
    d = tmp_path / "pam"
    core = CoreLock.try_acquire(d, role="serve", cmd="serve")
    core.serve_ready(18999)
    got = {}

    def run(info, argv, secret=None):
        got.update(info=info, argv=argv, secret=secret)
        return 0

    monkeypatch.setattr(cli_local, "run", run)
    monkeypatch.setattr(App, "open", classmethod(lambda *a, **k: pytest.fail("Core 在跑时命令行不该自己开 App")))
    try:
        assert cli.main(["--data-dir", str(d), "pair", "--link-only"]) == 0
        monkeypatch.setattr("sys.stdin", __import__("io").StringIO("a-new-claim-secret-0123456789\n"))
        assert cli.main(["--data-dir", str(d), "owner", "set-claim", "--stdin"]) == 0
    finally:
        core.release()
    assert got["info"]["port"] == 18999 and got["info"]["token"]
    assert got["argv"][-3:] == ["owner", "set-claim", "--stdin"] and got["secret"] == "a-new-claim-secret-0123456789"


async def _frames(app, argv, secret=None):
    return [f async for f in cli_local.run_in_core(app, argv, secret)]


async def test_cli_in_core_runs_in_core_and_observers_see_events(app):
    from pam.store.events import TASKS_UPDATED

    job = app.tasks.create("天气", "看看天气", "daily@09:00")["job_id"]
    seen = []
    app.bus.observe(lambda ev: seen.append(ev["payload"]) if ev["event"] == TASKS_UPDATED else None)  # Core 进程里的同步观察者
    fr = await _frames(app, ["tasks", "delete", job])
    assert fr[-1] == {"exit": 0}
    assert any(f"已删除 {job}" in f.get("out", "") for f in fr)
    assert {"job_id": job, "change": "deleted"} in seen


async def test_cli_in_core_pair_and_refuses_second_core(app):
    fr = await _frames(app, ["pair", "--link-only"])
    assert fr[-1] == {"exit": 0} and "familiar://join" in "".join(f.get("out", "") for f in fr)
    fr = await _frames(app, ["serve"])
    assert fr == [{"exit": 3, "error": "已经有一个 Core 在跑，这条命令不能在它旁边再起"}]
    fr = await _frames(app, ["owner", "set-claim"])  # 在 Core 里不读 Core 的 stdin
    assert fr[-1]["exit"] == 1 and "没有读到 claim 密钥" in fr[-1]["error"]
    fr = await _frames(app, ["owner", "set-claim"], secret="a-claim-secret-0123456789")
    assert fr[-1] == {"exit": 0} and app.auth.claim_pending()
    fr = await _frames(app, ["owner", "set-claim"], secret="short")  # npx @yoliyoli/familiar owner set-claim 走的就是这条：太短回错误、原来那条 claim 不变
    assert fr[-1]["exit"] == 1 and "至少 16" in fr[-1]["error"] and app.auth.claim_pending()


async def test_cli_chat_queues_when_session_busy(app, monkeypatch):
    """主聊天名额已满时，命令行返回排队回执。"""
    from conftest import hold_turn
    from pam.model import concurrency

    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
    sid = app.session_store.main_session_id()
    blocker = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, sid, blocker)
    try:
        fr = await _frames(app, ["chat", "你好"])
    finally:
        app.agent.turns.finish(holder, "cancelled")
        blocker.cancel()
    assert fr[-1] == {"exit": 0} and "排在" in "".join(f.get("out", "") for f in fr)
    row = app.db.one("SELECT text, status, meta FROM hybrid_inputs WHERE session_id=? ORDER BY rowid DESC LIMIT 1", (sid,))
    assert row["text"] == "你好" and row["status"] == "queued" and json.loads(row["meta"])["input"] == {"origin": "user", "via": "cli"}


async def test_cli_tasks_run_refuses_when_already_running(app, monkeypatch):
    monkeypatch.setattr(app.tasks, "claim_run", lambda job_id, source: None)
    fr = await _frames(app, ["tasks", "run", "job_x"])
    assert fr[-1]["exit"] == 1 and "正在运行" in fr[-1]["error"]


async def test_local_cli_endpoint_needs_token_and_streams(app, tmp_path):
    gw = Gateway(app, tmp_path)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    try:
        r = await c.post("/v1/local/cli", json={"argv": ["pair", "--link-only"]})
        assert r.status == 403  # 没起本机回环口令（不是经 pam serve 拿锁起的）
        app.local_token = "tok-123"
        r = await c.post("/v1/local/cli", json={"argv": ["pair", "--link-only"]}, headers={cli_local.HEADER: "wrong"})
        assert r.status == 403
        r = await c.post("/v1/local/cli", json={"argv": ["pair", "--link-only"]}, headers={cli_local.HEADER: "tok-123", "X-Pam-Via": "relay"})
        assert r.status == 403  # 经隧道转进来的不收
        info = {"port": c.server.port, "token": "tok-123"}
        code = await asyncio.to_thread(cli_local.run, info, ["pair", "--link-only"])
        assert code == 0
        r = await c.post("/v1/local/cli", json={"argv": ["pair", "--link-only"]}, headers={cli_local.HEADER: "tok-123"})
        lines = [json.loads(x) for x in (await r.text()).splitlines() if x]
        assert lines[-1] == {"exit": 0} and "familiar://join" in lines[0]["out"]
    finally:
        await c.close()
