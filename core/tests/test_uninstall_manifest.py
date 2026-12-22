# machine.uninstall（App 里卸载）和 npx @yoliyoli/familiar uninstall（cli/）共用同一份清单 core/src/pam/data/uninstall_manifest.json：
# 这里守住「两边读的是同一份、步骤集合对得上、Python 执行器按清单干活且幂等」。Node 版的行为测试在 cli/test/。
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pam.datalife import uninstall, uninstall_exec

ROOT = Path(__file__).resolve().parents[2]
CLI_COPY = ROOT / "cli" / "data" / "uninstall-manifest.json"
STEP_KEYS = {"id", "group", "op", "platforms"}


def test_cli_copy_is_identical_to_master():
    assert CLI_COPY.read_bytes() == uninstall.MANIFEST.read_bytes(), "改了 core/src/pam/data/uninstall_manifest.json 之后要跑 node cli/scripts/sync-data.mjs"


def test_manifest_shape_and_every_platform_is_covered():
    m = uninstall.manifest()
    ids = [s["id"] for s in m["steps"]]
    assert len(ids) == len(set(ids))
    for s in m["steps"]:
        assert STEP_KEYS <= set(s), s["id"]
        assert s["op"] in uninstall_exec.OPS or s.get("core"), s["id"]
    for p in ("darwin", "linux", "win32"):
        assert any(p in s["platforms"] and s["group"] == "service" for s in m["steps"]), p
        assert any(p in s["platforms"] and s["group"] == "data" for s in m["steps"]), p


def test_core_runs_what_the_cli_runs_minus_in_process_and_app_level_steps():
    m = uninstall.manifest()
    for p in ("darwin", "linux", "win32"):
        mine = [s["id"] for s in uninstall.manifest_steps(p)]
        every = [s for s in m["steps"] if p in s["platforms"]]
        assert mine == [s["id"] for s in every if not (s.get("core") or s.get("app_level") or s.get("legacy"))]
    # 用户要求的几项 machine.uninstall 必须带上（Linux 服务器）
    linux = {s["id"] for s in uninstall.manifest_steps("linux")}
    assert {"uv-by-familiar", "backups", "code-dirs", "installer-leftovers", "data-dirs"} <= linux


