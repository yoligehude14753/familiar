# cli / web 的 package.json 与 macos Info.plist 里的版本号必须跟 VERSION 一致：这三处从改名那轮起一直写着 0.1.0，没人读、也没人改，
# 直到 npm 发布撞号、App「关于」在开发运行里报了个 0.1.0。闸在 ops/ci/check_manifest_version.py
# （beta_build 门禁段、verify_build 的 core 步骤、daheng 全量 pytest 都会跑），这里钉住它的判定本身。
#
# 两层：前一半直接调判定函数（快、只测算法）；后一半全部 subprocess 跑真脚本，测的是命令行契约
# （--check-unique 的撞号 / 退出码 / 摘要、三段四段版本号、用法错误、不带参数的回归），不 import 被测逻辑。
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# 清单版本闸（ops/ci/check_manifest_version.py）不进开源仓；前半段直接调它、后半段 subprocess 跑它，缺席即整模块跳过。
if not (ROOT / "ops" / "ci" / "check_manifest_version.py").is_file():
    pytest.skip("ops/ci 清单版本闸不在开源仓（私有覆盖层注入）", allow_module_level=True)
sys.path.insert(0, str(ROOT / "ops" / "ci"))

import check_manifest_version as cmv  # noqa: E402

PKG = '{\n  "name": "t",\n  "version": "0.6.1"\n}\n'
PLIST = '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0">\n<dict>\n\t<key>CFBundleShortVersionString</key><string>0.6.1</string>\n</dict>\n</plist>\n'


def test_repo_three_spots_match_version():
    assert cmv.check_all(cmv.version()) == []


def test_semver_takes_three_segments():
    """四段的 VERSION（x.y.z.n 修复版）进 npm 只取前三段，Info.plist 用原文。"""
    assert cmv.semver("0.6.1.3") == "0.6.1" and cmv.expected("display", "0.6.1.3") == "0.6.1.3"
    assert cmv.expected("semver", "0.6.1") == "0.6.1"


def test_stale_number_is_reported():
    _, what, pattern, kind = cmv.targets()[0]
    bad = cmv.check(PKG.replace("0.6.1", "0.1.0"), pattern, cmv.expected(kind, "0.6.1"), "cli/package.json", what)
    assert len(bad) == 1 and "0.1.0" in bad[0] and "0.6.1" in bad[0]


def test_missing_field_is_reported():
    _, what, pattern, kind = cmv.targets()[2]
    bad = cmv.check("<?xml version=\"1.0\"?>\n<plist><dict/></plist>\n", pattern, "0.6.1", "macos/Resources/Info.plist", what)
    assert len(bad) == 1 and "找不到" in bad[0]


def test_pattern_only_touches_the_version_value():
    for rel, what, pattern, kind in cmv.targets():
        text = PKG if rel.endswith(".json") else PLIST
        m = pattern.search(text)
        assert m and m.group(1) == "0.6.1", (rel, what, kind)


# ── 命令行契约（subprocess 跑真脚本）─────────────────────────────────────────────
# 脚本自己按 __file__ 的 parents[2] 认仓库根，所以把**真脚本原样拷进临时目录**就等于换掉了 VERSION、
# 三处版本号和「既有 build 记录」这三样 fixture，全程不写仓库。cwd 也设成这个假仓库根，于是 cwd 与
# ROOT 重合：记录文件不管按哪个根解析都落在同一处，用例不必猜实现细节。HOME 换成临时目录避开本机
# git / 缓存；「既有记录」用 dist/ota-manifest.json 造（build 号存整数，与 ops/ota_manifest.py 一致）。
# PAM_MANIFEST_GIT=0 关掉 tag 来源（脚本自己留的测试开关）：用例不跑 git、不依赖本机 tag，也不联网。
CLI = ROOT / "ops" / "ci" / "check_manifest_version.py"
VARIANT_VERSION = ROOT / "ops" / "lib" / "variant_version.py"


def _repo(tmp_path: Path, version: str = "0.6.1") -> Path:
    """搭一个 CLI 认得出的假仓库根：三处版本号与 VERSION 自洽，且还没有任何 build 记录。"""
    repo = tmp_path / "repo"
    for rel in ("ops/ci", "ops/lib", "cli", "web", "macos/Resources"):
        (repo / rel).mkdir(parents=True)
    shutil.copy2(CLI, repo / "ops/ci/check_manifest_version.py")
    shutil.copy2(VARIANT_VERSION, repo / "ops/lib/variant_version.py")
    (repo / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    semver3 = ".".join(version.split(".")[:3])
    (repo / "cli/package.json").write_text(f'{{\n  "name": "cli",\n  "version": "{semver3}"\n}}\n', encoding="utf-8")
    (repo / "web/package.json").write_text(f'{{\n  "name": "web",\n  "version": "{semver3}"\n}}\n', encoding="utf-8")
    (repo / "macos/Resources/Info.plist").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0">\n<dict>\n'
        f"\t<key>CFBundleShortVersionString</key>\n\t<string>{version}</string>\n</dict>\n</plist>\n",
        encoding="utf-8")
    return repo


