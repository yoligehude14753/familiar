"""load_test.py 的离线契约回归：不起 Core、不跑压测、不写 docs。"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

CORE = Path(__file__).resolve().parents[1]
SCRIPT = CORE / "scripts" / "load_test.py"


def _load():
    spec = importlib.util.spec_from_file_location("load_test_contract_target", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def isolated_core_state(tmp_path, monkeypatch):
    state = tmp_path / "state"
    tmp = tmp_path / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FAMILIAR_TEST_STATE", str(state))
    monkeypatch.setenv("FAMILIAR_TEST_TMP", str(tmp))
    return state


class _StopStart(RuntimeError):
    pass


def test_core_config_disables_sources_and_lan_and_removes_retired_compaction_keys(isolated_core_state):
    mod = _load()
    c = mod.Core(None)
    try:
        cfg = tomllib.loads((c.dir / "config.toml").read_text(encoding="utf-8"))
        assert cfg["sources"]["default_read"] is False
        assert cfg["sources"]["default_sync"] is False
        assert cfg["gateway"]["lan_auto"] is False
        assert cfg["gateway"]["relay_auto"] is False
        assert cfg["engines"]["autosetup"] is False
        assert tomllib.loads((c.dir / "design" / "policies" / "update.toml").read_text())["enabled"] is False
        assert "compaction_chars" not in cfg.get("agent", {})
        assert "compaction_keep_recent" not in cfg.get("agent", {})
    finally:
        mod.temp_core.cleanup(c.home)


def test_long_scenario_uses_current_compaction_policy_override(isolated_core_state, monkeypatch):
    mod = _load()
    captured = {}

    class CaptureCore(mod.Core):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            captured["core"] = self

        async def start(self):
            raise _StopStart()

    monkeypatch.setattr(mod, "Core", CaptureCore)
    with pytest.raises(_StopStart):
        asyncio.run(mod.scenario_long(SimpleNamespace(port=1), quick=True))
    c = captured.get("core")
    assert c is not None
    try:
        cfg = tomllib.loads((c.dir / "config.toml").read_text(encoding="utf-8"))
        assert "compaction_chars" not in cfg.get("agent", {})
        assert "compaction_keep_recent" not in cfg.get("agent", {})
        policy = c.dir / "design" / "policies" / "context.toml"
        assert policy.is_file(), "长会话应写 design/policies/context.toml 覆盖压缩配置"
        compaction = tomllib.loads(policy.read_text(encoding="utf-8"))["compaction"]
        assert 0 < compaction["trigger_ratio"] < 1
        assert 0 < compaction["keep_recent_ratio"] < 1
        assert 0 < compaction["summary_reserve_ratio"] < 1
        assert tomllib.loads(policy.read_text(encoding="utf-8"))["window"]["max_context_messages"] > 80
        kinds = tomllib.loads((policy.parent / "llm_kinds.toml").read_text(encoding="utf-8"))["kinds"]
        assert kinds["chat.compaction"]["require"] == ["json_schema"]
    finally:
        mod.temp_core.cleanup(c.home)


def test_core_child_env_isolates_home_and_pam_home(isolated_core_state, tmp_path, monkeypatch):
    mod = _load()
    outer = tmp_path / "outer-home"
    outer.mkdir()
    monkeypatch.setenv("HOME", str(outer))
    monkeypatch.setenv("PAM_RELAY_URL", "https://relay.example.invalid")
    c = mod.Core(None)
    orig_env_for = mod.temp_core.env_for
    captured = {}

    def spy(home, base=None, **extra):
        env = orig_env_for(home, base, **extra)
        captured.update(env)
        raise _StopStart()

    monkeypatch.setattr(mod.temp_core, "env_for", spy)
    try:
        with pytest.raises(_StopStart):
            asyncio.run(c.start())
    finally:
        if getattr(c, "log", None):
            c.log.close()
        mod.temp_core.cleanup(c.home)
    assert captured["PAM_HOME"] == str(c.dir)
    assert captured["HOME"] == str(c.dir)
    assert captured["HOME"] != str(outer)
    assert "PAM_RELAY_URL" not in captured


def test_real_doctor_env_isolates_home_and_pam_home(isolated_core_state, tmp_path, monkeypatch):
    mod = _load()
    outer = tmp_path / "outer-home"
    outer.mkdir()
    monkeypatch.setenv("HOME", str(outer))
    monkeypatch.setenv("PAM_RELAY_URL", "https://relay.example.invalid")
    c = mod.Core(None, real=True)
    orig_env_for = mod.temp_core.env_for
    seen = {}

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kwargs):
        seen.update(kwargs.get("env") or {})
        return Done()

    def spy(home, base=None, **extra):
        env = orig_env_for(home, base, **extra)
        if "LOAD_STATS" in extra:
            raise _StopStart()
        return env

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.temp_core, "env_for", spy)
    try:
        with pytest.raises(_StopStart):
            asyncio.run(c.start())
    finally:
        if getattr(c, "log", None):
            c.log.close()
        mod.temp_core.cleanup(c.home)
    assert seen["PAM_HOME"] == str(c.dir)
    assert seen["HOME"] == str(c.dir)
    assert seen["HOME"] != str(outer)
    assert "PAM_RELAY_URL" not in seen


def test_default_output_dir_is_unique_and_not_docs():
    mod = _load()
    a, b = mod.default_output_dir(), mod.default_output_dir()
    assert a != b
    assert (mod.ROOT.parent / "docs") not in a.parents
    assert (mod.ROOT.parent / ".familiar-bench" / "load-test") in a.parents


def test_write_report_fresh_dir_does_not_merge_old_json_or_touch_docs(tmp_path):
    mod = _load()
    out = tmp_path / "run"
    out.mkdir()
    (out / "load-test.json").write_text('{"old": 1}', encoding="utf-8")
    (out / "load-test.md").write_text("old md", encoding="utf-8")
    docs_md = mod.ROOT.parent / "docs" / "load-test.md"
    docs_json = mod.ROOT.parent / "docs" / "bench" / "load-test.json"
    before = {p: p.read_bytes() for p in (docs_md, docs_json)}
    result = {"when": "2026-01-01 00:00", "slow": {"ok": True}}
    mod.write_report(result, out)
    data = json.loads((out / "load-test.json").read_text(encoding="utf-8"))
    assert data == result
    assert "old" not in data
    md = (out / "load-test.md").read_text(encoding="utf-8")
    assert "old md" not in md
    assert "### 慢客户端" in md
    assert {p: p.read_bytes() for p in (docs_md, docs_json)} == before


def test_main_uses_output_dir_and_returns_nonzero_on_crash_or_assertion(tmp_path, monkeypatch):
    mod = _load()

    class FakeLLM:
        def __init__(self, *args, **kwargs):
            self.port = 1

        async def start(self):
            return self

        async def stop(self):
            pass

    async def ok(llm, quick):
        return {"ok": True}

    async def crash(llm, quick):
        raise RuntimeError("boom")

    async def assertion(llm, quick):
        raise AssertionError("bad contract")

    async def uncompressed(llm, quick):
        return {"turns": 60, "user_turns": 60, "errors": 0, "compactions": 0, "compaction_failures": 0,
                "messages_live": 120, "messages_total": 120}

    async def stuck(llm, quick):
        return {"tasks": 10, "succeeded": 0, "failed": 0, "unfinished": 10, "timed_out": True, "delivered": 0,
                "delivery_ids": 0, "jobs_run_twice": 0, "rescheduled_next_run": 0, "chat_during": {"turns": 3, "errors": 0}}

    monkeypatch.setattr(mod, "MockLLM", FakeLLM)
    monkeypatch.setattr(mod, "SCENARIOS", {"ok": ok, "crash": crash, "assertion": assertion, "long": uncompressed, "sched": stuck})
    out_ok = tmp_path / "ok"
    rc = asyncio.run(mod.main(["--output-dir", str(out_ok), "--only", "ok"]))
    assert rc == 0
    assert json.loads((out_ok / "load-test.json").read_text(encoding="utf-8"))["ok"] == {"ok": True}
    for name in ("crash", "assertion"):
        out = tmp_path / name
        rc = asyncio.run(mod.main(["--output-dir", str(out), "--only", name]))
        assert rc != 0
        data = json.loads((out / "load-test.json").read_text(encoding="utf-8"))
        assert "crashed" in data[name]
    out = tmp_path / "business"
    assert asyncio.run(mod.main(["--quick", "--only", "sched,long", "--output-dir", str(out)])) == 1
    data = json.loads((out / "load-test.json").read_text(encoding="utf-8"))
    assert data["sched"]["business_failed"] and data["sched"]["unfinished"] == 10
    assert data["long"]["business_failed"] and data["long"]["compactions"] == 0


def _run_replay_scenario(mod, monkeypatch, *, partial_on_reset=False, fail_node=None, stray_events=False,
                         force_reset_5000=False, tmp_path=None, captured=None):
    import shutil
    import tempfile

    tmpdir = Path(tmp_path) if tmp_path is not None else Path(tempfile.mkdtemp(prefix="replay-fake-"))
    state = SimpleNamespace(
        epoch="ep_test", seq=0, partial_on_reset=partial_on_reset, stopped=False,
        devices=set(), clients=[], token_calls=[], issued_tokens={}, order=[],
        max_order=[], insert_order=[], batches=[], gateway_policy=None,
        fail_node=fail_node, stray_events=stray_events, force_reset_5000=force_reset_5000,
    )
    if captured is not None:
        captured["state"] = state
        captured["tmpdir"] = tmpdir

    class FakeCursor:
        def __init__(self, row=(None,)):
            self.row = row

        def fetchone(self):
            return self.row

    class FakeDB:
        def execute(self, sql, params=()):
            text = " ".join(str(sql).split())
            if "SELECT MAX(seq)" in text:
                state.max_order.append(list(state.token_calls))
                state.order.append(("max",))
                return FakeCursor((state.seq,))
            state.order.append(("db", text))
            return FakeCursor((state.seq,))

        def close(self):
            pass

    class FakeCore:
        def __init__(self, llm_port=None, **kwargs):
            self.port = llm_port or 0
            self.dir = tmpdir
            state.replay_max = kwargs["replay_window"]
            (self.dir / "design" / "policies").mkdir(parents=True, exist_ok=True)

        async def start(self):
            policy = self.dir / "design" / "policies" / "gateway.toml"
            state.gateway_policy = policy.read_text(encoding="utf-8") if policy.is_file() else None
            state.order.append(("start",))
            return self

        async def token(self, node_id):
            state.order.append(("token", node_id))
            state.token_calls.append(node_id)
            state.devices.add(node_id)
            token = f"synthetic-access-{node_id}-{len(state.token_calls)}"
            state.issued_tokens[token] = node_id
            return token

        def db(self):
            return FakeDB()

        def reset_stats(self):
            pass

        def stats(self):
            return {}

        async def stop(self):
            state.stopped = True

    class FakeWS:
        def __init__(self, client):
            self.client = client

        async def send_json(self, frame):
            if frame.get("type") == "ping":
                self.client.frames.append({"type": "pong"})

    class FakeClient:
        def __init__(self, core, node_id):
            self.core, self.node_id = core, node_id
            self.frames = []
            self.waiters = []
            self.closed = False
            self.on_frame = None
            self.n = 0
            self.ws = FakeWS(self)
            self.used_pregiven_token = False
            state.clients.append(self)

        async def connect(self, last_seq=0, epoch=None, *, access_token=None):
            self.used_pregiven_token = access_token is not None
            if access_token is None:
                access_token = await self.core.token(self.node_id)
            else:
                assert state.issued_tokens.get(access_token) == self.node_id, "预签凭据与客户端不匹配"
            state.order.append(("connect", self.node_id))
            if self.node_id in state.devices:
                state.seq += 1
                state.order.append(("presence", self.node_id))
            cur = state.seq
            hello = {"type": "hello_ok", "epoch": state.epoch, "seq": cur}
            fresh = not epoch and last_seq <= 0
            if epoch and epoch != state.epoch:
                hello.update(reset=True, reset_reason="epoch")
            elif last_seq > cur:
                hello.update(reset=True, reset_reason="seq")
            elif not fresh and (cur - last_seq > state.replay_max or (state.force_reset_5000 and cur - last_seq >= 5000)):
                hello.update(reset=True, reset_reason="gap")
            if hello.get("reset"):
                self.frames.append(hello)
                if state.partial_on_reset and cur > 100:
                    self.frames.append({"type": "event", "seq": cur - 100})
                return hello
            self.frames.append(hello)
            start = cur if fresh else max(int(last_seq), 0)
            for seq in range(start + 1, cur + 1):
                self.frames.append({"type": "event", "seq": seq})
            if state.stray_events:
                self.frames.append({"type": "event", "event": "devices.updated", "seq": state.seq + 100000})
            return hello

        async def wait(self, pred, timeout=60):
            if state.fail_node == self.node_id:
                raise AssertionError("模拟并发子任务失败")
            for frame in self.frames:
                if pred(frame):
                    return frame
            raise AssertionError(f"等不到匹配帧（timeout={timeout}，已有 {len(self.frames)} 帧）")

        async def close(self):
            if self.closed:
                return
            self.closed = True
            if self.node_id in state.devices:
                state.seq += 1

    class FakeMeter:
        def __init__(self, core):
            pass

        async def __aenter__(self):
            self.wall, self.cpu_pct, self.peak = 0.01, 0.0, 0.0
            return self

        async def __aexit__(self, *args):
            return False

    def fake_insert(core, n, sid="replay"):
        state.insert_order.append(list(state.token_calls))
        state.order.append(("insert", n))
        start = state.seq + 1
        state.seq += n
        batch = list(range(start, state.seq + 1))
        state.batches.append(batch)
        return batch

    monkeypatch.setattr(mod, "Core", FakeCore)
    monkeypatch.setattr(mod, "Client", FakeClient)
    monkeypatch.setattr(mod, "CpuMeter", FakeMeter)
    monkeypatch.setattr(mod, "insert_events", fake_insert)
    real_sleep = asyncio.sleep

    async def fast_sleep(delay, result=None):
        return await real_sleep(0 if delay and delay >= 0.05 else delay, result)

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    try:
        return asyncio.run(mod.scenario_replay(SimpleNamespace(port=1), quick=True))
    finally:
        if tmp_path is None:
            shutil.rmtree(tmpdir, ignore_errors=True)


def test_replay_gap_contract_uses_reset_gap_and_no_partial_replay(monkeypatch, tmp_path):
    mod = _load()
    out = _run_replay_scenario(mod, monkeypatch, tmp_path=tmp_path)
    gap = out["20000_cap"]
    assert gap["reset"] is True
    assert gap["reset_reason"] == "gap"
    assert gap["replayed"] == 0
    assert gap["expected"] == 0
    assert gap["no_partial_replay"] is True
    assert not out["5000"].get("reset")
    assert out["5000"]["replayed"] == 5000 and out["5000"]["expected"] == 5000
    assert not out["5000x20"].get("reset")
    assert out["5000x20"]["clients"] == 20 and out["5000x20"]["replayed"] == 5000 and out["5000x20"]["expected"] == 5000


def test_replay_writes_device_limit_policy_and_reuses_preissued_tokens(monkeypatch, tmp_path, capsys):
    mod = _load()
    captured = {}
    out = _run_replay_scenario(mod, monkeypatch, tmp_path=tmp_path, captured=captured)
    state = captured["state"]
    assert (tmp_path / "design" / "policies" / "gateway.toml").is_file()
    assert tomllib.loads(state.gateway_policy or "")["limits"]["devices_max_per_host"] == 32
    assert out["test_config"]["devices_max_per_host"] == 32
    assert out["test_config"]["web_clients"] == 20
    assert out["test_config"]["replay_max"] == state.replay_max == 5128
    assert len(state.devices) == 23
    assert out["5000x20"]["clients"] == 20
    expected_round3 = ["rp", "rp5000_0", "rp20000_cap_0", *(f"rp5000x20_{i}" for i in range(20))]
    assert state.max_order[0] == ["rp", "rp5000_0"]
    assert state.max_order[1] == ["rp", "rp5000_0", "rp20000_cap_0"]
    assert state.max_order[2] == expected_round3
    assert state.insert_order == state.max_order
    assert state.token_calls == expected_round3
    round_clients = [c for c in state.clients if c.node_id != "rp"]
    assert len(round_clients) == 1 + 1 + 20
    assert all(c.used_pregiven_token for c in round_clients)
    assert all(c.closed for c in state.clients)
    stdout = capsys.readouterr().out
    dumped = json.dumps(out, ensure_ascii=False, default=str)
    for token in state.issued_tokens:
        assert token not in stdout and token not in dumped


def test_replay_cleans_up_all_clients_when_any_concurrent_task_fails(monkeypatch, tmp_path):
    mod = _load()
    captured = {}
    with pytest.raises(AssertionError, match="模拟并发子任务失败"):
        _run_replay_scenario(mod, monkeypatch, tmp_path=tmp_path, captured=captured, fail_node="rp5000x20_0")
    state = captured["state"]
    assert state.stopped is True
    assert len([c for c in state.clients if c.node_id.startswith("rp5000x20_")]) == 20
    assert all(c.closed for c in state.clients)


def test_replay_rejects_unexpected_reset_for_5000(monkeypatch, tmp_path):
    mod = _load()
    with pytest.raises(AssertionError, match="reset"):
        _run_replay_scenario(mod, monkeypatch, tmp_path=tmp_path, force_reset_5000=True)


def test_replay_excludes_extra_connection_non_test_events(monkeypatch, tmp_path):
    mod = _load()
    out = _run_replay_scenario(mod, monkeypatch, tmp_path=tmp_path, stray_events=True)
    assert out["5000"]["expected"] == 5000 and out["5000"]["replayed"] == 5000
    assert out["20000_cap"]["expected"] == 0 and out["20000_cap"]["replayed"] == 0


def test_replay_gap_rejects_partial_replay(monkeypatch, tmp_path):
    mod = _load()
    with pytest.raises(AssertionError, match="部分补推"):
        _run_replay_scenario(mod, monkeypatch, tmp_path=tmp_path, partial_on_reset=True)


class _FakeLoginResponse:
    def __init__(self, status, payload=None, json_error=None):
        self.status, self._payload, self._json_error = status, payload, json_error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class _FakeLoginSession:
    def __init__(self, response):
        self.response, self.posts, self.closed = response, [], False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return self.response

    async def close(self):
        self.closed = True


def _fake_core_for_token(mod, tmp_path, info, *, pid=4321, port=23456):
    d = tmp_path / "fake-core-home"
    d.mkdir()
    if info is not None:
        (d / "core.json").write_text(json.dumps(info), encoding="utf-8")
    core = mod.Core.__new__(mod.Core)
    core.dir, core.port = d, port
    core.proc = SimpleNamespace(pid=pid)
    return core


def test_token_uses_official_local_header_only_for_matching_ready_temp_core(tmp_path, monkeypatch):
    mod = _load()
    info = {"pid": 4321, "port": 23456, "ready": True, "token": "local-secret-synthetic"}
    core = _fake_core_for_token(mod, tmp_path, info)
    sess = _FakeLoginSession(_FakeLoginResponse(200, {"access_token": "access-synthetic", "refresh_token": "r"}))
    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda *a, **k: sess)
    assert asyncio.run(core.token("node-a")) == "access-synthetic"
    assert len(sess.posts) == 1
    url, kwargs = sess.posts[0]
    assert url == f"http://127.0.0.1:{core.port}/v1/auth/login"
    assert kwargs["headers"] == {"X-Pam-Local": "local-secret-synthetic"}
    assert kwargs["json"] == {"node_id": "node-a", "platform": "web", "display_name": "node-a"}
    assert kwargs["allow_redirects"] is False


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(pid=d["pid"] + 1),
    lambda d: d.update(port=d["port"] + 1),
    lambda d: d.update(ready=False),
    lambda d: d.update(ready=None),
    lambda d: d.update(token=""),
    lambda d: d.update(token=None),
    lambda d: d.pop("token"),
])
def test_token_rejects_unbound_or_unready_core_json_before_any_request(tmp_path, monkeypatch, mutate):
    mod = _load()
    info = {"pid": 4321, "port": 23456, "ready": True, "token": "local-secret-synthetic"}
    mutate(info)
    core = _fake_core_for_token(mod, tmp_path, info)
    sess = _FakeLoginSession(_FakeLoginResponse(200, {"access_token": "should-not-be-used"}))
    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda *a, **k: sess)
    with pytest.raises(Exception) as ei:
        asyncio.run(core.token("node-a"))
    assert sess.posts == []
    assert "local-secret-synthetic" not in str(ei.value)
    assert "should-not-be-used" not in str(ei.value)


def test_token_without_core_json_is_rejected_before_any_request(tmp_path, monkeypatch):
    mod = _load()
    core = _fake_core_for_token(mod, tmp_path, None)
    sess = _FakeLoginSession(_FakeLoginResponse(200, {"access_token": "should-not-be-used"}))
    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda *a, **k: sess)
    with pytest.raises(Exception):
        asyncio.run(core.token("node-a"))
    assert sess.posts == []


def test_token_non_200_fails_clearly_without_leaking_response_or_credentials(tmp_path, monkeypatch, capsys):
    mod = _load()
    local_secret, body_secret = "local-secret-synthetic", "response-body-secret"
    core = _fake_core_for_token(mod, tmp_path, {"pid": 4321, "port": 23456, "ready": True, "token": local_secret})
    sess = _FakeLoginSession(_FakeLoginResponse(401, {"error": {"message": body_secret}, "access_token": "leak-token"}))
    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda *a, **k: sess)
    with pytest.raises(Exception) as ei:
        asyncio.run(core.token("node-a"))
    text = str(ei.value) + repr(ei.value)
    assert not isinstance(ei.value, KeyError)
    assert "401" in text
    assert local_secret not in text and body_secret not in text and "leak-token" not in text
    captured = capsys.readouterr()
    assert local_secret not in captured.out + captured.err and body_secret not in captured.out + captured.err


@pytest.mark.parametrize("payload", [
    {"refresh_token": "response-body-secret"},
    {"access_token": ""},
    {"access_token": None},
    ["not", "an", "object"],
])
def test_token_200_without_access_token_fails_without_leaking_response_or_credentials(tmp_path, monkeypatch, capsys, payload):
    mod = _load()
    local_secret = "local-secret-synthetic"
    core = _fake_core_for_token(mod, tmp_path, {"pid": 4321, "port": 23456, "ready": True, "token": local_secret})
    sess = _FakeLoginSession(_FakeLoginResponse(200, payload))
    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda *a, **k: sess)
    with pytest.raises(Exception) as ei:
        asyncio.run(core.token("node-a"))
    text = str(ei.value) + repr(ei.value)
    assert not isinstance(ei.value, KeyError)
    assert "access_token" in text
    assert local_secret not in text and "response-body-secret" not in text
    captured = capsys.readouterr()
    assert local_secret not in captured.out + captured.err and "response-body-secret" not in captured.out + captured.err


class _FakeWS:
    def __init__(self, frames=()):
        self.frames, self.sent = list(frames), []
        self.closed, self.close_calls = False, 0
        self._never = asyncio.Event()

    async def send_json(self, frame):
        self.sent.append(frame)

    async def close(self):
        self.close_calls += 1
        self.closed = True

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for frame in self.frames:
            yield frame
        await self._never.wait()


class _FakeConnectSession:
    def __init__(self, ws=None, ws_error=None):
        self.ws, self.ws_error = ws, ws_error
        self.ws_connect_calls, self.closed, self.close_calls = [], False, 0

    async def ws_connect(self, url, **kwargs):
        self.ws_connect_calls.append((url, kwargs))
        if self.ws_error is not None:
            raise self.ws_error
        return self.ws

    async def close(self):
        self.close_calls += 1
        self.closed = True


def _fake_core_for_client(mod, *, token_error=None, token="access-synthetic"):
    async def issue_token(node_id):
        if token_error is not None:
            raise token_error
        return token

    return SimpleNamespace(url="http://127.0.0.1:23456", token=issue_token)


def test_client_connect_cleans_up_and_raises_when_token_fails(monkeypatch):
    mod = _load()
    ws, sess = _FakeWS(), _FakeConnectSession()
    sess.ws = ws
    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda *a, **k: sess)
    cl = mod.Client(_fake_core_for_client(mod, token_error=RuntimeError("token failed")), "n1")
    with pytest.raises(RuntimeError, match="token failed"):
        asyncio.run(cl.connect())
    assert ws.close_calls == 1 and sess.close_calls == 1
    asyncio.run(cl.close())
    assert ws.close_calls == 1 and sess.close_calls == 1


def test_client_connect_cleans_up_when_ws_connect_fails(monkeypatch):
    mod = _load()
    sess = _FakeConnectSession(ws_error=OSError("connect failed"))
    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda *a, **k: sess)
    cl = mod.Client(_fake_core_for_client(mod), "n1")
    with pytest.raises(OSError, match="connect failed"):
        asyncio.run(cl.connect())
    assert sess.close_calls == 1
    asyncio.run(cl.close())
    assert sess.close_calls == 1


def test_client_connect_cleans_up_and_raises_when_handshake_times_out(monkeypatch):
    mod = _load()
    ws, sess = _FakeWS(), _FakeConnectSession()
    sess.ws = ws
    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda *a, **k: sess)
    cl = mod.Client(_fake_core_for_client(mod), "n1")

    async def timeout_wait(pred, timeout=60):
        raise asyncio.TimeoutError("handshake timeout")

    cl.wait = timeout_wait
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(cl.connect())
    assert ws.close_calls == 1 and sess.close_calls == 1
    asyncio.run(cl.close())
    assert ws.close_calls == 1 and sess.close_calls == 1


@pytest.mark.parametrize("frame", [
    {"type": "hello_ok", "epoch": "ep_test", "seq": 0},
    {"type": "error", "error": {"code": "unauthorized"}},
])
def test_client_connect_keeps_returning_hello_ok_or_error_frame(monkeypatch, frame):
    mod = _load()
    message = SimpleNamespace(type=mod.aiohttp.WSMsgType.TEXT, data=json.dumps(frame))
    ws, sess = _FakeWS(frames=[message]), _FakeConnectSession()
    sess.ws = ws
    monkeypatch.setattr(mod.aiohttp, "ClientSession", lambda *a, **k: sess)
    cl = mod.Client(_fake_core_for_client(mod), "n1")

    async def run():
        result = await cl.connect()
        await cl.close()
        await cl.close()
        return result

    result = asyncio.run(run())
    assert result["type"] == frame["type"]
    assert ws.sent[0]["stream_modes"] == ["v2"]
    assert ws.close_calls == 1 and sess.close_calls == 1


def test_client_close_is_safe_after_partial_initialization_and_repeatable():
    mod = _load()
    cl = mod.Client(SimpleNamespace(url="http://127.0.0.1:1"), "n1")
    asyncio.run(cl.close())
    asyncio.run(cl.close())
    sess = _FakeConnectSession()
    cl.sess = sess
    asyncio.run(cl.close())
    asyncio.run(cl.close())
    assert sess.close_calls == 1


@pytest.mark.parametrize('source,expected', [('snapshot', 30), ('frame', 40), ('ended', None)])
async def test_turn_only_counts_observed_v2_text_for_ttft(monkeypatch, source, expected):
    mod = _load()
    monkeypatch.setattr(mod, 'time', SimpleNamespace(monotonic=lambda: 10.0))
    cl = mod.Client(None, 'synthetic')
    cl.frames = [
        {'_t': 10.01, 'event': 'delta.message_start', 'payload': {'session_id': 's', 'role': 'assistant', 'message_id': 'm'}},
        {'_t': 10.02, 'type': 'stream.frame', 'message_id': 'other', 'channel': 'text', 'text': 'other'},
        {'_t': 10.025, 'type': 'stream.frame', 'message_id': 'm', 'channel': 'reasoning', 'text': 'ignored'},
        {'_t': 10.1, 'event': 'delta.turn_done', 'payload': {'session_id': 's', 'status': 'done'}},
    ]
    if source == 'frame':
        cl.frames.insert(-1, {'_t': 10.04, 'type': 'stream.frame', 'message_id': 'm', 'channel': 'text', 'text': 'ok'})

    async def req(method, params, timeout):
        if method == 'chat.stream':
            return {'ok': True, 'result': {'session_id': 's'}}
        assert method == 'chat.stream.snapshot' and params['message_id'] == 'm'
        channels = {'text': {'text': 'ok'}} if source == 'snapshot' else {}
        return {'ok': True, 'result': {'channels': channels}, '_t': 10.03}

    cl.req = req
    result = await mod.turn(cl, 'synthetic')
    assert result['ok'] and result['total_ms'] == pytest.approx(100)
    assert result['ttft_ms'] == (None if expected is None else pytest.approx(expected))
    assert mod.summarize([result])['ttft_samples'] == (0 if expected is None else 1)


def _sched_row(job_id, status="succeeded", *, started_at=1.0, finished_at=2.0, message_id="synthetic-message"):
    return {"job_id": job_id, "status": status, "started_at": started_at, "finished_at": finished_at, "message_id": message_id}


def test_sched_timeout_budget_quick_is_90_and_normal_is_600():
    mod = _load()
    assert mod.sched_timeout_s(True) == 90
    assert mod.sched_timeout_s(False) == 600


def test_sched_all_queued_is_unfinished_and_must_not_stop():
    mod = _load()
    expected = mod.sched_expected_job_ids(10)
    rows = [_sched_row(jid, "queued", finished_at=None, message_id=None) for jid in expected]
    assert mod.sched_run_complete(rows[0]) is False
    progress = mod.sched_progress(rows, expected)
    assert progress["tasks"] == 10
    assert progress["done"] is False
    assert mod.sched_should_stop(progress) is False
    assert progress["status_counts"] == {"queued": 10}
    assert (progress["succeeded"], progress["failed"], progress["unfinished"]) == (0, 0, 10)
    assert progress["delivered"] == 0 and progress["jobs_run_twice"] == 0
    # 非终态即使带了 finished_at 也不算完成（queued 不能提前记为完成）
    stamped = [_sched_row(jid, "queued", finished_at=2.0, message_id="synthetic-message") for jid in expected]
    stamped_progress = mod.sched_progress(stamped, expected)
    assert stamped_progress["done"] is False
    assert mod.sched_should_stop(stamped_progress) is False
    assert stamped_progress["succeeded"] == 0 and stamped_progress["unfinished"] == 10


def test_sched_tail_missing_finished_at_must_not_stop_early():
    mod = _load()
    expected = mod.sched_expected_job_ids(10)
    rows = [_sched_row(jid, "succeeded", message_id=f"synthetic-{i}") for i, jid in enumerate(expected[:9])]
    rows.append(_sched_row(expected[9], "succeeded", finished_at=None, message_id="synthetic-tail"))
    assert mod.sched_run_complete(rows[-1]) is False
    progress = mod.sched_progress(rows, expected)
    assert progress["done"] is False
    assert mod.sched_should_stop(progress) is False
    assert progress["status_counts"] == {"succeeded": 10}
    assert (progress["succeeded"], progress["failed"], progress["unfinished"]) == (9, 0, 1)
    assert progress["delivered"] == 9


def test_sched_ten_expected_successes_stop_and_ignore_foreign_jobs():
    mod = _load()
    expected = mod.sched_expected_job_ids(10)
    rows = [_sched_row(jid, "succeeded", message_id=f"synthetic-{i}") for i, jid in enumerate(expected)]
    rows.append(_sched_row("job_load_foreign", "failed", message_id=None))
    progress = mod.sched_progress(rows, expected)
    assert progress["done"] is True
    assert mod.sched_should_stop(progress) is True
    assert progress["status_counts"] == {"succeeded": 10}
    assert (progress["succeeded"], progress["failed"], progress["unfinished"]) == (10, 0, 0)
    assert progress["delivered"] == 10
    assert progress["jobs_run_twice"] == 0


def test_sched_duplicate_job_runs_are_not_counted_as_ten_successes():
    mod = _load()
    expected = mod.sched_expected_job_ids(10)
    rows = [_sched_row(expected[0], "succeeded", message_id=f"synthetic-{i}") for i in range(10)]
    progress = mod.sched_progress(rows, expected)
    assert progress["done"] is False
    assert mod.sched_should_stop(progress) is False
    assert progress["status_counts"] == {"succeeded": 10}
    assert (progress["succeeded"], progress["failed"], progress["unfinished"]) == (1, 0, 9)
    assert progress["jobs_run_twice"] == 1
    assert progress["delivered"] == 1


@pytest.mark.parametrize("bad_status", ["failed", "expired"])
def test_sched_failed_or_expired_stops_and_is_judged_failed(bad_status):
    mod = _load()
    expected = mod.sched_expected_job_ids(10)
    rows = [_sched_row(jid, "succeeded", message_id=f"synthetic-{i}") for i, jid in enumerate(expected[:9])]
    rows.append(_sched_row(expected[9], bad_status, message_id=None))
    progress = mod.sched_progress(rows, expected)
    assert progress["done"] is True
    assert mod.sched_should_stop(progress) is True
    assert progress["status_counts"] == {"succeeded": 9, bad_status: 1}
    assert (progress["succeeded"], progress["failed"], progress["unfinished"]) == (9, 1, 0)
    assert progress["delivered"] == 9


def test_sched_timeout_stops_unfinished_run():
    mod = _load()
    expected = mod.sched_expected_job_ids(10)
    rows = [_sched_row(jid, "queued", finished_at=None, message_id=None) for jid in expected]
    progress = mod.sched_progress(rows, expected)
    assert mod.sched_should_stop(progress, timed_out=False) is False
    assert mod.sched_should_stop(progress, timed_out=True) is True
    assert mod.sched_terminal_states() == frozenset({"succeeded", "failed", "cancelled", "expired", "merged"})


class _SchedFakeDB:
    def __init__(self, rows, closed):
        self.rows, self.closed = rows, closed
        self.sql = ""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def executemany(self, sql, params):
        return None

    def execute(self, sql, params=()):
        self.sql = sql
        return self

    def fetchall(self):
        return [dict(r) for r in self.rows]

    def fetchone(self):
        return (0,)

    def close(self):
        self.closed.append(True)


def _run_sched_scenario(mod, monkeypatch, rows, fake_turn):
    state = {"stopped": False, "db_closed": [], "client_closed": False}
    clock = SimpleNamespace(now=0.0, wall=1000.0)
    clock.monotonic = lambda: clock.now
    clock.time = lambda: clock.wall

    class FakeCore:
        def __init__(self, llm_port=None, **kwargs):
            self.port = llm_port or 0

        async def start(self):
            return self

        def db(self):
            return _SchedFakeDB(rows, state["db_closed"])

        def stats(self):
            return {}

        async def stop(self):
            state["stopped"] = True

    class FakeClient:
        def __init__(self, core, node_id):
            self.core, self.node_id = core, node_id

        async def connect(self, *args, **kwargs):
            return {"type": "hello_ok"}

        def drop(self, keep_last=0):
            return None

        async def close(self):
            state["client_closed"] = True

    class FakeMeter:
        def __init__(self, core):
            pass

        async def __aenter__(self):
            self.wall, self.cpu_pct, self.peak = 0.01, 0.0, 0.0
            return self

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(mod, "Core", FakeCore)
    monkeypatch.setattr(mod, "Client", FakeClient)
    monkeypatch.setattr(mod, "CpuMeter", FakeMeter)
    monkeypatch.setattr(mod, "turn", fake_turn)
    monkeypatch.setattr(mod, "time", clock)
    return state, clock


def test_sched_quick_poll_times_out_with_required_report_fields(monkeypatch):
    mod = _load()
    expected = mod.sched_expected_job_ids(10)
    rows = [_sched_row(jid, "queued", started_at=1000.0, finished_at=None, message_id=None) for jid in expected]
    timeouts = []
    clock_box = []

    async def fake_turn(cl, text, sid=None, side=False, timeout=None):
        timeouts.append(timeout)
        clock_box[0].now = 100.0  # 超过 quick 的 90 秒预算
        return {"ok": True, "sid": "synthetic", "status": "done", "ttft_ms": 1.0, "total_ms": 1.0, "err": None}

    state, clock = _run_sched_scenario(mod, monkeypatch, rows, fake_turn)
    clock_box.append(clock)
    out = asyncio.run(mod.scenario_sched(SimpleNamespace(port=1), quick=True))
    assert state["stopped"] is True
    assert state["client_closed"] is True
    assert state["db_closed"] and all(state["db_closed"])
    assert timeouts == [90]
    assert set(out) >= {"succeeded", "failed", "tasks", "jobs_run_twice", "rescheduled_next_run", "chat_during", "timed_out",
                        "unfinished", "delivered", "status_counts"}
    assert out["tasks"] == 10
    assert out["timed_out"] is True
    assert out["unfinished"] == 10
    assert (out["succeeded"], out["failed"]) == (0, 0)
    assert out["delivered"] == 0
    assert out["jobs_run_twice"] == 0
    assert out["rescheduled_next_run"] == 0
    assert out["status_counts"] == {"queued": 10}
    assert out["chat_during"]["turns"] == 1


def test_sched_closes_client_and_core_when_polling_raises(monkeypatch):
    mod = _load()
    expected = mod.sched_expected_job_ids(10)
    rows = [_sched_row(jid, "queued", started_at=1000.0, finished_at=None, message_id=None) for jid in expected]

    async def fake_turn(cl, text, sid=None, side=False, timeout=None):
        raise RuntimeError("synthetic turn failure")

    state, _ = _run_sched_scenario(mod, monkeypatch, rows, fake_turn)
    with pytest.raises(RuntimeError, match="synthetic turn failure"):
        asyncio.run(mod.scenario_sched(SimpleNamespace(port=1), quick=True))
    assert state["client_closed"] is True
    assert state["stopped"] is True
    assert state["db_closed"] and all(state["db_closed"])


def test_chat_temp_device_limit_covers_all_batches(isolated_core_state, monkeypatch):
    mod = _load()
    monkeypatch.setattr(mod, "CONCURRENCY", [1, 5, 20, 50])
    captured = {}

    class CaptureCore(mod.Core):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            captured["core"] = self

        async def start(self):
            raise _StopStart()

    monkeypatch.setattr(mod, "Core", CaptureCore)
    with pytest.raises(_StopStart):
        asyncio.run(mod.scenario_chat(SimpleNamespace(port=1), quick=True))
    c = captured.get("core")
    assert c is not None
    try:
        policy = c.dir / "design" / "policies" / "gateway.toml"
        assert policy.is_file(), "并发聊天应写 design/policies/gateway.toml 覆盖全批设备上限"
        limits = tomllib.loads(policy.read_text(encoding="utf-8"))["limits"]
        assert limits["devices_max_per_host"] == 76
    finally:
        mod.temp_core.cleanup(c.home)
