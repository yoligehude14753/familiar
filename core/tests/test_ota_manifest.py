# ops/ota_manifest.py（docs/design/release-switch.md，T-139）：构建号比线上大才发、包按版本命名、校验齐了才换清单、留上一版能一键切回、只删两版都不用的包。
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parents[2] / "ops" / "ota_manifest.py"


def run(*a):
    return subprocess.run([sys.executable, str(TOOL), *map(str, a)], capture_output=True, text=True, timeout=60)


def pkg(d: Path, name: str, body: bytes, key: str, build: int) -> dict:
    (d / name).write_bytes(body)
    return {key: {"version": f"1.0+{build}", "build": build, "file": name, "sha256": hashlib.sha256(body).hexdigest(), "size": len(body), "notes": ""}}


def manifest(d: Path, m: dict, name="ota-manifest.json") -> Path:
    (d / name).write_text(json.dumps(m))
    return d / name


def test_check_build(tmp_path):
    live = manifest(tmp_path, {"android-cn": {"build": 10}, "macos-zh": {"build": 10}}, "live.json")
    assert run("check-build", manifest(tmp_path, {"android-cn": {"build": 11}, "windows-zh": {"build": 1}}, "a.json"), live).returncode == 0
    r = run("check-build", manifest(tmp_path, {"android-cn": {"build": 11}, "macos-zh": {"build": 10}}, "b.json"), live)
    assert r.returncode == 1 and "macos-zh" in r.stderr
    assert run("check-build", tmp_path / "a.json", tmp_path / "nope.json").returncode == 0  # 第一次发：线上没有清单


def test_version_names(tmp_path):
    m = {**pkg(tmp_path, "android-cn.apk", b"a1", "android-cn", 7), **pkg(tmp_path, "macos-zh.zip", b"m1", "macos-zh", 7)}
    manifest(tmp_path, m)
    assert run("version-names", tmp_path).returncode == 0
    got = json.loads((tmp_path / "ota-manifest.json").read_text())
    assert got["android-cn"]["file"] == "android-cn-b7.apk" and (tmp_path / "android-cn-b7.apk").read_bytes() == b"a1"
    assert not (tmp_path / "android-cn.apk").exists()


def test_switch_keeps_previous_and_rolls_back(tmp_path):
    dist, stage = tmp_path / "dist", tmp_path / "stage"
    dist.mkdir(), stage.mkdir()
    old = pkg(dist, "android-cn-b7.apk", b"old", "android-cn", 7)
    manifest(dist, old)
    new = pkg(dist, "android-cn-b8.apk", b"new", "android-cn", 8)
    nm = manifest(stage, new)
    assert run("switch", dist, nm).returncode == 0
    assert json.loads((dist / "ota-manifest.json").read_text()) == old  # 不带 --apply 不动
    (dist / "android-cn-b8.apk").write_bytes(b"ne")  # 包没传完
    r = run("switch", dist, nm, "--apply")
    assert r.returncode == 1 and "大小" in r.stderr and json.loads((dist / "ota-manifest.json").read_text()) == old
    (dist / "android-cn-b8.apk").write_bytes(b"new")
    assert run("switch", dist, nm, "--apply").returncode == 0
    assert json.loads((dist / "ota-manifest.json").read_text()) == new
    assert json.loads((dist / "ota-manifest.prev.json").read_text()) == old
    (dist / "android-cn-b6.apk").write_bytes(b"older")
    assert run("prune", dist, "--apply").returncode == 0
    assert not (dist / "android-cn-b6.apk").exists() and (dist / "android-cn-b7.apk").exists()  # 上一版的包留着
    assert run("rollback", dist, "--apply").returncode == 0
    assert json.loads((dist / "ota-manifest.json").read_text()) == old
    assert json.loads((dist / "ota-manifest.prev.json").read_text()) == new  # 再跑一次 rollback 就切回去


def test_rollback_refuses_when_previous_packages_gone(tmp_path):
    manifest(tmp_path, pkg(tmp_path, "a-b2.apk", b"x", "android-cn", 2))
    assert run("rollback", tmp_path, "--apply").returncode == 2  # 没有上一版清单
    manifest(tmp_path, {"android-cn": {"build": 1, "file": "a-b1.apk", "size": 1, "sha256": "0" * 64}}, "ota-manifest.prev.json")
    r = run("rollback", tmp_path, "--apply")
    assert r.returncode == 1 and "不在" in r.stderr
