# 运行环境管理步 5：变量归并（设计文档 §5.2 / §6，§10 V1 / V2 / V5）。一个量一个家；一律在线（M60 删了四个组开关）。
# 逐个量的用例都是「关着行为不变 / 开着读新家 / 旧入口只迁一次」三件事；全是假 statvfs / 临时数据目录，不起浏览器、不碰网络。
# 跑：uv run pytest tests/test_runtime_vars.py
from __future__ import annotations

from pam.base.respath import pkg_file
import json
import re
import types
from pathlib import Path

import pytest
from runtime_support import ev_recent, ev_reset

from pam.conf import config_table, familiar_env
from pam.base import design, diskspace
from pam.store import workspace
from pam.runtime import procs
from pam.jobs import run_center
from pam.browser import agent as bagent
from pam.browser import install as binstall
from pam.browser import lease as blease
from pam.browser import manager as bmanager
from pam.browser import runtime as bruntime
from pam.runtime import pools
from pam.runtime import vars as v

GB = 1 << 30


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    v.reset()
    for n in ("PAM_BROWSER_LEASE_TTL_S", "PAM_BROWSER_CONTROL_TTL_S", "PAM_BROWSER_RESTORE_WINDOW_S", "PAM_BROWSER_CLOSED_KEEP_S", "PAM_BROWSER_REAP_S",
              "PAM_BROWSER_MAX_STEPS", "PAM_BROWSER_SPECIALIST_STEPS", "PAM_BROWSER_FILE_CHOOSER_WAIT_S", "PAM_BROWSER_TAKEOVER_WAIT_S",
              "PAM_BROWSER_AUTOINSTALL", "PAM_BROWSER_LEASE_S", "PAM_BROWSER_CONTROL_S", "PAM_BROWSER_RESTORE_S", "PAM_BROWSER_DISPLAY_BASE",
              "PAM_BROWSER_VNC_BASE", "PAM_BROWSER_WS_BASE"):
        monkeypatch.delenv(n, raising=False)
    yield
    v.reset()


def put(app, **kv) -> None:
    familiar_env.update(Path(app.cfg.data_dir), {k: str(x) for k, x in kv.items()})
    v.reset()


def migrated_list(app) -> list[str]:
    return json.loads(app.db.kv_get(v.MIGRATED_KV) or "[]")


# ---------- 配置表：新种类 + 资源上限分组 ----------
@pytest.mark.parametrize("name,raw,want", [
    ("PAM_BROWSER_LEASE_S", "2h", 7200.0), ("PAM_BROWSER_LEASE_S", "90", 90.0), ("PAM_BROWSER_LEASE_S", "1.5m", 90.0),
    ("PAM_EXEC_MEMORY_MAX", "2G", 2 << 30), ("PAM_EXEC_MEMORY_MAX", "512M", 512 << 20), ("PAM_EXEC_MEMORY_MAX", "2048", 2048),
    ("PAM_EXEC_CPU_QUOTA", "100%", 100), ("PAM_EXEC_TASKS_MAX", "256", 256), ("PAM_BROWSER_AUTOINSTALL", "0", False), ("PAM_BROWSER_AUTOINSTALL", "yes", True),
])
def test_typed_parses_each_kind(name, raw, want):
    assert config_table.validate_value(name, raw) is None
    assert config_table.typed(name, raw) == want


@pytest.mark.parametrize("name,raw", [
    ("PAM_BROWSER_LEASE_S", "两小时"), ("PAM_BROWSER_LEASE_S", "-5"), ("PAM_EXEC_MEMORY_MAX", "lots"), ("PAM_EXEC_TASKS_MAX", "3"),  # 低于 min
    ("PAM_EXEC_TASKS_MAX", "99999"), ("PAM_BROWSER_WINDOWS_MAX", "65"), ("PAM_BROWSER_AUTOINSTALL", "maybe"), ("PAM_EXEC_CPU_QUOTA", "fast"),
])
def test_validate_rejects_bad_values_with_a_hint(name, raw):
    assert config_table.validate_value(name, raw)


def test_table_is_consistent_and_resources_group_has_the_vars():
    assert config_table.problems() == []
    names = {x["name"] for g in config_table.load()["groups"] if g["id"] == "resources" for x in g["vars"]}
    assert {"PAM_BG_COMMANDS_MAX", "PAM_BROWSER_WINDOWS_MAX", "PAM_DISK_LOW", "PAM_EXEC_MEMORY_MAX", "PAM_BROWSER_MEMORY_MAX"} <= names


