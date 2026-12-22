# X07 六处向上回调反转：下层提供登记口，上层装配时登记；没登记按「没有」处理，同名重复登记就覆盖。
# 运行：cd core && uv run pytest tests/test_upward_callbacks.py -q
from __future__ import annotations

import asyncio
import types
from pathlib import Path

import pytest

from pam.conf import config
from pam.store import db_salvage, events
from pam.base import diskspace
from pam.mem import history_loop
from pam.store.db import now
from pam.base.diskspace import GB
from pam.guard.safety import Redactor
from pam.base.turn_context import REMOTE



# ---------- 1. auth → history_loop：device.removed ----------
def _seed_device(app, node="macF"):
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO devices(node_id, platform, display_name, created_at) VALUES(?,?,?,?)", (node, "macos", "朋友的 Mac", t))
        c.execute("INSERT INTO history_candidates(cand_id, project, path, device, name, status, last_at, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  ("c1", "p1", "/p/f", node, "f", "queued", t, t, t))


def _cand(app) -> str:
    return app.db.one("SELECT status FROM history_candidates WHERE cand_id='c1'")["status"]


async def test_remove_device_goes_through_internal_event(app):
    _seed_device(app)
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(ev) if ev["event"] == events.DEVICE_REMOVED else None)
    app.auth.remove_device("macF")
    assert _cand(app) == "removed"
    assert len(seen) == 1 and seen[0]["payload"] == {"node_id": "macF"}
    assert seen[0].get("internal") and seen[0]["seq"] is None  # 进程内：带 internal 标记、没有 seq
    assert events.DEVICE_REMOVED in events.INTERNAL
    assert not app.db.all("SELECT 1 FROM events WHERE type=?", (events.DEVICE_REMOVED,))  # 不写 events 表


async def test_remove_device_observer_runs_in_loop_thread_synchronously(app):
    """(a) 在事件循环线程里调 remove_device：返回时候选已经收起。"""
    _seed_device(app)
    app.bus.bind_loop()
    app.auth.remove_device("macF")
    assert _cand(app) == "removed"


async def test_remove_device_from_other_thread_is_deferred_to_loop(app):
    """在别的线程里发：观察者排到事件循环里稍后执行（events._dispatch）。"""
    _seed_device(app)
    app.bus.bind_loop()
    await asyncio.to_thread(app.auth.remove_device, "macF")
    for _ in range(50):
        if _cand(app) == "removed":
            break
        await asyncio.sleep(0.02)
    assert _cand(app) == "removed"


async def test_observer_failure_does_not_break_remove_device(app, monkeypatch, caplog):
    """(b) 观察者抛异常：remove_device 照常完成（设备已移除、revoked 已调），异常只进日志——与改之前（drop_device 出错抛给调用方）不同。"""
    _seed_device(app)

    def boom(app_, device):
        raise RuntimeError("drop failed")

    monkeypatch.setattr(history_loop, "drop_device", boom)
    revoked: list[int] = []
    monkeypatch.setattr(app.auth, "revoked", lambda: revoked.append(1))
    app.auth.remove_device("macF")
    assert app.db.one("SELECT removed_at FROM devices WHERE node_id='macF'")["removed_at"] is not None
    assert revoked == [1]
    assert "event observer on device.removed" in caplog.text


async def test_remove_device_event_passes_both_gates(app):
    """(c) REMOTE.intercept 开着、或模块开关关着：device.removed 照样送到观察者。"""
    _seed_device(app)
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(ev) if ev["event"] == events.DEVICE_REMOVED else None)
    remote = types.SimpleNamespace(intercept=lambda name, payload: name.startswith(("delta.", "approval.", "subagents.", "sessions.", "agent.", "todo.")))
    tok = REMOTE.set(remote)
    try:
        app.bus.emit(events.DEVICE_REMOVED, {"node_id": "macF"})
    finally:
        REMOTE.reset(tok)
    assert _cand(app) == "removed" and len(seen) == 1
    with app.db.write() as c:
        c.execute("UPDATE history_candidates SET status='queued' WHERE cand_id='c1'")
    assert app.modules._owner("events", events.DEVICE_REMOVED) is None  # 没有模块认领这个事件名，开关挡不住
    assert app.modules.event_ok(events.DEVICE_REMOVED)  # 没有模块认领这个事件名：开关挡不住
    app.bus.emit(events.DEVICE_REMOVED, {"node_id": "macF"})
    assert _cand(app) == "removed" and len(seen) == 2


def test_devices_removed_is_only_a_method_name():
    src = Path(__file__).resolve().parents[1] / "src" / "pam"
    hits = {p.name for p in src.rglob("*.py") if '"devices.removed"' in p.read_text(encoding="utf-8")}
    assert hits == {"device_purge.py", "route_params.py"}  # 后者是 proto/methods.json 生成的参数表，只是方法名清单


# ---------- 2. diskspace.set_var_source ----------
@pytest.fixture
def tiers(monkeypatch):
    monkeypatch.setenv("PAM_DISK_TIERS", "1")
    monkeypatch.setattr(diskspace, "profile", lambda: "server")
    saved = diskspace._var_source
    yield
    diskspace.set_var_source(saved)


def _src(values: dict, migrated=()):
    return diskspace.VarSource(lambda n: values.get(n, diskspace.UNSET), lambda n: n in migrated)


