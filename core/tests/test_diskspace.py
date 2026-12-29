# 磁盘空间闸与低水位三档（diskspace.py）、周期清理（retention.daily / sweep_tmp / rotate_log）、观察按来源前缀的保留期（ingest ttl.by_prefix）。
# 剩余空间一律用假的 statvfs，时间用假时钟，不看跑测试那台机器。跑：uv run pytest tests/test_diskspace.py
from __future__ import annotations

import os
import types

import pytest

from pam.base import diskspace
from pam.store import retention
from pam.base.diskspace import GB, DiskLow

T0 = 1_800_000_000.0
DAY = 86400.0


class Disk:
    """假的 statvfs：free 字节可改。"""

    def __init__(self, free: float):
        self.free = int(free)
        self.calls = 0

    def __call__(self, path: str):
        self.calls += 1
        return types.SimpleNamespace(f_bavail=self.free // 4096, f_frsize=4096, f_blocks=1 << 30)


@pytest.fixture
def disk(monkeypatch):
    d = Disk(100 * GB)
    monkeypatch.setattr(diskspace, "statvfs", d)
    monkeypatch.setenv("PAM_DISK_TIERS", "1")
    monkeypatch.setattr(diskspace, "_state", {})
    now = [1000.0]
    monkeypatch.setattr(diskspace, "clock", lambda: now[0])
    d.now = now
    return d


def test_free_bytes_and_ensure(disk, tmp_path):
    disk.free = 5 * GB
    assert diskspace.free_bytes(tmp_path / "not" / "yet") == 5 * GB  # 还没建的路径看最近一层存在的上级
    assert diskspace.ensure(tmp_path, 1 * GB, reserve=0) == 5 * GB
    with pytest.raises(DiskLow) as e:
        diskspace.ensure(tmp_path, 4.5 * GB)  # 默认保底 = readonly 那一档（用户电脑 1 GB）
    assert e.value.code == "disk_full" and e.value.free == 5 * GB and "只剩 5.0 GB" in str(e.value)


def test_profiles_and_levels(disk, monkeypatch):
    monkeypatch.setattr(diskspace.sys, "platform", "darwin")
    assert diskspace.profile() == "desktop"
    assert diskspace.thresholds() == {"low": 10 * GB, "critical": 3 * GB, "readonly": 1 * GB}
    assert [diskspace.level_for(x * GB) for x in (11, 9, 2.9, 0.5)] == ["ok", "low", "critical", "readonly"]
    monkeypatch.setattr(diskspace.sys, "platform", "linux")
    assert diskspace.profile() == "server" and diskspace.level_for(15 * GB) == "low"
    monkeypatch.setattr(diskspace, "pol", lambda k, d: {"profile": "desktop", "desktop.low_gb": 50.0}.get(k, d))
    assert diskspace.profile() == "desktop" and diskspace.level_for(40 * GB) == "low"


def fake_app(tmp_path, events=None):
    bus = types.SimpleNamespace(emit=lambda t, p: (events if events is not None else []).append((t, p)))
    return types.SimpleNamespace(cfg=types.SimpleNamespace(data_dir=tmp_path), bus=bus)


def test_state_cached_and_emits_on_change(disk, tmp_path, monkeypatch):
    monkeypatch.setattr(diskspace.sys, "platform", "darwin")
    ev = []
    app = fake_app(tmp_path, ev)
    assert diskspace.level(app) == "ok" and not ev
    disk.free = 2 * GB
    assert diskspace.level(app) == "ok"  # check_s 内复用上一次量的
    disk.now[0] += 61
    assert diskspace.level(app) == "critical"
    assert ev == [("storage.level", {"level": "critical", "free": 2 * GB, "profile": "desktop"})]
    disk.now[0] += 61
    diskspace.level(app)
    assert len(ev) == 1  # 档位没变不再发


def test_blocked_by_tier(disk, tmp_path, monkeypatch):
    monkeypatch.setattr(diskspace.sys, "platform", "win32")
    app = fake_app(tmp_path)
    expect = {11: set(), 9: {"backup", "rewrite", "bulk_ingest"}, 2: {"backup", "rewrite", "bulk_ingest", "ingest", "background"},
              0.5: {"backup", "rewrite", "bulk_ingest", "ingest", "background", "record"}}
    for free, stopped in expect.items():
        disk.free = int(free * GB)
        diskspace.state(app, fresh=True)
        got = {w for w in ("backup", "rewrite", "bulk_ingest", "ingest", "background", "record") if diskspace.blocked(app, w)}
        assert got == stopped, free
    assert "只读" in diskspace.blocked(app, "record")
    assert diskspace.is_bulk("agent.cursor") and diskspace.is_bulk("mac.fs") and not diskspace.is_bulk("android.notifications")


async def test_ingest_background_memory_follow_tiers(app, disk, monkeypatch):
    monkeypatch.setattr(diskspace.sys, "platform", "darwin")
    app.ingest.register_source("agent.cursor", platform="core", origin_kind="agent_runtime")
    app.ingest.register_source("android.sms", platform="android", origin_kind="device")
    item = {"kind": "session", "text": "一段对话"}
    disk.free = 9 * GB  # low：大批采集停，别的照常
    diskspace.state(app, fresh=True)
    with pytest.raises(DiskLow):
        app.ingest.put_observations("agent.cursor", [item])
    assert app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "短信 1"}]) == 1
    assert not app.background.paused()
    disk.free = 2 * GB  # critical：都不写，后台停
    diskspace.state(app, fresh=True)
    with pytest.raises(DiskLow):
        app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "短信 2"}])
    assert app.background.paused()
    assert (await app.memory.note("他喜欢喝乌龙茶", explicit=True))["status"] != "skipped"
    disk.free = GB // 2  # readonly：不记新东西
    diskspace.state(app, fresh=True)
    r = await app.memory.note("他喜欢喝红茶", explicit=True)
    assert r["status"] == "skipped" and "只读" in r["reason"]
    assert app.memory.append("一条待整理") == ""
    disk.free = 50 * GB  # 空间回来了：照常
    diskspace.state(app, fresh=True)
    assert app.ingest.put_observations("agent.cursor", [item]) == 1 and not app.background.paused()