@pytest.mark.skipif(shutil.which("node") is None, reason="没有 node，跳过两边对照（cli 自己的测试在 cli/test/）")
def test_node_plan_matches_python_steps(tmp_path):
    home = tmp_path / "home"
    (tmp_path / "bin").mkdir()
    home.mkdir()
    env = {"HOME": str(home), "USERPROFILE": str(home), "PATH": f"{tmp_path / 'bin'}:{os.path.dirname(shutil.which('node'))}",
           "FAMILIAR_SYS_APPS": str(tmp_path / "apps"), "FAMILIAR_SYS_TMP": str(tmp_path / "tmp"), "APPDATA": str(tmp_path / "ad"), "LOCALAPPDATA": str(tmp_path / "lad"),
           "TMP": str(tmp_path / "tmp"), "LANG": "zh_CN.UTF-8", "PAM_RELAY_URL": "http://127.0.0.1:9"}
    r = subprocess.run(["node", str(ROOT / "cli" / "bin" / "familiar.mjs"), "uninstall", "--dry-run", "--json"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    plan = json.loads(r.stdout)["plan"]
    assert plan == [s["id"] for s in uninstall.manifest()["steps"] if sys.platform in s["platforms"]]
    assert [i for i in plan if i in {s["id"] for s in uninstall.manifest_steps()}] == [s["id"] for s in uninstall.manifest_steps()]


def fake_system(monkeypatch):
    calls = []

    def fake_run(argv, timeout=30):
        calls.append(list(argv))
        return 1, "", "fake"  # 一律「没有 / 失败」：不碰真实系统命令

    monkeypatch.setattr(uninstall_exec, "_run", fake_run)
    return calls


def test_python_executor_follows_manifest_and_is_idempotent(tmp_path, monkeypatch):
    calls = fake_system(monkeypatch)
    home = tmp_path / "home"
    env = {"HOME": str(home), "USERPROFILE": str(home), "FAMILIAR_SYS_APPS": str(tmp_path / "apps"), "FAMILIAR_SYS_TMP": str(tmp_path / "tmp"), "USER": "tester"}
    for d in (home / ".pam-own" / "keys", home / "pam-backups", home / "pam-own" / "core", home / ".pam" / "x", tmp_path / "tmp"):
        d.mkdir(parents=True)
    (home / ".pam-own" / "pam.db").write_text("x")
    (home / ".pam" / "pam.db").write_text("legacy")  # 旧版目录：machine.uninstall 不动
    (tmp_path / "tmp" / "pam_install.sh").write_text("#!/bin/bash")
    steps = uninstall.manifest_steps("linux")
    first = uninstall_exec.run_steps(steps, env=env, platform="linux", skip_app_level=True)
    assert not (home / ".pam-own").exists() and not (home / "pam-backups").exists() and not (home / "pam-own").exists()
    assert not (tmp_path / "tmp" / "pam_install.sh").exists()
    assert (home / ".pam" / "pam.db").exists()
    assert not [r for r in first if r["status"] == "failed"]
    assert any(c[0] == "systemctl" for c in calls)  # 没有单元文件时只做只读探测
    again = uninstall_exec.run_steps(steps, env=env, platform="linux", skip_app_level=True)
    assert not [r for r in again if r["status"] in ("removed", "failed")]


def test_python_executor_refuses_home_and_continues_after_a_failing_step(tmp_path, monkeypatch):
    fake_system(monkeypatch)
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "USERPROFILE": str(home)}
    bad = {"id": "bad", "group": "data", "op": "path_remove", "platforms": ["linux"], "paths": ["~", str(tmp_path), "/"]}
    boom = {"id": "boom", "group": "data", "op": "no_such_op", "platforms": ["linux"]}
    keep = home / "x"
    keep.mkdir()
    good = {"id": "good", "group": "data", "op": "path_remove", "platforms": ["linux"], "paths": [str(keep)]}
    rs = uninstall_exec.run_steps([bad, boom, good], env=env, platform="linux")
    assert [r["status"] for r in rs if r["id"] == "bad"] == ["failed"] * 3
    assert [r["status"] for r in rs if r["id"] == "boom"] == ["failed"]
    assert not keep.exists() and home.exists()


def test_keep_data_groups_are_skipped_by_group(tmp_path, monkeypatch):
    fake_system(monkeypatch)
    home = tmp_path / "home"
    (home / ".pam-own").mkdir(parents=True)
    env = {"HOME": str(home), "USERPROFILE": str(home)}
    groups = uninstall.manifest()["groups"]
    skip = set(groups["identity"]) | set(groups["storage"])
    uninstall_exec.run_steps(uninstall.manifest_steps("linux"), skip_groups=skip, env=env, platform="linux")
    assert (home / ".pam-own").exists()


async def test_plan_from_uninstall_carries_manifest_steps(app, monkeypatch, tmp_path):
    plans = []
    monkeypatch.setattr(uninstall, "safe_data_dir", lambda d: Path(d))

    async def no_relay(a):
        return "none"

    monkeypatch.setattr(uninstall, "release_relay", no_relay)
    out = await uninstall.uninstall(app, spawn=plans.append)
    assert out["ok"] and out["shares_revoked"] == 0
    assert [s["id"] for s in plans[0]["steps"]] == [s["id"] for s in uninstall.manifest_steps()]
    assert "def run_steps" in uninstall._HELPER


async def test_revoke_shares_revokes_active_only(app):
    revoked = []

    class Store:
        def all(self):
            return [{"share_id": "a", "status": "active"}, {"share_id": "b", "status": "revoked"}, {"share_id": "c", "status": "active"}]

    class Cs:
        store = Store()

        def revoke(self, sid):
            if sid == "c":
                raise RuntimeError("boom")
            revoked.append(sid)

    app.compute_share = Cs()
    assert await uninstall.revoke_shares(app) == (1, 1)
    assert revoked == ["a"]
    app.compute_share = None
    assert await uninstall.revoke_shares(app) == (0, 0)


# ───────── Familiar 装的推理引擎（Strata）：只认带 Familiar 标记的；和 cli/test/uninstall.test.mjs 的用例一一对应 ─────────


def engine_box(tmp_path, platform, *, fresh=True, kind=None, unit_text="[Unit]\nDescription=Strata 推理服务：Q2_0（Familiar 自动安装）\n"):
    home = tmp_path / "home"
    data = home / ".local" / "share" / "strata"
    state, config, bin_ = home / ".local" / "state" / "strata", home / ".config" / "strata", home / ".local" / "bin" / "strata"
    exe = data / "terminal" / "current" / "bin" / "strata"
    for f in (exe, data / "Strata-data" / "models" / "Q2_0" / "part1", state / "logs" / "serve.log", config / "profiles" / "familiar-engine.json", config / "profiles" / "mine.json"):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
    bin_.parent.mkdir(parents=True, exist_ok=True)
    bin_.symlink_to(exe)
    kind = kind or {"darwin": "launchd", "linux": "systemd"}[platform]
    unit = {"launchd": home / "Library" / "LaunchAgents" / "uk.yoliyoli.pam-engine.plist", "systemd": home / ".config" / "systemd" / "user" / "strata.service"}.get(kind)
    if unit:
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(unit_text if kind == "systemd" else "<plist/>")
    (data / "familiar-install.json").write_text(json.dumps({
        "by": "familiar", "version": 1, "fresh_terminal": fresh, "strata_bin": str(bin_), "data_dir": str(data), "state_dir": str(state), "config_dir": str(config),
        "preset": "familiar-engine", "port": 18099, "service": {"kind": kind, "name": "x", "file": str(unit) if unit else ""},
    }))
    env = {"HOME": str(home), "USERPROFILE": str(home), "USER": "tester"}
    return home, env, data, state, config, bin_, unit


def run_engine(env, platform):
    steps = [s for s in uninstall.manifest()["steps"] if s["id"] == "engine-by-familiar"]
    return uninstall_exec.run_steps(steps, env=env, platform=platform)


def test_engine_step_is_its_own_group_so_reinstall_never_touches_models():
    m = uninstall.manifest()
    assert m["groups"]["engine"] == ["engine-by-familiar"]
    assert next(s for s in m["steps"] if s["id"] == "engine-by-familiar")["group"] == "engine"


def test_engine_removed_when_familiar_installed_the_terminal(tmp_path, monkeypatch):
    calls = fake_system(monkeypatch)
    home, env, data, state, config, bin_, unit = engine_box(tmp_path, "darwin")
    monkeypatch.setattr(uninstall_exec, "_run", lambda argv, timeout=30: (calls.append(list(argv)) or (0, "", "")))
    rs = run_engine(env, "darwin")
    assert not [r for r in rs if r["status"] == "failed"], rs
    assert any(c[:2] == ["launchctl", "bootout"] and c[2].endswith("/uk.yoliyoli.pam-engine") for c in calls)
    assert any(c[-2:] == ["launch", "--stop"] for c in calls), "Strata 自己先停"
    for gone in (data, state, config, unit):
        assert not gone.exists(), gone
    assert not bin_.is_symlink()
    monkeypatch.setattr(uninstall_exec, "_run", lambda argv, timeout=30: (1, "", "没有"))  # 第二次：系统里已经什么都没有了
    again = run_engine(env, "darwin")
    assert not [r for r in again if r["status"] in ("removed", "failed")]


def test_engine_user_owned_strata_keeps_models_and_own_profiles(tmp_path, monkeypatch):
    fake_system(monkeypatch)
    home, env, data, state, config, bin_, unit = engine_box(tmp_path, "linux", fresh=False)
    rs = run_engine(env, "linux")
    assert not unit.exists()
    assert not (config / "profiles" / "familiar-engine.json").exists()
    assert (config / "profiles" / "mine.json").exists()
    assert (data / "Strata-data" / "models" / "Q2_0" / "part1").exists()
    assert not (data / "familiar-install.json").exists()
    assert any(r["status"] == "kept" for r in rs)


def test_engine_unit_without_familiar_text_is_not_touched(tmp_path, monkeypatch):
    calls = fake_system(monkeypatch)
    home, env, data, state, config, bin_, unit = engine_box(tmp_path, "linux", unit_text="[Unit]\nDescription=my own strata\n")
    rs = run_engine(env, "linux")
    assert unit.exists()
    assert not any("disable" in c for c in calls)
    assert any(r["status"] == "kept" and r["what"] == str(unit) for r in rs)


def test_engine_without_marker_or_with_foreign_marker_is_never_removed(tmp_path, monkeypatch):
    fake_system(monkeypatch)
    home, env, data, state, config, bin_, unit = engine_box(tmp_path, "linux")
    (data / "familiar-install.json").write_text(json.dumps({"by": "someone", "fresh_terminal": True, "data_dir": str(data)}))
    run_engine(env, "linux")
    assert (data / "Strata-data" / "models" / "Q2_0" / "part1").exists() and unit.exists()
    (data / "familiar-install.json").unlink()
    rs = run_engine(env, "linux")
    assert (data / "Strata-data").exists() and not [r for r in rs if r["status"] in ("removed", "failed")]


def test_engine_custom_dir_name_is_left_for_the_user(tmp_path, monkeypatch):
    fake_system(monkeypatch)
    home, env, data, *_ = engine_box(tmp_path, "linux")
    other = tmp_path / "big-disk" / "models-here"
    other.mkdir(parents=True)
    marker = json.loads((data / "familiar-install.json").read_text())
    (other / "familiar-install.json").write_text(json.dumps({**marker, "data_dir": str(other)}))
    (data / "familiar-install.json").unlink()
    step = {**next(s for s in uninstall.manifest()["steps"] if s["id"] == "engine-by-familiar"), "marker_dirs": [str(other)]}
    rs = uninstall_exec.run_steps([step], env=env, platform="linux")
    assert other.exists()
    assert any(r["status"] == "kept" and "strata" in r["detail"] for r in rs)


# ───────── 清单里的身份事实来自配置档（ops/ci/gen_identity_assets.py）─────────
# 这组守卫针对的是一类具体漏法：身份在配置档（profiles/*.toml）与清单里各记一份，改名 / 换 bundle id / 加新档之后
# 清单悄悄落后——official 档的 App 本体、parallel 与 internal 的数据目录从来没进清理范围。现在身份由生成器算，
# 这里守住三件事：生成物与配置档一致、每档身份都真的在清单里、历史标识符也在。

GEN = ROOT / "ops" / "ci" / "gen_identity_assets.py"
# 清单生成器（ops/ci/gen_identity_assets.py）与测试夹具覆盖层（profiles/testdata/overlay）都是私有件，
# 开源仓导出时不在：要跑生成器的用例在缺席时就地跳过。只比对「仓库里那份已提交清单」的数据形状用例
# 照旧全跑 —— 它们读的是 cli/data/uninstall-manifest.json，与生成器在不在无关。
NEEDS_GENERATOR = pytest.mark.skipif(not GEN.is_file(), reason="ops/ci 清单生成器不在开源仓（私有覆盖层注入）")
TEST_OVERLAY = ROOT / "profiles" / "testdata" / "overlay"
NEEDS_TEST_OVERLAY = pytest.mark.skipif(not TEST_OVERLAY.is_dir(), reason="profiles/testdata 夹具覆盖层不在开源仓")
COMPILE = ROOT / "profiles" / "compile.py"
# 清单要覆盖的历史标识符字段：只列卸载面用得到的（env_files / android_app_ids 与这份清单无关）
LEGACY_FIELDS = ("mac_app_names", "mac_bundle_ids", "launchd_labels", "data_dirs", "url_schemes", "windows_app_ids",
                 "windows_updater_dirs", "windows_updater_dirs_legacy", "windows_install_dirs", "windows_product_names")


def identity_of(profile, tmp_path):
    """用 profiles/compile.py 当场编译这一档的 identity 段（不读 profiles/out：那是构建产物，会过期）"""
    out = tmp_path / f"out-{profile}"
    r = subprocess.run([sys.executable, str(COMPILE), "--profile", profile, "--allow-missing-inject", "--out", str(out), "--quiet"],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr
    return json.loads((out / f"{profile}.json").read_text(encoding="utf-8"))["identity"]


def manifest_text():
    return uninstall.MANIFEST.read_text(encoding="utf-8")


@NEEDS_GENERATOR
def test_generator_says_the_committed_manifest_matches_the_profiles():
    r = subprocess.run([sys.executable, str(GEN), "--check"], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr


# 档集合按目录里实际存在的档取：internal / parallel 由私有覆盖层注入，开源仓导出时这两个 toml 不在。
# 私有树里仍是五档，导出仓里是公开三档 —— 覆盖口径随档集合走，而不是写死五档。
_PRESENT_PROFILES = tuple(p for p in ("open", "official-cn", "official-global", "internal", "parallel")
                          if (ROOT / "profiles" / f"{p}.toml").is_file())


@pytest.mark.parametrize("profile", _PRESENT_PROFILES)
def test_every_profiles_identity_is_covered_by_the_manifest(profile, tmp_path):
    """每档补全了的 app 名 / bundle id / label / 数据目录（以及 windows / scheme 侧的身份）都要在清单里找得到"""
    ident = identity_of(profile, tmp_path)
    text = manifest_text()
    keys = ("app_name", "bundle_id", "launchd_label", "data_dir", "support_dir", "url_scheme", "windows_app_id", "updater_dir")
    complete = {k: ident[k] for k in keys if isinstance(ident.get(k), str) and not ident[k].startswith("@inject")}
    assert complete, f"{profile} 一个身份字段都没有？"
    for key, val in complete.items():
        if key == "data_dir":
            assert f"~/{val}" in text, f"{profile} 的数据目录 {val} 没进清单"
        elif key == "url_scheme":
            assert f"Software\\\\Classes\\\\{val}" in text, f"{profile} 的协议键 {val} 没进清单"
        elif key == "updater_dir":
            assert f"${{LOCALAPPDATA}}/{val}" in text, f"{profile} 的 updater 目录 {val} 没进清单"
        elif key == "windows_app_id":
            assert f'"{val}"' in text, f"{profile} 的 windows app id {val} 没进清单"
        else:  # app_name / display_name / bundle_id / launchd_label / support_dir
            assert val in text, f"{profile} 的 {key} = {val!r} 没进清单"


def test_official_app_bundle_is_matched_by_the_mac_app_guard(tmp_path):
    """official 档的 App（app.familiar.mac）卸载时必须被认成 Familiar 的：守卫串来自构建产物，与 bundle id 无关，
    所以每档（含 bundle id 由覆盖层注入的 internal）都能命中，历史包也命中。"""
    step = next(s for s in uninstall.manifest()["steps"] if s["id"] == "mac-app")
    rt = step["require_text"]
    assert set(rt) == {"file", "contains"} and rt["file"] == "Contents/Info.plist"
    with open(ROOT / "macos" / "Resources" / "Info.plist", "rb") as f:  # 守卫串就是构建脚本固定的可执行文件名
        assert rt["contains"] == __import__("plistlib").load(f)["CFBundleExecutable"]

    apps = tmp_path / "apps"
    for name, marker in (("Familiar 正式版", True), ("Familiar", True), ("Familiar 治理版", True), ("NotFamiliar", False)):
        contents = apps / f"{name}.app" / "Contents"
        contents.mkdir(parents=True)
        body = "<key>CFBundleIdentifier</key><string>%s</string>" % {"Familiar 正式版": "app.familiar.mac", "Familiar": "dev.yoli.pam.mac",
                                                                    "Familiar 治理版": "app.injected.gov", "NotFamiliar": "com.other.app"}[name]
        if marker:
            body += f"<key>CFBundleExecutable</key><string>{rt['contains']}</string>"
        (contents / "Info.plist").write_text(f'<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>{body}</dict></plist>', encoding="utf-8")

    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "USERPROFILE": str(home), "FAMILIAR_SYS_APPS": str(apps)}
    rs = uninstall_exec.run_steps([step], env=env, platform="darwin")
    for name in ("Familiar 正式版", "Familiar", "Familiar 治理版"):
        assert not (apps / f"{name}.app").exists(), f"{name} 没删掉：{rs}"
    assert (apps / "NotFamiliar.app").exists(), "不是 Familiar 构建的 .app 不能删"


def test_legacy_identifiers_are_covered_by_the_manifest():
    """改名前的标识符（pre_rename_identity.json 是唯一来源）也要在清单里：老用户卸载时得清干净"""
    legacy = json.loads((ROOT / "core" / "src" / "pam" / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))
    text = manifest_text()
    for field in LEGACY_FIELDS:
        values = legacy[field]
        assert values, field
        for val in values:
            needle = {"mac_app_names": f"/{val}", "mac_bundle_ids": val, "launchd_labels": f"LaunchAgents/{val}.plist",
                      "data_dirs": f"~/{val}", "url_schemes": f"Software\\\\Classes\\\\{val}",
                      "windows_app_ids": f'"{val}"', "windows_updater_dirs": f"${{LOCALAPPDATA}}/{val}",
                      "windows_updater_dirs_legacy": f"${{LOCALAPPDATA}}/{val}",
                      "windows_install_dirs": f"${{LOCALAPPDATA}}/Programs/{val}",
                      "windows_product_names": f"${{APPDATA}}/{val}"}[field]
            assert needle in text, f"历史标识符 {field}={val!r} 没进清单"


def test_ports_cover_every_profile_and_reach_the_port_holder_step():
    """端口也是身份事实：清单顶层 ports 与 port-holder 步骤的 ports 都要是 5 档 identity.port 的并集。
    python 的 kill_port 只认步骤自己的 ports（不读清单顶层），所以两处都得有，否则 1887x 的残留核杀不掉。"""
    m = uninstall.manifest()
    step = next(s for s in m["steps"] if s["id"] == "port-holder")
    ports = m["ports"]
    assert ports == sorted(set(ports)) and len(ports) > 1, ports
    assert step["ports"] == ports, "port-holder 也要带全部端口：python 执行器只读步骤里的 ports"
    for p in (18820, 18840, 18860, 18870):
        assert p in ports, f"{p} 没进清单"


def test_port_holder_kills_a_non_default_port_end_to_end(monkeypatch):
    """不是 18820 的端口也要真的去查、去杀（老版本只查 18820，official 的残留核跑在 18870/18871）"""
    step = next(s for s in uninstall.manifest()["steps"] if s["id"] == "port-holder")
    seen, killed = [], []

    def fake_run(argv, timeout=30):
        if argv[0] == "lsof":
            seen.append(argv[2].split(":")[1])
            return 0, "4242\n", ""
        if argv[0] == "ps":
            return 0, "Familiar --data-dir /tmp/h/.familiar-official\n", ""
        return 1, "", ""

    monkeypatch.setattr(uninstall_exec, "_run", fake_run)
    monkeypatch.setattr(uninstall_exec.os, "kill", lambda pid, sig: killed.append(pid))
    rs = uninstall_exec.run_steps([step], env={"HOME": "/tmp/h"}, platform="darwin")
    assert seen == [str(p) for p in step["ports"]]
    assert [r["status"] for r in rs] == ["removed"] * len(step["ports"])
    assert set(killed) == {4242}


def test_keychain_services_cover_every_bundle_id_with_the_app_rule():
    """钥匙串 service 名是 base + "." + bundleID，中文包沿用裸 base（macos/Sources/PamMac/FirstRun.swift:19-21，
    CredentialVault 用第二条 base）。改名后 app.familiar.mac 这类 service 必须在清单里，否则 official / internal
    装过的令牌留在钥匙串里删不掉（旧清单只有 dev.yoli.pam.mac.global 那两条）。"""
    m = uninstall.manifest()
    step = next(s for s in m["steps"] if s["id"] == "mac-keychain")
    services = step["services"]
    legacy = json.loads((ROOT / "core" / "src" / "pam" / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))
    bundle_ids = legacy["mac_bundle_ids"] + m["vars"]["mac_bundle_ids"]
    for base in ("dev.yoli.pam.refresh_token", "dev.yoli.pam.vault"):
        assert base in services, f"裸 base {base} 不在清单里（无 bundle id 的裸二进制 / 中文包要删它）"
        for bid in bundle_ids:
            want = base if bid == "dev.yoli.pam.mac" else f"{base}.{bid}"
            assert want in services, f"{want} 不在 mac-keychain.services：{services}"
    assert len(services) == len(set(services)), "service 有重复"
    assert "app.familiar.mac" in " ".join(services)


def test_verify_reports_every_label_data_dir_and_port():
    """verify 段是「清理干净了吗」的自检命令：label / 数据目录 / 端口必须来自生成用的同一份并集，
    旧写法（launchctl list | grep -i pam、只列 ~/.pam-solo 与 Familiar.app、只查 18820）对 4 档 familiar 身份永远「干净」。"""
    m = uninstall.manifest()
    by_id = {s["id"]: s for s in m["steps"]}
    darwin = "\n".join(m["verify"]["darwin"])
    assert "grep -i pam" not in darwin
    for label in [entry["label"] for entry in by_id["mac-launchd"]["labels"]]:
        assert label in darwin, f"label {label} 不在 verify.darwin"
    for path in by_id["data-dirs"]["paths"]:
        assert f'"{path.replace("~", "$HOME")}"' in darwin, f"数据目录 {path} 不在 verify.darwin"
    for port in m["ports"]:
        assert str(port) in darwin, f"端口 {port} 不在 verify.darwin"
    for service in by_id["mac-keychain"]["services"]:
        assert service in darwin, f"钥匙串 service {service} 不在 verify.darwin"

    linux, win = "\n".join(m["verify"]["linux"]), "\n".join(m["verify"]["win32"])
    assert "pam|familiar" in linux
    for port in m["ports"]:
        assert str(port) in linux and str(port) in win, port
    for scheme in [key.split("\\")[-1] for key in by_id["win-protocol"]["keys"]]:
        assert scheme in win, f"协议 {scheme} 不在 verify.win32"
    for value in by_id["win-autostart"]["values"]:
        # findstr /C: 是子串匹配：列出 app id 就同时覆盖它旁边的看护项 "<app id>.core"
        base = value["name"][:-5] if value["name"].endswith(".core") else value["name"]
        assert base in win, f"开机项 {value['name']} 不在 verify.win32"


def test_uncovered_section_lists_what_the_overlay_layer_still_owes():
    """internal 的三个身份字段没有覆盖层就取不到值：清单要写明「没覆盖」，不能既不写也不提。"""
    m = uninstall.manifest()
    assert m["overlay"] == "none"
    uncovered = " ".join(m["_uncovered"])
    for field in ("mac.gov.bundle_id", "mac.gov.launchd_label", "windows.gov.app_id"):
        assert field in uncovered, m["_uncovered"]
    body = {k: v for k, v in m.items() if k != "_uncovered"}
    assert "@inject" not in json.dumps(body, ensure_ascii=False), "占位串漏进清单正文"


@NEEDS_GENERATOR
@NEEDS_TEST_OVERLAY
def test_generator_ignores_an_overlay_set_in_the_environment():
    """机器上设了 $FAMILIAR_OVERLAY_DIR 不该让 --check 变红，也不该把 internal 的真实身份写进仓库：
    生成器给 compile.py 的是白名单环境，覆盖层要显式 --overlay 才生效。"""
    env = {**os.environ, "FAMILIAR_OVERLAY_DIR": str(ROOT / "profiles" / "testdata" / "overlay")}
    r = subprocess.run([sys.executable, str(GEN), "--check"], capture_output=True, text=True, timeout=300, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "覆盖层：none" in r.stdout, r.stdout
    assert uninstall.manifest()["overlay"] == "none"


@NEEDS_GENERATOR
@NEEDS_TEST_OVERLAY
def test_check_refuses_to_compare_generated_files_from_another_overlay():
    """口径不同不比对：覆盖层生成的那份含真实身份，和仓库里 overlay=none 的投影不是一回事。"""
    r = subprocess.run([sys.executable, str(GEN), "--check", "--overlay", str(ROOT / "profiles" / "testdata" / "overlay")],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 1
    assert "口径不同不比对" in r.stderr, r.stderr


@NEEDS_GENERATOR
@NEEDS_TEST_OVERLAY
def test_overlay_mode_fills_internal_identity_into_the_generated_manifest(tmp_path):
    """--overlay 模式（发布机用）：internal 的三项补全后要真的进清单，_uncovered 清空。"""
    spec = importlib.util.spec_from_file_location("gen_identity_assets", GEN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    overlay = ROOT / "profiles" / "testdata" / "overlay"
    docs = mod.compile_profiles(tmp_path, overlay)
    legacy = json.loads((ROOT / "core" / "src" / "pam" / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))
    gen = mod.build(docs, legacy, str(overlay))
    assert gen["uncovered"] == []
    text = json.dumps(gen, ensure_ascii=False)
    for want in ("org.example.pam.mac.gov", "org.example.pam-gov", "org.example.familiar.gov"):
        assert want in text, f"覆盖层补出来的 {want} 没进清单"


def test_historical_executables_are_the_mac_app_guard():
    """守卫串是一个字符串：历史可执行名必须与它一致（多值意味着老包删不掉，得先给执行器加多值支持）"""
    legacy = json.loads((ROOT / "core" / "src" / "pam" / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))
    guard = next(s for s in uninstall.manifest()["steps"] if s["id"] == "mac-app")["require_text"]["contains"]
    assert guard in legacy["mac_executables"]
    extra = [e for e in legacy["mac_executables"] if e != guard]
    assert not extra, f"历史可执行名 {extra} 与守卫串 {guard} 不同：守卫只收一个字符串，执行器要先支持多值"


@NEEDS_GENERATOR
def test_the_generator_reads_the_profile_set_from_the_directory(tmp_path):
    """档集合 = profiles/*.toml 的 stem 排序：新加一档只加一个文件，生成器不用改任何元组（旧行为：硬编码 5 个名字）。"""
    spec = importlib.util.spec_from_file_location("gen_identity_assets", GEN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    src = (ROOT / "profiles" / "parallel.toml").read_text(encoding="utf-8")
    (profiles / "extra.toml").write_text(src.replace('id = "parallel"', 'id = "extra"'), encoding="utf-8")
    assert mod.profile_ids(profiles) == ("extra",)
    assert set(mod.PROFILES) == set(mod.profile_ids())


# ───────── 三个卸载面：进程归属 / Windows 卸载程序多档 / 凭据精确匹配 ─────────
# 三个都实测复现过：kill_match 杀别人的进程（伪造 argv[0]）、win-uninstaller 只有通用档那一套、
# win-credman 用 "familiar" 这个品牌子串宽匹配（改名前的 app id 永远清不掉，还可能删到别人的同名条目）。
# 这里守数据形状；判据本身的正例 / 反例在 tests/test_uninstall_exec_ownership.py，两边对拍在 cli/test/。

OWN_KINDS = {"core-tree", "data-dir", "caffeinate-of-own-pid"}
# 同上：有 windows 段的档一律要进卸载清单；导出仓里没有的那两档自然不在此列。
WINDOWS_PROFILES = _PRESENT_PROFILES


def step_by_id(sid: str) -> dict:
    return next(s for s in uninstall.manifest()["steps"] if s["id"] == sid)


def profile_doc(profile: str, tmp_path):
    """当场编译这一档（不读 profiles/out：那是构建产物，会过期），要的是 windows 段本身而不是 identity 投影"""
    out = tmp_path / f"doc-{profile}"
    r = subprocess.run([sys.executable, str(COMPILE), "--profile", profile, "--allow-missing-inject", "--out", str(out), "--quiet"],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr
    return json.loads((out / f"{profile}.json").read_text(encoding="utf-8"))


def test_every_kill_pattern_says_how_to_tell_it_is_ours():
    """kill_match 的每条 pattern 都要带归属判据：只按命令行子串杀，等于让任何程序把自己叫成 Resources/Core/run-core 就能被误杀"""
    kinds = set()
    for sid in ("mac-kill", "linux-kill", "win-kill"):
        step = step_by_id(sid)
        assert step["patterns"], sid
        for p in step["patterns"]:
            assert isinstance(p, dict), f"{sid} 里还有裸字符串 pattern：{p!r}（没有判据就没法判归属）"
            assert set(p) == {"args", "own"}, p
            assert isinstance(p["args"], str) and p["args"].strip(), p
            assert p["own"] in OWN_KINDS, p
            kinds.add(p["own"])
    assert kinds == OWN_KINDS, f"三条判据都得真被用到，否则执行器里就有一条是死代码：{kinds}"
    # 实测被误杀的那两条 pattern 各归一条判据：run-core 看 App 目录，caffeinate 看它等的 pid
    mac = {p["args"]: p["own"] for p in step_by_id("mac-kill")["patterns"]}
    assert mac["Resources/Core/run-core"] == "core-tree"
    assert mac["caffeinate -i -w"] == "caffeinate-of-own-pid"


def test_kill_steps_carry_their_own_roots_so_the_core_helper_can_judge():
    """machine.uninstall 的清理进程只拿得到非 app_level 的步骤（没有 mac-app / win-app-dir）：
    归属的根得让 kill 步骤自己带着，否则 Core 那条路会把自家 App 里的进程判成「不是我们的」"""
    m = uninstall.manifest()
    by_id = {s["id"]: s for s in m["steps"]}
    assert by_id["mac-kill"]["own_roots"] == m["vars"]["mac_apps"]
    win_roots = by_id["win-kill"]["own_roots"]
    for d in by_id["win-uninstaller"]["dirs"] + by_id["win-app-dir"]["paths"]:
        assert d in win_roots, f"{d} 不在 win-kill.own_roots"
    for plat, sid in (("darwin", "mac-kill"), ("win32", "win-kill")):
        ids = {s["id"] for s in uninstall.manifest_steps(plat)}
        assert sid in ids, f"{sid} 不在 machine.uninstall 的步骤里"
        assert not ({"mac-app", "win-app-dir", "win-uninstaller"} & ids), f"{plat} 的 Core 清理进程拿不到 App 目录那几步"


def test_both_executors_implement_every_ownership_kind():
    """Python 与 Node 必须同一套判据：清单里出现的每个 own 值，两边源码里都要有一条对应的分支"""
    py = (ROOT / "core" / "src" / "pam" / "datalife" / "uninstall_exec.py").read_text(encoding="utf-8")
    node = (ROOT / "cli" / "lib" / "uninstall.mjs").read_text(encoding="utf-8")
    assert set(uninstall_exec.OWN_KINDS) == OWN_KINDS
    for kind in OWN_KINDS:
        assert f'"{kind}"' in py, f"Python 执行器没有 {kind} 这条判据"
        assert f"'{kind}'" in node, f"Node 执行器没有 {kind} 这条判据"


def test_win_uninstaller_runs_the_uninstaller_of_every_windows_variant(tmp_path):
    """每档的卸载程序都要在清单里：安装目录 / 卸载程序名按 build_win.mjs 传给 electron-builder 的 exe_name 推
    （NsisTarget 的 APP_FILENAME 与 common.nsh 的 UNINSTALL_FILENAME "Uninstall ${PRODUCT_FILENAME}.exe"）"""
    step = step_by_id("win-uninstaller")
    assert isinstance(step.get("dirs"), list) and isinstance(step.get("exes"), list), step
    assert "dir" not in step and "exe" not in step, "换了形状就别留单值槽位"
    dirs, exes = step["dirs"], step["exes"]
    assert len(dirs) == len(exes) >= len(WINDOWS_PROFILES) - 1, (dirs, exes)
    assert len(dirs) == len(set(dirs)) and len(exes) == len(set(exes))

    covered = set()
    for profile in WINDOWS_PROFILES:
        for variant, table in (profile_doc(profile, tmp_path).get("windows") or {}).items():
            exe_name = table["exe_name"]
            want = (f"${{LOCALAPPDATA}}/Programs/{exe_name}", f"Uninstall {exe_name}.exe")
            assert want[0] in dirs, f"{profile} 的 {variant} 变体装到 {want[0]}，清单里没有"
            assert dirs[dirs.index(want[0])] == want[0] and exes[dirs.index(want[0])] == want[1], f"{profile} 的卸载程序名不对：{want}"
            covered.add(want)
    # 私有树五档里 open 与 official-cn 装同一处（exe_name 都是 Familiar），其余各一处 → 4；
    # 导出仓只剩公开三档，覆盖数自然少两个，所以按档集合算而不是写死 4。
    assert len(covered) >= len(WINDOWS_PROFILES) - 1, covered

    legacy = json.loads((ROOT / "core" / "src" / "pam" / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))
    for d in legacy["windows_install_dirs"]:
        assert f"${{LOCALAPPDATA}}/Programs/{d}" in dirs, f"改名前的安装目录 {d} 的卸载程序没进清单"


def test_win_uninstaller_skips_absent_variants_instead_of_failing(tmp_path, monkeypatch):
    """不存在的那一档跳过（absent，不报错）；装了两档就两次都跑"""
    step = step_by_id("win-uninstaller")
    ran = []
    monkeypatch.setattr(uninstall_exec, "_run", lambda argv, timeout=30: (ran.append(argv[0]) or (0, "", "")))
    one = next(i for i, e in enumerate(step["exes"]) if e.endswith("Uninstall Familiar.exe"))
    dirs, exes = [], []
    present = tmp_path / "Programs" / "Familiar"
    present.mkdir(parents=True)
    (present / "Uninstall Familiar.exe").write_text("x")
    for i, exe in ((one, step["exes"][one]), (one, step["exes"][one])):
        dirs.append(str(present) if not dirs else str(tmp_path / "Programs" / "Nope"))
        exes.append(exe)
    out = uninstall_exec.op_nsis_uninstall({"op": "nsis_uninstall", "dirs": dirs, "exes": exes}, {}, str(tmp_path))
    assert [r["status"] for r in out] == ["removed", "absent"], out
    assert ran == [str(present / exes[0])]


def test_win_credman_matches_each_app_id_instead_of_a_brand_substring(tmp_path):
    """凭据按每档 windows app id（含改名前的）逐条匹配：不能是 "familiar" 这种品牌子串"""
    step = step_by_id("win-credman")
    assert isinstance(step.get("match_any"), list) and "match" not in step, step
    match = step["match_any"]
    assert match == list(dict.fromkeys(match)), "match_any 有重复"
    assert all("." in m and " " not in m for m in match), f"match_any 里有宽匹配：{match}"
    legacy = json.loads((ROOT / "core" / "src" / "pam" / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))
    for app_id in legacy["windows_app_ids"]:
        assert app_id in match, f"改名前的 app id {app_id} 的凭据永远清不掉"
    for profile in WINDOWS_PROFILES:
        for variant, table in (profile_doc(profile, tmp_path).get("windows") or {}).items():
            app_id = table["app_id"]
            if app_id.startswith("@inject"):
                continue  # internal 的 gov app id 没有覆盖层取不到值（记在 _uncovered）
            assert app_id in match, f"{profile} 的 {variant} 变体 app id {app_id} 的凭据没进清单"


def test_win_credman_deletes_every_matching_entry_and_leaves_others(tmp_path, monkeypatch):
    step = step_by_id("win-credman")
    # 改名前的 app id 只从 pre_rename_identity.json 读（旧品牌名不许出现在代码 / 测试里）
    old_app_id = json.loads((ROOT / "core" / "src" / "pam" / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))["windows_app_ids"][0]
    calls = []

    def fake_run(argv, timeout=30):
        calls.append(list(argv))
        if argv[0] == "cmdkey" and argv[1] == "/list":
            return 0, "\n".join(["    Target: Domain:target=app.familiar.windows",
                                 f"    Target: LegacyGeneric:target={old_app_id}",
                                 "    Target: LegacyGeneric:target=Other"]), ""
        return 0, "", ""

    monkeypatch.setattr(uninstall_exec, "_run", fake_run)
    out = uninstall_exec.op_credman_delete(step, {}, str(tmp_path))
    deleted = [c[1] for c in calls if c[1].startswith("/delete:")]
    assert deleted == ["/delete:app.familiar.windows", f"/delete:{old_app_id}"], deleted
    assert [r["status"] for r in out] == ["removed", "removed"]


# ───────── Windows 卸载程序的注册表兜底：用户改过安装目录时默认路径落空 ─────────
# 实测复现：nsis.allowToChangeInstallationDirectory=true 时用户把 App 装到别处，win-uninstaller 按 dirs/exes 找的默认目录里
# 没有卸载程序 → absent 跳过 → 卸载程序没跑、安装目录整片残留。唯一还记着「装到哪了」的地方是注册表：
#   HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\<guid> 的 UninstallString（'"$INSTDIR\Uninstall X.exe" /currentuser'）
#   HKCU\Software\<guid> 的 InstallLocation（= $INSTDIR）
# （app-builder-lib/out/targets/nsis/NsisTarget.js: guid = options.guid、SHELL_CONTEXT = HKCU；templates/nsis/multiUser.nsh:8-9 的两个键名。）


def test_win_uninstaller_carries_the_nsis_guid_of_every_windows_variant(tmp_path):
    """每档的 guid 与 dirs/exes 按下标对齐：执行器按同一档的 guid 去读注册表，错位就会跑别的变体的卸载程序"""
    step = step_by_id("win-uninstaller")
    guids = step.get("registry_guids")
    assert isinstance(guids, list), step
    assert len(guids) == len(step["dirs"]) == len(step["exes"]), (len(guids), len(step["dirs"]))
    assert step["registry_keys"] == {"uninstall": "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{guid}",
                                     "install": "HKCU\\Software\\{guid}"}, step["registry_keys"]
    for profile in WINDOWS_PROFILES:
        for variant, table in (profile_doc(profile, tmp_path).get("windows") or {}).items():
            guid = table["nsis_guid"]
            if guid.startswith("@inject") or not table.get("exe_name"):
                continue  # internal 的 gov 段没有覆盖层取不到 guid（记在 _uncovered）
            want = (f"${{LOCALAPPDATA}}/Programs/{table['exe_name']}", f"Uninstall {table['exe_name']}.exe", guid)
            i = step["dirs"].index(want[0])
            assert step["exes"][i] == want[1] and guids[i] == guid, (profile, variant, want, guids[i])
    # 改名前的安装目录没有历史 guid 可读（pre_rename_identity.json 里没有这张表）：留空串，不拿别的档的 guid 猜
    legacy = json.loads((ROOT / "core" / "src" / "pam" / "data" / "pre_rename_identity.json").read_text(encoding="utf-8"))
    for d in legacy["windows_install_dirs"]:
        i = step["dirs"].index(f"${{LOCALAPPDATA}}/Programs/{d}")
        assert guids[i] == "", f"改名前的安装目录 {d} 没有历史 guid，不该借别的档的：{guids[i]}"


def _registry_fixture(tmp_path, *, reg_code=0, exe_on_disk=True):
    """一档 windows 变体：默认安装目录里没有卸载程序（用户改过目录），自定义目录里有一个、注册表记着它。
    返回 (step, 自定义目录, 卸载程序路径, guid, 记下来的调用, 假的 _run)。"""
    step = step_by_id("win-uninstaller")
    i = step["exes"].index("Uninstall Familiar.exe")
    guid = step["registry_guids"][i]
    custom = tmp_path / "Other Disk" / "Familiar"
    custom.mkdir(parents=True)
    un = custom / "Uninstall Familiar.exe"
    if exe_on_disk:
        un.write_text("x", encoding="utf-8")
    calls = []
    ukey = f"HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{guid}"

    def fake_run(argv, timeout=30):
        calls.append(list(argv))
        if argv[0] == "reg" and reg_code != 0:
            return reg_code, "", "not found"  # reg 跑不起来：读注册表这条路走不通
        if argv[0] == "reg" and argv[1] == "query":
            key, name = argv[2], argv[4]
            table = {"UninstallString": f'"{un}" /currentuser'} if key == ukey else {}
            if name not in table or not table[name]:
                return 1, "", "ERROR: 系统找不到指定的注册表项或值。"
            return 0, f"\r\n{key}\r\n    {name}    REG_SZ    {table[name]}\r\n\r\n", ""
        return reg_code, "", ""

    one = {k: step[k] for k in ("op", "registry_keys")}
    one["dirs"], one["exes"], one["registry_guids"] = [str(tmp_path / "Programs" / "Familiar")], ["Uninstall Familiar.exe"], [guid]
    return one, custom, un, guid, calls, fake_run


def test_win_uninstaller_reads_the_registry_when_the_default_dir_has_no_uninstaller(tmp_path, monkeypatch):
    """默认目录里没有卸载程序：按 guid 读 UninstallString，跑注册表里记的那条命令（用户点「卸载」跑的就是它，
    卸载程序自己会拷到 %TEMP%，$INSTDIR 才删得干净），静默开关 /S 由执行器加"""
    step, custom, un, _guid, calls, fake_run = _registry_fixture(tmp_path)
    monkeypatch.setattr(uninstall_exec, "_run", fake_run)
    out = uninstall_exec.op_nsis_uninstall(step, {}, str(tmp_path))
    assert [r["status"] for r in out] == ["removed"], out
    assert out[0]["what"] == str(un)
    assert [c for c in calls if c[0] == str(un)] == [[str(un), "/S", "/currentuser"]], calls


def test_win_uninstaller_does_not_duplicate_the_silent_flag(tmp_path, monkeypatch):
    """注册表里只有 QuietUninstallString（它自己带 /S）：不再加第二个 /S"""
    step, _custom, un, guid, calls, fake_run = _registry_fixture(tmp_path)

    def only_quiet(argv, timeout=30):
        if argv[0] == "reg" and argv[4] == "UninstallString":
            return 1, "", "找不到"
        if argv[0] == "reg" and argv[4] == "QuietUninstallString":
            return 0, f'    {argv[4]}    REG_SZ    "{un}" /currentuser /S', ""
        return fake_run(argv, timeout)

    monkeypatch.setattr(uninstall_exec, "_run", only_quiet)
    out = uninstall_exec.op_nsis_uninstall(step, {}, str(tmp_path))
    assert [r["status"] for r in out] == ["removed"], out
    assert [c for c in calls if c[0] == str(un)] == [[str(un), "/S", "/currentuser"]], calls


def test_win_uninstaller_says_why_the_registry_route_could_not_run(tmp_path, monkeypatch):
    """读不到就 skipped + 原因码（不是静默 absent）：reg 跑不起来 / UninstallString 解析不了 / 注册表指着的卸载程序没了"""
    cases = [
        ({"reg_code": 127}, "registry-unreadable"),
        ({"exe_on_disk": False}, "registry-uninstaller-missing"),
    ]
    for kw, want in cases:
        step, _custom, _un, _guid, _calls, fake_run = _registry_fixture(tmp_path / want, **kw)
        monkeypatch.setattr(uninstall_exec, "_run", fake_run)
        out = uninstall_exec.op_nsis_uninstall(step, {}, str(tmp_path))
        assert [r["status"] for r in out] == ["skipped"], (want, out)
        assert out[0]["detail"].startswith(want), out

    # UninstallString 是坏的（引号没闭合）：解析不出 exe → skipped + registry-uninstall-string-unparsed
    step, _c, _u, _g, _calls, _fake = _registry_fixture(tmp_path / "bad")
    monkeypatch.setattr(uninstall_exec, "_run", lambda argv, timeout=30: (
        (0, f"\r\n{argv[2]}\r\n    {argv[4]}    REG_SZ    \"C:\\half\r\n", "") if argv[1] == "query" and argv[4] == "UninstallString"
        else (1, "", "not found")))
    out = uninstall_exec.op_nsis_uninstall(step, {}, str(tmp_path))
    assert [r["status"] for r in out] == ["skipped"], out
    assert out[0]["detail"].startswith("registry-uninstall-string-unparsed"), out


def test_win_uninstaller_registry_key_absent_is_still_absent(tmp_path, monkeypatch):
    """这一档真没装（注册表里也没有它的卸载项）：仍是 absent，不算失败、也不留 skipped 噪声"""
    step, _custom, _un, _guid, _calls, _fake = _registry_fixture(tmp_path)
    monkeypatch.setattr(uninstall_exec, "_run", lambda argv, timeout=30: (1, "", "ERROR: 找不到"))
    out = uninstall_exec.op_nsis_uninstall(step, {}, str(tmp_path))
    assert [r["status"] for r in out] == ["absent"], out
    assert out[0]["detail"].startswith("registry-key-absent"), out


def test_win_uninstaller_never_runs_the_same_uninstaller_twice(tmp_path, monkeypatch):
    """两档指向同一个安装目录（open 的 zh / en 是同一个卸载程序）：只跑一次，第二档记 absent + registry-same-uninstaller"""
    step = step_by_id("win-uninstaller")
    i = step["exes"].index("Uninstall Familiar.exe")
    guid = step["registry_guids"][i]
    custom = tmp_path / "Familiar"
    custom.mkdir()
    un = custom / "Uninstall Familiar.exe"
    un.write_text("x", encoding="utf-8")
    runs = []

    def fake_run(argv, timeout=30):
        if argv[0] == "reg":
            key, name = argv[2], argv[4]
            if name == "UninstallString" and key.endswith(guid):
                return 0, f'    {name}    REG_SZ    "{un}" /currentuser', ""
            return 1, "", ""
        runs.append(list(argv))
        return 0, "", ""

    monkeypatch.setattr(uninstall_exec, "_run", fake_run)
    one = {"op": "nsis_uninstall", "registry_keys": step["registry_keys"],
           "dirs": [str(tmp_path / "a" / "Familiar"), str(tmp_path / "b" / "Familiar")],
           "exes": ["Uninstall Familiar.exe", "Uninstall Familiar.exe"], "registry_guids": [guid, guid]}
    out = uninstall_exec.op_nsis_uninstall(one, {}, str(tmp_path))
    assert [r["status"] for r in out] == ["removed", "absent"], out
    assert out[1]["detail"].startswith("registry-same-uninstaller"), out
    assert runs == [[str(un), "/S", "/currentuser"]], runs


def test_win_uninstaller_refuses_a_manifest_whose_guids_are_misaligned(tmp_path):
    """guids 和 dirs 长度不一致 = 清单写坏了：跑会错位到别的变体，宁可 failed 也不猜"""
    one = {"op": "nsis_uninstall", "dirs": [str(tmp_path / "Familiar")], "exes": ["Uninstall Familiar.exe"],
           "registry_guids": ["a", "b"]}
    with pytest.raises(ValueError):
        uninstall_exec.op_nsis_uninstall(one, {}, str(tmp_path))


def test_registry_fallback_parses_electron_builders_uninstall_string():
    """electron-builder 写的是 '"$INSTDIR\\Uninstall X.exe" /currentuser'（带引号，路径里有空格也切得对）"""
    assert uninstall_exec.parse_uninstall_string('"C:\\Users\\u\\AppData\\Local\\Programs\\Familiar\\Uninstall Familiar.exe" /currentuser') == \
        ("C:\\Users\\u\\AppData\\Local\\Programs\\Familiar\\Uninstall Familiar.exe", ["/currentuser"])
    assert uninstall_exec.parse_uninstall_string('"D:\\My Apps\\Familiar\\Uninstall Familiar.exe" /allusers --keep-shortcuts') == \
        ("D:\\My Apps\\Familiar\\Uninstall Familiar.exe", ["/allusers", "--keep-shortcuts"])
    assert uninstall_exec.parse_uninstall_string('"C:\\half') == ("", [])
    assert uninstall_exec.parse_uninstall_string("") == ("", [])