# ---------- V1 / V2 / V5：一个量一个家 ----------
def test_every_legacy_name_is_classified_and_never_a_table_var():
    """V2：旧入口的名字不在配置表里（不会两个名字管同一个量）；每个旧名字都在附录 legacy_entries 里挂了名。"""
    table = {x["name"] for g in config_table.load()["groups"] for x in g["vars"]}
    legacy = {n for g in config_table.load()["internal"] if g["id"] == "legacy_entries" for n in g["names"]}
    legacy_envs = {"PAM_MIN_DISK_GB", "PAM_BROWSER_RESTORE_WINDOW_S", "PAM_BROWSER_LEASE_TTL_S", "PAM_BROWSER_CONTROL_TTL_S",
                   "PAM_BROWSER_MAX_STEPS", "PAM_BROWSER_SPECIALIST_STEPS", "PAM_BROWSER_FILE_CHOOSER_WAIT_S", "PAM_BROWSER_TAKEOVER_WAIT_S"}
    assert legacy_envs <= legacy
    assert not (legacy & table)


def test_resource_env_names_read_in_code_are_all_classified():
    """V5：src 里读到的资源类环境变量（磁盘 / 浏览器 / 命令）都在表里、旧入口、保护开关或测试钩子里，没有未登记的第四种。"""
    t = config_table.load()
    known = {x["name"] for g in t["groups"] for x in g["vars"]} | {n for g in t["internal"] for n in g.get("names", [])}
    known_prefixes = {p for g in t["internal"] for p in g.get("prefixes", [])} | {k for k in known if k.endswith("_")}
    src = Path(pkg_file("config_table")).parent
    seen = set()
    for p in src.rglob("*.py"):
        for m in re.finditer(r"""["'](PAM_(?:BROWSER|EXEC|DISK|MIN_DISK|BG|RESOURCE)[A-Z_]*)["']""", p.read_text(encoding="utf-8")):
            seen.add(m.group(1))
    unknown = {n for n in seen if n not in known and n not in known_prefixes and not any(n.startswith(prefix) for prefix in known_prefixes)}
    assert not unknown, unknown


def test_workspace_has_a_single_disk_gate():
    """原来 workspace 里还有一份「diskspace 导入不了时」的内联闸（保底 1 GB），是第四套线，已删。"""
    assert workspace.disk_ensure is diskspace.ensure and workspace.DiskLow is diskspace.DiskLow
    assert "ImportError" not in Path(workspace.__file__).read_text(encoding="utf-8").split("TEMPLATES =")[0]


# ---------- vars.get / resolve ----------
def test_get_unset_bad_and_blank(app):
    assert v.get("PAM_BROWSER_LEASE_S", app) is v.UNSET
    put(app, PAM_BROWSER_LEASE_S="30m")
    assert v.get("PAM_BROWSER_LEASE_S", app) == 1800.0
    put(app, PAM_BROWSER_LEASE_S="soon")
    assert v.get("PAM_BROWSER_LEASE_S", app) is v.UNSET  # 写坏了按没写，不抛
    put(app, PAM_EXEC_MEMORY_MAX="")
    assert v.get("PAM_EXEC_MEMORY_MAX", app) is None  # 写成空 = 不限（blank=empty）
    with pytest.raises(KeyError):
        v.get("PAM_" + "NOT_A_VAR", app)


def test_resolve_order_explicit_then_legacy_then_default(app, monkeypatch):
    assert v.resolve("PAM_BROWSER_LEASE_S", "PAM_BROWSER_LEASE_TTL_S", app) == 7200.0
    monkeypatch.setenv("PAM_BROWSER_LEASE_TTL_S", "600")
    assert v.resolve("PAM_BROWSER_LEASE_S", "PAM_BROWSER_LEASE_TTL_S", app) == 600.0
    put(app, PAM_BROWSER_LEASE_S="5m")
    assert v.resolve("PAM_BROWSER_LEASE_S", "PAM_BROWSER_LEASE_TTL_S", app) == 300.0  # familiar.env 优先
    app.db.kv_set(v.MIGRATED_KV, json.dumps(["PAM_BROWSER_LEASE_S"]))
    familiar_env.update(Path(app.cfg.data_dir), {"PAM_BROWSER_LEASE_S": ""})
    v.reset()
    assert v.resolve("PAM_BROWSER_LEASE_S", "PAM_BROWSER_LEASE_TTL_S", app) == 7200.0  # 迁过了：旧环境变量不再读


