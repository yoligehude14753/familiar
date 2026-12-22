# 版本号格式 x.y.z[.n] 的回归：格式权威在 ops/lib/variant_version.py，用例表 ops/lib/version_cases.json（Windows 的 node 测试读同一份）。
# 发版线（VERSION 已是四段 0.4.0.1）曾因各处各写一个三段正则而全线报错：release_seq.sh 退出「VERSION 不是 x.y.z」、test_variant_version 红。
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# 版本格式的实现与对表用例有两份：ops/lib（治理版，随私有 ops/ 一起不进导出）与 scripts/lib（scripts/ 与 Windows 的
# version.test.mjs 都在用，导出仓保留）。私有那份在就优先用它；ops/ 不在时退到 scripts/lib —— 两份的 --check /
# --check-tag / --semver3 / --next 与用例表逐条等价，所以导出仓里的格式回归照旧真跑，不整份跳过。
PRIVATE_LIB = REPO / "ops" / "lib"
LIB = PRIVATE_LIB if (PRIVATE_LIB / "variant_version.py").is_file() else REPO / "scripts" / "lib"
VV = LIB / "variant_version.py"
CASES = json.loads((LIB / "version_cases.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(VV.parent))
import variant_version as vv  # noqa: E402


def cli(*args: str):
    return subprocess.run([sys.executable, "-I", str(VV), *args], capture_output=True, text=True)


@pytest.mark.parametrize("v", CASES["core_valid"])
def test_core_valid(v):
    assert cli("--check", v).returncode == 0
    assert vv.parse(v)


@pytest.mark.parametrize("v", CASES["core_invalid"])
def test_core_invalid(v):
    assert cli("--check", v).returncode == 2
    with pytest.raises(ValueError):
        vv.parse(v)


@pytest.mark.parametrize("v", CASES["tag_valid"])
def test_tag_valid(v):
    assert cli("--check-tag", v).returncode == 0


@pytest.mark.parametrize("v", CASES["tag_invalid"])
def test_tag_invalid(v):
    assert cli("--check-tag", v).returncode == 2


def test_order_is_numeric_per_segment_not_string():
    keys = [vv.parse(v) for v in CASES["order"]]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)
    assert vv.parse("0.4.0.10") > vv.parse("0.4.0.9") and "0.4.0.10" < "0.4.0.9"  # 字符串比较会反
    assert vv.parse("0.4.0") < vv.parse("0.4.0.1") < vv.parse("0.4.1")


@pytest.mark.parametrize("display,want", CASES["semver3"].items())
def test_semver3_maps_to_three_segments(display, want):
    assert vv.semver3(display) == want and cli("--semver3", display).stdout.strip() == want


@pytest.mark.parametrize("v", CASES["semver3_invalid"])
def test_semver3_invalid(v):
    with pytest.raises(ValueError):
        vv.semver3(v)


@pytest.mark.parametrize("c", CASES["next"], ids=lambda c: f"{c['version']}|{c['last'] or '-'}")
def test_next(c, tmp_path):
    assert vv.next_display(c["version"], c["last"]) == c["want"]
    vf, sf = tmp_path / "VERSION", tmp_path / "seq"
    vf.write_text(c["version"] + "\n")
    if c["last"]:
        sf.write_text(c["last"] + "\n")
    assert cli("--next", str(vf), str(sf)).stdout.strip() == c["want"]


@pytest.mark.parametrize("v", CASES["next_invalid_version"])
def test_next_rejects_bad_version(v, tmp_path):
    vf = tmp_path / "VERSION"
    vf.write_text(v + "\n")
    r = cli("--next", str(vf))
    assert r.returncode == 2 and r.stdout == ""


def test_repo_version_file_is_valid_and_release_seq_accepts_it():
    # ops/release_seq.sh 是私有发版脚本，开源仓没有它：这条跨脚本用例只在私有树里跑。
    if not (REPO / "ops" / "release_seq.sh").is_file():
        pytest.skip("私有发版序号脚本不在开源仓（私有覆盖层注入）")
    v = (REPO / "VERSION").read_text().strip()
    assert vv.parse(v)
    env = {**os.environ, "PAM_RELEASE_SEQ": "/nonexistent/.release_seq"}
    r = subprocess.run(["bash", str(REPO / "ops" / "release_seq.sh"), "next"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert vv.parse(r.stdout.strip()) >= vv.parse(v)


def test_four_segment_version_through_every_script_entry(tmp_path):
    """PAM_DISPLAY_VERSION=0.4.0.1 在各脚本的校验入口都被接受，五段 / 带 v 的被拒。"""
    for ok in ("0.4.0.1", "0.4.0"):
        assert cli("--check", ok).returncode == 0
    rel = subprocess.run(["bash", str(REPO / "scripts" / "release.sh"), "0.4.0.1"], capture_output=True, text=True, cwd=REPO)
    assert "用法" not in rel.stderr  # 格式被接受（后续因工作区 / 分支状态走 dry-run 或报别的错都不是格式问题）
    for bad in ("0.4.0.1.2", "v0.4.0.1", ""):
        r = subprocess.run(["bash", str(REPO / "scripts" / "release.sh"), bad], capture_output=True, text=True, cwd=REPO)
        assert r.returncode == 2 and "用法" in r.stderr
        # ops/release_seq.sh 只存在于私有树：它在场时一并验「同一个坏版本号也被序号脚本拒掉」，不在场时这条自然不成立。
        seq = REPO / "ops" / "release_seq.sh"
        if seq.is_file():
            assert subprocess.run(["bash", str(seq), "commit", bad], capture_output=True, text=True).returncode == 2