def test_var_source_lines_come_from_registered_source(tiers):
    diskspace.set_var_source(_src({"PAM_DISK_LOW": 30 * GB, "PAM_DISK_CRITICAL": None}, migrated=("PAM_DISK_READONLY",)))
    assert diskspace.thresholds() == {"low": 30 * GB, "critical": 5 * GB, "readonly": 2 * GB}
    diskspace.set_var_source(_src({"PAM_DISK_LOW": 31 * GB}))  # 重复登记：覆盖
    assert diskspace.thresholds()["low"] == 31 * GB


def test_var_source_missing_means_policy(tiers):
    diskspace.set_var_source(None)
    assert diskspace.thresholds() == {"low": 20 * GB, "critical": 5 * GB, "readonly": 2 * GB}  # 不抛错、走 policy


def test_runtime_vars_registers_itself():
    from pam.runtime import vars as v

    assert diskspace._var_source is not None and diskspace._var_source.unset is v.UNSET


# ---------- 3. config.register_check ----------
@pytest.fixture
def checks():
    saved = dict(config._CHECKS)
    yield
    config._CHECKS.clear()
    config._CHECKS.update(saved)


def test_register_check_keeps_error_text_and_can_be_absent(checks):
    import pam.tools.web.search_providers  # noqa: F401  加载时登记
    from pam.tools.web.search_providers import list_providers
    with pytest.raises(ValueError) as e:
        config._check_backends(["gork"])
    # 可用名单跟着注册表走：新加提供者（exa / brave / tavily …）不该再改这句断言
    assert str(e.value) == (f"[search] backends 包含未注册的提供者 ['gork']。可用提供者: {', '.join(list_providers())}。"
                            f"提示：检查拼写（如 'gork' -> 'grok'）")
    config.register_check("search.backends", None)
    assert config._check_backends(["gork", "grok", "grok"]) == ["gork", "grok"]  # 没登记：不校验、不抛错，去重保序
    config.register_check("search.backends", lambda names: ([], []))
    config.register_check("search.backends", lambda names: (["x"], ["a", "b"]))  # 重复登记：覆盖
    with pytest.raises(ValueError, match="可用提供者: a, b"):
        config._check_backends(["x"])


def test_search_providers_registered_after_app_import(checks):
    import pam.app  # noqa: F401

    assert "search.backends" in config._CHECKS


def test_app_open_rejects_bad_backend(tmp_path):
    import pam.app  # noqa: F401
    from pam.app import App
    from pam.conf.config_check import ConfigError

    (tmp_path / "config.toml").write_text('[search]\nbackends = ["gork"]\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        App.open(tmp_path)


# ---------- 4. Redactor.add_secret_source ----------
def _redactor(tmp_path):
    return Redactor(types.SimpleNamespace(cfg=types.SimpleNamespace(providers=[], data_dir=tmp_path), connectors=None, db=None), types.SimpleNamespace(providers=[], data_dir=tmp_path))


def test_secret_source_masks_mcp_password_file(tmp_path):
    from pam.tools.mcp import mcp_client

    sec = tmp_path / "s.key"
    sec.write_text("mcp-secret-value-12345\n")
    (tmp_path / "mcp_servers.toml").write_text(f'[servers.a]\ncommand = "x"\n[servers.a.env]\nAPI_KEY = "password_file:{sec}"\n', encoding="utf-8")
    r = _redactor(tmp_path)
    assert "mcp-secret-value-12345" not in r.values()  # 没登记：不读、不抛错
    r.add_secret_source(mcp_client.secret_files)
    r.add_secret_source(mcp_client.secret_files)  # 重复登记只算一次
    assert len(r._secret_sources) == 1
    assert "mcp-secret-value-12345" in r.values()


def test_app_registers_mcp_secret_source(app):
    from pam.tools.mcp import mcp_client

    assert mcp_client.secret_files in app.redactor._secret_sources


# ---------- 5. 方法名单 ----------
async def test_hooks_list_still_registered(app):
    from pam.entry.rpc import Rpc

    app.modules.set("hooks", True)  # 模块默认关：关着时 call() 回 module_disabled
    rpc = Rpc(app, background=lambda c: None)
    assert rpc._table.handler("hooks.list") and rpc._table.handler("modules.list")
    out = await rpc.call("hooks.list", {}, types.SimpleNamespace(node_ids={"n"}))
    assert set(out) == {"hooks", "runs"}


# ---------- 6. db_salvage.announce ----------
def test_announce_requires_backups_argument(app):
    with pytest.raises(TypeError):
        db_salvage.announce(app, {"copied": 1})  # type: ignore[call-arg]


def test_announce_uses_no_backup_text_when_backups_fail(app):
    seen: list[bool] = []
    real = db_salvage.note_text
    posted: list[str] = []
    app.session_store.post_agent_message = lambda sid, text, meta=None: posted.append(text)
    db_salvage.note_text = lambda res, has_backup: (seen.append(has_backup), real(res, has_backup))[1]
    try:
        def broken(a):
            raise OSError("no backups")

        db_salvage.announce(app, {"copied": 3, "file": "x"}, broken)
    finally:
        db_salvage.note_text = real
    assert seen == [False] and len(posted) == 1