# ---------- 磁盘三套并一套 ----------
@pytest.fixture
def tiers(monkeypatch):
    monkeypatch.setenv("PAM_DISK_TIERS", "1")
    monkeypatch.setattr(diskspace, "profile", lambda: "server")


def test_disk_reads_one_set_of_lines_from_familiar_env(app, tiers):
    assert diskspace.thresholds() == {"low": 20 * GB, "critical": 5 * GB, "readonly": 2 * GB}
    put(app, PAM_DISK_LOW="30G", PAM_DISK_CRITICAL="8G", PAM_DISK_READONLY="3G")
    assert diskspace.thresholds() == {"low": 30 * GB, "critical": 8 * GB, "readonly": 3 * GB}
    assert diskspace.env_floor_gb(app, 20) == 30  # 开新环境的线 = 分档的 low，不再是另一个 min_disk_gb


def test_disk_desktop_defaults_follow_the_machine_type(app, monkeypatch):
    monkeypatch.setenv("PAM_DISK_TIERS", "1")
    monkeypatch.setattr(diskspace, "profile", lambda: "desktop")
    assert diskspace.thresholds() == {"low": 10 * GB, "critical": 3 * GB, "readonly": 1 * GB}


def test_disk_tiers_zero_test_hook_still_means_no_lines(app, monkeypatch):
    monkeypatch.setenv("PAM_DISK_TIERS", "0")
    assert diskspace.thresholds() == {"low": 0, "critical": 0, "readonly": 0}
    assert diskspace.env_floor_gb(app, 20) == 0


def test_new_env_is_refused_at_or_below_the_low_line(app, tiers, monkeypatch):
    """L9：开新环境前看分档的 low 线（比 readonly 更早拦）。"""
    Usage = types.SimpleNamespace
    monkeypatch.setattr(procs.shutil, "disk_usage", lambda p: Usage(total=1000 * GB, used=0, free=15 * GB))
    app.cfg.min_disk_gb = 10
    assert procs.disk_low(diskspace.env_floor_gb(app, app.cfg.min_disk_gb), "/", str(app.cfg.data_dir)) != ""  # 15 < low 20：拦


# ---------- L9：到只读档，已有环境 paused，不收进程 ----------
def _reg(app, owner="job1"):
    return app.runtime_env.registry.register("browser", "window", [], owner=owner)


def test_readonly_pauses_running_envs_and_resumes_on_recovery(app):
    ev_reset(app)
    a, b = _reg(app), _reg(app, "self")
    app.runtime_env.registry.set_state(b, "stopping")
    app.runtime_env.disk_level_changed("critical", "readonly")
    assert app.runtime_env.registry.get(a)["state"] == "paused" and app.runtime_env.registry.get(a)["reason"] == "disk_readonly"
    assert app.runtime_env.registry.get(b)["state"] == "stopping"  # 已经在收的不动
    assert [e["kind"] for e in ev_recent(app)] == ["lease.paused"] and ev_recent(app)[0]["owner"] == "job1"
    app.runtime_env.disk_level_changed("readonly", "low")
    assert app.runtime_env.registry.get(a)["state"] == "running"


