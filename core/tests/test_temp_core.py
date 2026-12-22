# 测试 Familiar 助手（core/tests/support/temp_core.py，运行环境管理步 8）：假地址默认、删前记 host_id、只清自己登记的、线上口不选、七处都改用它。
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SUPPORT = Path(__file__).resolve().parent / "support"
sys.path.insert(0, str(SUPPORT))
import temp_core as tc  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """助手的状态目录、临时根、host_id 日志都指到用例自己的目录：不碰 ~/.pam-test。"""
    monkeypatch.setenv("FAMILIAR_TEST_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("FAMILIAR_TEST_TMP", str(tmp_path / "tmp"))
    monkeypatch.setenv("FAMILIAR_TEST_HOST_LOG", str(tmp_path / "hosts.jsonl"))
    monkeypatch.delenv("PE_KEEP", raising=False)
    (tmp_path / "tmp").mkdir()
    return tmp_path


def rows(sandbox) -> list[dict]:
    f = sandbox / "hosts.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)


def gone(p: subprocess.Popen, wait: float = 10) -> bool:
    try:
        p.wait(wait)
        return True
    except subprocess.TimeoutExpired:
        return False


# ---------- 地址默认全是假的 ----------
def test_new_home_writes_fake_loopback_for_every_endpoint_in_table(sandbox):
    h = tc.make_home("pam-t-")
    env = tc._read_env_file(h.path)
    want = tc.endpoint_vars()
    assert len(want) >= 5 and "PAM_RELAY_URL" in want and "PAM_SHARE_RELAY_URL" in want and "PAM_SITE_URL" in want
    assert sorted(env) == sorted(want)
    assert all(tc.is_loopback(v) for v in env.values()), env
    tc.cleanup(h)


def test_endpoint_list_follows_the_table_not_a_hand_list():
    """表里每个 origin/url/urls 变量都在；新加一个变量自动跟着假掉。"""
    groups = json.loads((REPO / "core/src/pam/data/config_table.json").read_text())["groups"]
    names = sorted(v["name"] for g in groups for v in g["vars"] if v["kind"] in ("origin", "url", "urls"))
    assert sorted(tc.endpoint_vars()) == names


def test_loopback_judgement_is_strict():
    assert tc.is_loopback("http://127.0.0.1:1") and tc.is_loopback("http://localhost:8799/x") and tc.is_loopback("http://[::1]:9")
    assert not tc.is_loopback("https://relay.example.com") and not tc.is_loopback("http://127.0.0.1@evil.example.com/")
    assert not tc.is_loopback("http://127.0.0.1.evil.example.com")


def test_real_relay_in_config_toml_is_refused_before_any_process(sandbox):
    h = tc.make_home("pam-t-")
    (h.path / "config.toml").write_text('[gateway]\nrelay_url = "https://relay.example.com"\n')
    with pytest.raises(tc.TempCoreError, match="真地址"):
        tc.register_proc(h, os.getpid())
    (h.path / "config.toml").write_text('[gateway]\nrelay_url = "http://127.0.0.1:8799"\n')  # 本机模拟中继可以
    tc.register_proc(h, os.getpid())
    tc.unregister_proc(h, os.getpid())
    tc.cleanup(h)


def test_real_relay_needs_explicit_switch_and_skips_fake_file(sandbox):
    h = tc.make_home("pam-t-", real_relay=True)
    assert not (h.path / "familiar.env").exists()
    (h.path / "config.toml").write_text('relay_url = "https://relay.example.com"\n')
    tc.check(h.path)  # 显式开了，放行
    tc.cleanup(h)


def test_familiar_env_with_real_address_is_refused(sandbox):
    h = tc.make_home("pam-t-")
    (h.path / "familiar.env").write_text("PAM_RELAY_URL=https://relay.yoliyoli.uk\n")
    with pytest.raises(tc.TempCoreError, match="PAM_RELAY_URL"):
        tc.check(h.path)
    tc.cleanup(h)


def test_env_for_drops_pam_vars_and_proxies(sandbox):
    h = tc.make_home("pam-t-")
    env = tc.env_for(h, {"PAM_RELAY_URL": "https://x", "PAM_HOME": "/real", "HTTP_PROXY": "http://p", "PATH": "/bin", "LANG": "C"}, PAM_MIN_DISK_GB="0")
    assert env["PAM_HOME"] == str(h.path) and env["PAM_MIN_DISK_GB"] == "0" and "PAM_RELAY_URL" not in env
    assert "HTTP_PROXY" not in env and env["PATH"] == "/bin"
    tc.cleanup(h)


# ---------- 端口 ----------
def test_online_ports_are_never_chosen_or_registered(sandbox):
    for p in (18810, 18811, 18913, 18914):
        assert p in tc.online_ports()
    with pytest.raises(tc.TempCoreError):
        tc.free_port(18810, 18811)  # 区间里只有线上口 = 没得选
    with pytest.raises(tc.TempCoreError, match="线上口"):
        tc.make_home("pam-t-", port=18913)
    got = {tc.free_port(18805, 18815) for _ in range(5)}
    assert got.isdisjoint(tc.online_ports())


def test_extra_online_ports_from_env(sandbox, monkeypatch):
    monkeypatch.setenv("FAMILIAR_TEST_ONLINE_PORTS", "20001 20002")
    assert {20001, 20002} <= tc.online_ports()
    with pytest.raises(tc.TempCoreError):
        tc.free_port(20001, 20003)


def test_xdist_workers_get_disjoint_segments(monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    a = tc._segment()
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw3")
    b = tc._segment()
    assert a == (20000, 20400) and b == (21200, 21600) and a[1] <= b[0]


def test_port_lock_keeps_two_callers_apart_and_dies_with_owner(sandbox):
    p1 = tc.free_port(30000, 30002)
    p2 = tc.free_port(30000, 30002)
    assert p1 != p2
    with pytest.raises(tc.TempCoreError):
        tc.free_port(30000, 30002)  # 两个口都登记了
    tc.release_port(p1)
    assert tc.free_port(30000, 30002) == p1
    # 主人已经不在的锁自动作废
    child = sleeper()
    lock = tc._port_lock(p2)
    lock.write_text(json.dumps({"pid": child.pid, "start": tc.start_id(child.pid)}))
    assert tc._lock_alive(lock)
    child.kill()
    child.wait()
    assert not tc._lock_alive(lock)


# ---------- host_id：删前记 ----------
def test_host_id_is_logged_before_the_directory_is_deleted(sandbox, monkeypatch):
    from pam.identity.keys import Keys

    h = tc.make_home("pam-t-")
    expect = Keys(h.path).host_id  # 生成密钥 = 这台临时 Core 起过
    seen: dict = {}
    real = tc.shutil.rmtree

    def spy(p, *a, **k):
        seen["rows_at_delete"] = rows(sandbox)
        seen["exists_at_delete"] = Path(p).exists()
        return real(p, *a, **k)

    monkeypatch.setattr(tc.shutil, "rmtree", spy)
    tc.cleanup(h)
    assert seen["exists_at_delete"] and [r["host_id"] for r in seen["rows_at_delete"]] == [expect]
    assert not h.path.exists()
    r = rows(sandbox)[0]
    assert r["host_id"] == expect and r["home"] == str(h.path) and r["relay"] == tc.FAKE_URL and r["real_relay"] is False


def test_unknown_host_id_is_logged_with_reason_not_skipped(sandbox):
    h = tc.make_home("pam-t-")  # 没起过：没密钥
    tc.cleanup(h)
    r = rows(sandbox)
    assert len(r) == 1 and r[0]["host_id"] is None and "没有密钥" in r[0]["reason"]


def test_keep_leaves_directory_and_logs_nothing_and_reap_leaves_it_alone(sandbox):
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    h = tc.make_home("pam-t-", owner_pid=dead.pid)
    tc.cleanup(h, keep=True)
    assert h.path.exists() and rows(sandbox) == []
    assert tc.reap() == [] and h.path.exists()  # 保留的是交给人看的，主人没了也不清
    tc.cleanup(h)  # 想删还是能删，删前照样记 host_id
    assert not h.path.exists() and len(rows(sandbox)) == 1


def test_pe_keep_env_keeps_directory(sandbox, monkeypatch):
    monkeypatch.setenv("PE_KEEP", "1")
    h = tc.make_home("pam-t-")
    tc.cleanup(h)
    assert h.path.exists()
    monkeypatch.delenv("PE_KEEP")
    tc.cleanup(h)
    assert not h.path.exists()


# ---------- 只清自己登记的 ----------
def test_refuses_to_delete_a_directory_it_did_not_create(sandbox):
    other = sandbox / "tmp" / "real-data"
    other.mkdir()
    (other / "pam.db").write_text("x")
    with pytest.raises(tc.TempCoreError, match="标记"):
        tc.cleanup(other)
    assert (other / "pam.db").exists()


def test_refuses_marker_copied_without_registry(sandbox):
    h = tc.make_home("pam-t-")
    fake = sandbox / "tmp" / "copycat"
    fake.mkdir()
    (fake / tc.MARKER).write_text((h.path / tc.MARKER).read_text())  # 标记抄过来了，但登记簿里的路径是原来那个
    with pytest.raises(tc.TempCoreError, match="路径对不上"):
        tc.cleanup(fake)
    assert fake.exists()
    tc.cleanup(h)


def test_only_registered_processes_are_stopped(sandbox):
    h = tc.make_home("pam-t-")
    mine, bystander = sleeper(), sleeper()
    try:
        tc.register_proc(h, mine.pid)
        tc.cleanup(h)
        assert gone(mine) and bystander.poll() is None and not h.path.exists()
    finally:
        for p in (mine, bystander):
            p.kill()
            p.wait()


def test_reused_pid_is_not_killed(sandbox):
    """登记时的起来时间对不上（pid 被别的进程占了）：不杀。"""
    h = tc.make_home("pam-t-")
    innocent = sleeper()
    try:
        tc.register_proc(h, innocent.pid)
        rec = tc._reg_read(h.run)
        rec["procs"][0]["start"] = "Mon Jan  1 00:00:00 2001"
        tc._reg_write(h.run, rec)
        tc.cleanup(h)
        time.sleep(0.5)
        assert innocent.poll() is None
    finally:
        innocent.kill()
        innocent.wait()


def test_reap_cleans_what_a_killed_owner_left_behind(sandbox):
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    h = tc.make_home("pam-t-", owner_pid=dead.pid)  # 主人已经没了
    live_other = tc.make_home("pam-t-")  # 主人（本进程）还在：不动
    leftover = sleeper()
    try:
        tc.register_proc(h, leftover.pid)
        out = tc.reap()
        assert out == [str(h.path)] and not h.path.exists() and live_other.path.exists()
        assert gone(leftover)
        assert [r["home"] for r in rows(sandbox)] == [str(h.path)]  # 清之前也记了 host_id
    finally:
        leftover.kill()
        leftover.wait()
        tc.cleanup(live_other)


def test_adopt_legacy_wipes_unmarked_dir_but_still_records(sandbox):
    old = sandbox / "tmp" / "data-first"
    old.mkdir()
    (old / "x").write_text("1")
    h = tc.make_home(home=old, fresh=True, adopt_legacy=True, port=False)
    assert h.path.exists() and not (h.path / "x").exists() and len(rows(sandbox)) == 1
    tc.cleanup(h)


def test_fresh_refuses_unmarked_dir_without_explicit_adopt(sandbox):
    d = sandbox / "tmp" / "unmarked"
    d.mkdir()
    (d / "keep.txt").write_text("1")
    with pytest.raises(tc.TempCoreError):
        tc.make_home(home=d, fresh=True, port=False)
    assert (d / "keep.txt").exists() and rows(sandbox) == []


# ---------- CLI（shell 脚本用）----------
def run_cli(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SUPPORT / "temp_core.py"), *args], capture_output=True, text=True, timeout=120, env={**os.environ, **(env or {})})