async def test_rpc_maps_disk_low_to_disk_full(app):
    async def boom(p, conn):
        raise DiskLow(10, 1, "/x", "这台机器只剩 1 B")

    from pam.entry.rpc import Rpc
    from pam.base.rpc_base import Route, RpcError

    rpc = Rpc(app, background=lambda c: None)
    rpc.register([Route("test.boom", boom, owner="test")])
    with pytest.raises(RpcError) as e:
        await rpc.call("test.boom", {})
    assert e.value.code == "disk_full" and "只剩" in str(e.value)


def test_agent_observations_kept_30_days_others_90(app, monkeypatch):
    from pam import ingest as ing_mod

    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    app.ingest.register_source("android.sms", platform="android", origin_kind="device")
    assert ing_mod.ttl_days("agent.codex") == 30 and ing_mod.ttl_days("android.sms") == 90
    for i in range(5):
        app.ingest.put_observations("agent.codex", [{"kind": "session", "text": f"会话 {i}"}])
        app.ingest.put_observations("android.sms", [{"kind": "sms", "text": f"短信 {i}"}])
    # 两个库各有 5 条已摘要记录，都按升级前的 90 天保存时间设置。
    times = (T0 - 31 * DAY, T0 - 31 * DAY, T0 + 59 * DAY)
    with app.db.write() as c:
        assert c.execute("UPDATE observations SET created_at=?, summarized_at=?, ttl_until=? WHERE source='android.sms'", times).rowcount == 5
    with app.agent_db.write() as c:
        assert c.execute("UPDATE agent_observations SET created_at=?, summarized_at=?, ttl_until=? WHERE source='agent.codex'", times).rowcount == 5
    app.ingest.put_observations("agent.codex", [{"kind": "session", "text": "还没摘要"}])  # 没摘要的不过期
    real = ing_mod.pol
    monkeypatch.setattr(ing_mod, "pol", lambda k, d: {"ttl.batch": 2, "ttl.pause_ms": 0}.get(k, real(k, d)))
    r = app.ingest.purge_expired(at=T0)
    assert r["observations"] == 5
    assert app.db.all("SELECT source FROM observations") == [{"source": "android.sms"}] * 5
    assert app.agent_db.all("SELECT source, summarized_at FROM agent_observations") == [{"source": "agent.codex", "summarized_at": None}]
    # 单源规则优先于前缀
    monkeypatch.setattr(ing_mod, "pol", lambda k, d: {"ttl.batch": 2, "ttl.pause_ms": 0, "ttl.by_source": {"agent.codex": 60}}.get(k, real(k, d)))
    assert ing_mod.ttl_days("agent.codex") == 60