def test_diskspace_state_calls_the_hook_on_level_change(app, tiers, monkeypatch):
    box = [100 * GB]
    monkeypatch.setattr(diskspace, "statvfs", lambda p: types.SimpleNamespace(f_bavail=box[0] // 4096, f_frsize=4096))
    monkeypatch.setattr(diskspace, "_state", {})
    a = _reg(app)
    assert diskspace.state(app, fresh=True)["level"] == "ok"
    box[0] = GB
    assert diskspace.state(app, fresh=True)["level"] == "readonly"
    assert app.runtime_env.registry.get(a)["state"] == "paused"
    box[0] = 100 * GB
    assert diskspace.state(app, fresh=True)["level"] == "ok"
    assert app.runtime_env.registry.get(a)["state"] == "running"


# ---------- 上限：命令 / 浏览器 / 后台命令 / 窗口数 ----------
def test_limits_on_familiar_env_wins_and_unset_keeps_config_toml(app):
    app.cfg.exec_limits = {"memory_max": "3G", "cpu_quota": "150%", "tasks_max": "300"}
    put(app, PAM_EXEC_MEMORY_MAX="1G", PAM_BROWSER_TASKS_MAX="120")
    assert v.limits(app, "exec") == {"memory_max": "1G", "cpu_quota": "150%", "tasks_max": "300"}
    assert v.limits(app, "browser")["tasks_max"] == 120 or v.limits(app, "browser")["tasks_max"] == "120"


def test_limits_blank_means_unlimited(app):
    put(app, PAM_EXEC_MEMORY_MAX="")
    assert v.limits(app, "exec")["memory_max"] == ""


def test_every_consumer_reads_the_same_limits(app):
    """限额的读取点只有 vars.limits 一条路：nesting / pools 的声明值和 vars.limits 一致。"""
    put(app, PAM_EXEC_MEMORY_MAX="1G")
    from pam.runtime import nesting

    assert nesting.declared_for(app, "cmd")["memory_max"] == "1G"
    assert pools.limits_for(app, "cmd")[0]["memory_max"] == "1G"


def test_bg_commands_max(app):
    put(app, PAM_BG_COMMANDS_MAX="3")
    assert run_center.limit("runs.bg_commands", 8) == 3
    assert run_center.limit("runs.total_subagents", 4) == design.policy("runs").get("runs.total_subagents", 4)  # 别的键不受影响


def test_window_capacity_reads_table_var(app):
    put(app, PAM_BROWSER_WINDOWS_MAX="2")
    assert pools.window_capacity(app) == 2


# ---------- 窗口：租约 / 保留期 / 端口 / 自动安装 ----------
def test_lease_ttls(app, monkeypatch):
    monkeypatch.setenv("PAM_BROWSER_LEASE_TTL_S", "600")
    assert blease.lease_ttl() == 600.0  # 没写 familiar.env：旧环境变量还认
    put(app, PAM_BROWSER_LEASE_S="1h", PAM_BROWSER_CONTROL_S="30")
    assert blease.lease_ttl() == 3600.0 and blease.control_ttl() == 30.0
    t = blease.BrowserTask(task_id="t1", owner="x") if "owner" in blease.BrowserTask.__dataclass_fields__ else None
    if t is not None:
        assert t.lease_ttl_s == 3600.0 and t.control_ttl_s == 30.0


def test_windows_retention_and_waits(app, monkeypatch):
    put(app, PAM_BROWSER_RESTORE_S="1h", PAM_BROWSER_CLOSED_KEEP_S="2h")
    assert (bmanager.restore_window_s(), bmanager.closed_keep_s()) == (3600.0, 7200.0)


def test_windows_legacy_env_still_read_until_marked_migrated(app, monkeypatch):
    monkeypatch.setenv("PAM_BROWSER_RESTORE_WINDOW_S", "1000")
    assert bmanager.restore_window_s() == 1000.0


def test_ports_bases(app):
    assert (bruntime.display_base(), bruntime.vnc_base(), bruntime.ws_base()) == (bruntime.DISPLAY_BASE, bruntime.VNC_BASE, bruntime.WS_BASE)
    put(app, PAM_BROWSER_DISPLAY_BASE="120", PAM_BROWSER_VNC_BASE="6100", PAM_BROWSER_WS_BASE="7100")
    assert (bruntime.display_base(), bruntime.vnc_base(), bruntime.ws_base()) == (120, 6100, 7100)


def test_autoinstall_switch(app, monkeypatch):
    put(app, PAM_BROWSER_AUTOINSTALL="0")
    assert binstall.autoinstall_wanted() is False
    familiar_env.path(Path(app.cfg.data_dir)).write_text("")
    v.reset()
    assert binstall.autoinstall_wanted() is True


def test_reap_s_env_entry_is_retired(app, monkeypatch):
    monkeypatch.setenv("PAM_BROWSER_REAP_S", "9")
    assert bmanager.reap_s() == 5.0  # 内部常量，环境变量不再生效


# ---------- 步数与等待：只留 policy 文件 ----------
def test_waits_come_from_tools_policy(app):
    assert bmanager.takeover_wait_s() == design.policy("tools").get("browser.takeover_wait_s", 600.0) == 600.0
    assert bmanager.file_chooser_wait_s() == 600.0


# ---------- 写策略覆盖文件 ----------