def test_cli_new_proc_down(sandbox):
    r = run_cli("new", "--prefix", "pam-cli-", "--shell")
    assert r.returncode == 0, r.stderr
    kv = dict(line.split("=", 1) for line in r.stdout.splitlines())
    home, port = Path(kv["TC_HOME"].strip("'")), int(kv["TC_PORT"])
    assert home.is_dir() and (home / tc.MARKER).exists() and port not in tc.online_ports() and (home / "familiar.env").exists()
    child = sleeper()
    try:
        assert run_cli("proc", str(home), str(child.pid)).returncode == 0
        d = run_cli("down", str(home))
        assert d.returncode == 0, d.stderr
        assert gone(child) and not home.exists() and len(rows(sandbox)) == 1
    finally:
        child.kill()
        child.wait()


def test_cli_down_refuses_foreign_dir_and_online_port_query(sandbox):
    foreign = sandbox / "tmp" / "foreign"
    foreign.mkdir()
    r = run_cli("down", str(foreign))
    assert r.returncode == 2 and foreign.exists()
    assert run_cli("is-online-port", "18810").returncode == 0 and run_cli("is-online-port", "20000").returncode == 1
    assert run_cli("new", "--port", "18913", "--shell").returncode == 2


def test_cli_check_rejects_real_relay(sandbox):
    h = tc.make_home("pam-t-")
    (h.path / "config.toml").write_text('relay_url = "https://relay.example.com"\n')
    assert run_cli("check", str(h.path)).returncode == 2
    tc.cleanup(h)