def test_sweep_tmp_only_old_files(tmp_path):
    tmp = tmp_path / "tmp"
    (tmp / "a" / "b").mkdir(parents=True)
    old, new = tmp / "a" / "b" / "old.png", tmp / "new.wav"
    old.write_bytes(b"x" * 10)
    new.write_bytes(b"y" * 20)
    os.utime(old, (T0 - 8 * DAY, T0 - 8 * DAY))
    os.utime(new, (T0 - 1 * DAY, T0 - 1 * DAY))
    for d in (tmp / "a" / "b", tmp / "a"):
        os.utime(d, (T0 - 8 * DAY, T0 - 8 * DAY))
    r = retention.sweep_tmp(tmp, T0, days=7)
    assert r == {"files": 1, "bytes": 10} and new.exists() and not (tmp / "a" / "b").exists()


def test_rotate_log_keeps_n(tmp_path):
    log = tmp_path / "pam-core.log"
    for i in range(5):
        log.write_bytes(bytes([65 + i]) * 3000)
        assert retention.rotate_log(log, max_mb=2000 / (1 << 20), keep=3)
    assert log.stat().st_size == 0
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["pam-core.log", "pam-core.log.1", "pam-core.log.2", "pam-core.log.3"]
    assert (tmp_path / "pam-core.log.1").read_bytes()[:1] == b"E" and (tmp_path / "pam-core.log.3").read_bytes()[:1] == b"C"
    log.write_bytes(b"z" * 100)
    assert not retention.rotate_log(log, max_mb=2000 / (1 << 20), keep=3)  # 没超过不动


def test_rotate_log_untouched_when_file_is_held(tmp_path, monkeypatch):
    """Windows 上 cmd 的重定向占着 pam-core.log、截不断：什么都不能动（不复制、不挪名、不丢最旧的备份），整个进程只记一次原因。"""
    import builtins
    import logging

    log = tmp_path / "pam-core.log"
    log.write_bytes(b"N" * 3000)
    for i, c in ((1, b"1"), (2, b"2"), (3, b"3")):
        (tmp_path / f"pam-core.log.{i}").write_bytes(c * 10)
    real = builtins.open

    def deny(file, mode="r", *a, **k):
        if str(file) == str(log) and "+" in mode:
            raise PermissionError(13, "Permission denied")
        return real(file, mode, *a, **k)

    retention._ROTATE_WARNED.clear()
    monkeypatch.setattr(builtins, "open", deny)
    records: list[logging.LogRecord] = []
    h = logging.Handler()
    h.emit = records.append  # type: ignore[method-assign]
    retention.log.addHandler(h)
    try:
        for _ in range(3):
            assert not retention.rotate_log(log, max_mb=2000 / (1 << 20), keep=3)
    finally:
        retention.log.removeHandler(h)
    assert log.read_bytes() == b"N" * 3000
    assert [(tmp_path / f"pam-core.log.{i}").read_bytes()[:1] for i in (1, 2, 3)] == [b"1", b"2", b"3"]
    assert not (tmp_path / "pam-core.log.4").exists()
    assert len([r for r in records if r.levelno == logging.WARNING]) == 1


def test_serve_stderr_quiet_when_shell_captures_it(monkeypatch):
    """壳把 stderr 接进 pam-core.log（PAM_CORE_LOG）时控制台只留 WARNING+，完整日志在会轮转的 logs/core.log；没接时不动。"""
    import logging

    from pam import cli

    root = logging.getLogger()
    h = logging.StreamHandler()
    h.setLevel(logging.INFO)
    root.addHandler(h)
    try:
        monkeypatch.delenv("PAM_CORE_LOG", raising=False)
        cli._quiet_captured_stderr()
        assert h.level == logging.INFO
        monkeypatch.setenv("PAM_CORE_LOG", "x.log")
        cli._quiet_captured_stderr()
        assert h.level == logging.WARNING
    finally:
        root.removeHandler(h)


def test_daily_runs_once_a_day(app):
    (app.ws.root / "tmp").mkdir(exist_ok=True)
    f = app.ws.root / "tmp" / "x.bin"
    f.write_bytes(b"1")
    os.utime(f, (T0 - 10 * DAY, T0 - 10 * DAY))
    out = app.cfg.data_dir / "work" / "out"  # 后台命令的输出文件也按 tmp 的保留期清
    out.mkdir(parents=True)
    (out / "proc_old.log").write_bytes(b"old")
    (out / "proc_new.log").write_bytes(b"new")
    os.utime(out / "proc_old.log", (T0 - 10 * DAY, T0 - 10 * DAY))
    os.utime(out / "proc_new.log", (T0 - 1 * DAY, T0 - 1 * DAY))
    r = retention.daily(app, app.db, T0)
    assert r["tmp"]["files"] == 1 and r["cmd_out"]["files"] == 1 and not (out / "proc_old.log").exists() and (out / "proc_new.log").exists()
    assert retention.daily(app, app.db, T0 + 3600) is None
    assert retention.daily(app, app.db, T0 + DAY) is not None