def _run(repo: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    home = repo.parent / "home"
    home.mkdir(exist_ok=True)
    # 外层环境里跟 build/记录有关的一律清掉（PAM_MANIFEST_RECORDS 是脚本自己的隔离开关），
    # 只留本用例显式给的值：否则本机上设过 PAM_BUILD 的人跑这套测试会看到另一种红。
    drop = ("PAM_BUILD", "PAM_OTA_MANIFEST", "PAM_MANIFEST_RECORDS", "PAM_MANIFEST_GIT")
    full = {k: v for k, v in os.environ.items() if k not in drop}
    full["HOME"] = str(home)  # 隔离：不读本机 git config / 缓存
    full["PAM_MANIFEST_GIT"] = "0"
    full.update(env or {})
    return subprocess.run([sys.executable, str(repo / "ops/ci/check_manifest_version.py"), *args],
                          cwd=repo, capture_output=True, text=True, encoding="utf-8", env=full, timeout=120)


def _record_build(repo: Path, build: int, name: str = "macos-zh") -> Path:
    """造一条「已发布的 build」记录：dist/ota-manifest.json 里存整数 build 号。"""
    out = repo / "dist" / "ota-manifest.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({name: {"version": f"0.6.1+{build}", "build": build,
                                      "file": f"{name}-b{build}.zip", "sha256": "0" * 64,
                                      "size": 1, "notes": ""}}), encoding="utf-8")
    return out


def test_check_unique_passes_without_conflict(tmp_path):
    """没撞号：退出码 0，摘要里能看到 VERSION 与 build（排障时得看得出这次用的是哪个号）。"""
    r = _run(_repo(tmp_path), "--check-unique", "--build", "4242")
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "0.6.1" in r.stdout and "4242" in r.stdout, r.stdout


def test_check_unique_takes_build_from_pam_build(tmp_path):
    """不给 --build 时号可以由 PAM_BUILD 给（发版链路就是这么传的）；优先级次于 --build。"""
    r = _run(_repo(tmp_path), "--check-unique", env={"PAM_BUILD": "4242"})
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "4242" in r.stdout, r.stdout


def test_check_unique_reports_collision_and_suggests_next_build(tmp_path):
    """撞号：退出码 3（专属码，和硬错误 1 分开），stderr 说清冲突来源，并给出可用的下一个 build（照着重跑就能过）。"""
    repo = _repo(tmp_path)
    _record_build(repo, 4242)
    r = _run(repo, "--check-unique", "--build", "4242")
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "dist/ota-manifest.json" in r.stderr, r.stderr
    assert "4243" in r.stderr, r.stderr
    assert _run(repo, "--check-unique", "--build", "4243").returncode == 0  # 建议的号确实可用


def test_check_unique_hard_errors_stay_exit_1(tmp_path):
    """撞号挪到 3 之后，硬错误必须还是 1：坏 VERSION / 没号可用 / 用法错误都不许被当成「可以递增重试」。

    这是 ops/beta_build.sh 分流的另一半契约：只按退出码判，3 = 递增重试，1 = 直接停。
    """
    r = _run(_repo(tmp_path / "bad-version", "1.2.x"), "--check-unique", "--build", "4242")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "VERSION" in r.stderr and "撞号" not in r.stderr, r.stderr
    r = _run(_repo(tmp_path / "no-build-source"), "--check-unique")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "--build" in r.stderr or "PAM_BUILD" in r.stderr, r.stderr
    r = _run(_repo(tmp_path / "usage"), "--check-unique", "--write")
    assert r.returncode == 1, (r.stdout, r.stderr)


@pytest.mark.parametrize("version", ["1.2.3", "1.2.3.4"])
def test_version_format_accepts_three_and_four_segments(tmp_path, version):
    """三段（正式版）与四段（x.y.z.n 修复版）都合法：默认校验和 --check-unique 两条路都得放过。"""
    repo = _repo(tmp_path, version)
    r = _run(repo)
    assert r.returncode == 0, (r.stdout, r.stderr)
    r = _run(repo, "--check-unique", "--build", "4242")
    assert r.returncode == 0, (r.stdout, r.stderr)


@pytest.mark.parametrize("version", ["1.2", "1.2.3.4.5", "1.2.x"])
def test_version_format_rejects_bad_shapes(tmp_path, version):
    """少段 / 多段（五段）/ 非数字：--check-unique 的版本口径只认三段四段，退出码 1（硬错误，不是撞号 3）且说清问题在 VERSION。"""
    r = _run(_repo(tmp_path, version), "--check-unique", "--build", "4242")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "VERSION" in r.stderr, r.stderr


@pytest.mark.parametrize("version", ["1.2", "1.2.3.4.5", "1.2.x"])
def test_default_check_still_rejects_broken_version(tmp_path, version):
    """默认校验的版本口径：只认三段四段，少段 / 五段 / 非数字都在比对三处之前就非 0。"""
    r = _run(_repo(tmp_path, version))
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert "VERSION" in r.stderr, r.stderr


def test_check_unique_without_any_build_source_is_usage_error(tmp_path):
    """--check-unique 但没 --build、没 PAM_BUILD、仓库里也没记录：当用法错误挡住，别拿空号去比。"""
    r = _run(_repo(tmp_path), "--check-unique")
    assert r.returncode == 1, (r.stdout, r.stderr)  # 契约：1 = 硬错误，3 = 撞号
    assert "--build" in r.stderr or "PAM_BUILD" in r.stderr, r.stderr


def test_default_invocation_still_exits_0(tmp_path):
    """回归：不带参数还是只做三处版本一致性校验，一致就 exit 0（beta_build / verify_build 门禁靠它）。"""
    r = _run(_repo(tmp_path))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert "0.6.1" in r.stdout, r.stdout