# ---------- 七处都改用助手 ----------
SITES = (
    "e2e/proactive/core_proc.py", "e2e/run.sh", "e2e/first_run/core_tmp.sh", "relay/e2e_local.sh",
    "web/test/own_machine_e2e.sh", "core/scripts/load_test.py", "core/scripts/smoke_live.sh",
    "core/scripts/ws_broadcast_stress.py", "core/scripts/win_smoke.py", "core/scripts/cast_live_e2e.py",
)


@pytest.mark.parametrize("rel", sorted(SITES))
def test_site_calls_the_helper(rel):
    """轻量 lint：Python 检查导入绑定后的调用，shell 检查命令数组及实际子命令。"""
    import ast
    import shlex

    text = (REPO / rel).read_text(encoding="utf-8")
    if rel.endswith(".py"):
        tree = ast.parse(text)
        names = {a.asname or a.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                 for a in node.names if a.name == "temp_core"}
        calls = {node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                 and node.func.value.id in names}
        assert {"make_home", "env_for", "check", "cleanup"} <= calls, (rel, calls)
    else:
        tokens = list(shlex.shlex(text, posix=True, punctuation_chars="();"))
        arrays = [tokens[i].removesuffix("=") for i in range(len(tokens) - 4)
                  if tokens[i].endswith("=") and tokens[i + 1:i + 3] == ["(", "python3"]
                  and tokens[i + 3].endswith("/temp_core.py") and tokens[i + 4] == ")"]
        assert arrays, f"{rel} 未定义测试助手命令"
        calls = {tokens[i + 1] for i in range(len(tokens) - 1)
                 if tokens[i] in {"${" + name + "[@]}" for name in arrays}}
        assert {"check", "proc"} <= calls, (rel, calls)


@pytest.mark.parametrize("rel", ["e2e/proactive/core_proc.py", "core/scripts/load_test.py", "core/scripts/ws_broadcast_stress.py", "core/scripts/cast_live_e2e.py",
                                 "core/scripts/win_smoke.py"])
def test_no_private_port_blacklist_or_mkdtemp_left(rel):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert "NOT_PORTS" not in text and "tempfile.mkdtemp" not in text, f"{rel} 还留着自己的端口黑名单 / 建目录"


@pytest.mark.parametrize("rel", ["e2e/run.sh", "relay/e2e_local.sh", "web/test/own_machine_e2e.sh", "core/scripts/smoke_live.sh", "e2e/first_run/core_tmp.sh"])
def test_no_shell_mktemp_or_online_port_case_left(rel):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert "mktemp -d" not in text and "18810|18811" not in text, f"{rel} 还留着自己的建目录 / 线上口名单"


# ---------- Python 那几处：不起进程，只验「建出来的目录 / 环境」走的是助手 ----------
def _load(rel: str, name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_proactive_e2e_temp_core_is_built_on_the_helper(sandbox):
    mod = _load("e2e/proactive/core_proc.py", "core_proc_under_test")
    t = mod.TempCore("http://127.0.0.1:9")
    try:
        assert t.port not in tc.online_ports() and (t.dir / tc.MARKER).exists()
        assert sorted(tc._read_env_file(t.dir)) == sorted(tc.endpoint_vars())
        env = t.env()
        assert env["PAM_HOME"] == str(t.dir) and "PAM_RELAY_URL" not in env and env["PAM_MIN_DISK_GB"] == "0"
    finally:
        t.cleanup()
    assert not t.dir.exists() and len(rows(sandbox)) == 1


def test_load_test_core_is_built_on_the_helper(sandbox):
    mod = _load("core/scripts/load_test.py", "load_test_under_test")
    c = mod.Core(None)
    try:
        assert c.port not in tc.online_ports() and (c.dir / tc.MARKER).exists() and (c.dir / "familiar.env").exists()
    finally:
        tc.cleanup(c.home)
    assert not c.dir.exists()


def test_ws_stress_core_is_built_on_the_helper(sandbox):
    mod = _load("core/scripts/ws_broadcast_stress.py", "ws_stress_under_test")
    c = mod.Core(1, 6)
    try:
        assert c.port not in tc.online_ports() and (c.dir / "familiar.env").exists()
    finally:
        tc.cleanup(c.home)
    assert not c.dir.exists()
