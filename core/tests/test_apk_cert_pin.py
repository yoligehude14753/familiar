"""在隔离目录运行装包和发版检查，用 SDK 和 Java 命令桩验证指纹、轮换证明与发布流程的接线。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APK_CHECK = ROOT / "ops" / "apk_check.sh"
SIGNING = ROOT / "proto" / "android_signing.json"


def run(bash: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", bash], capture_output=True, text=True, encoding="utf-8", timeout=60,
                          cwd=str(ROOT), env=env)


def fingerprints(key: str = "sha256_cert_fingerprints") -> list[str]:
    return json.loads(SIGNING.read_text(encoding="utf-8"))[key]


def test_previous_signer_is_not_a_release_pin():
    current, = fingerprints()
    previous, = fingerprints("previous_sha256_cert_fingerprints")
    assert previous != current
    p = run(f'source ops/apk_check.sh; apk_signing_cert_allowed "{previous}" "old-signer"')
    assert p.returncode == 1 and previous.lower().replace(":", "") in p.stderr


def test_registered_fingerprint_passes_in_any_case_or_spacing():
    """proto 里写的是 XX:…:XX 大写；apksigner / keytool 给的大小写、冒号有无都该认（归一化只有一处）。"""
    for fp in fingerprints():
        for form in (fp, fp.lower(), fp.replace(":", ""), fp.lower().replace(":", "")):
            p = run(f'source ops/apk_check.sh; apk_signing_cert_allowed "{form}" "KEYSHA"')
            assert p.returncode == 0, (form, p.stdout, p.stderr)


def test_unknown_fingerprint_fails_and_prints_both_sides():
    unknown = "ab" * 32
    p = run(f'source ops/apk_check.sh; apk_signing_cert_allowed "{unknown}" "apk-cn"')
    assert p.returncode == 1
    assert p.stderr.count(unknown) == 1, "打印错签指纹，不能当成已登记的证书"
    for fp in fingerprints():
        assert fp.lower().replace(":", "") in p.stderr, "要打印 proto/android_signing.json 里登记的那份"


def test_empty_fingerprint_is_an_error_not_a_pass():
    """apksigner 没打印 digest（解析失败 / 换了输出格式）时不能当成「通过」。"""
    p = run('source ops/apk_check.sh; apk_signing_cert_allowed "" "apk-cn"')
    assert p.returncode == 1
    assert "没有证书指纹可比" in p.stderr


def test_missing_signing_file_is_an_error(tmp_path):
    """签名事实文件不在（换机器 / 半份 checkout）：直接失败，不静默跳过。"""
    repo = tmp_path / "repo"
    (repo / "ops").mkdir(parents=True)
    (repo / "proto").mkdir()
    (repo / "ops" / "apk_check.sh").write_text(APK_CHECK.read_text(encoding="utf-8"), encoding="utf-8")
    p = subprocess.run(["bash", "-c", 'source ops/apk_check.sh; apk_signing_cert_allowed "$1" "apk-cn"', "bash", "a" * 64],
                       capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=str(repo))
    assert p.returncode == 1
    assert "没有签名事实文件" in p.stderr


@pytest.mark.parametrize("script", ["apk_check.sh", "check_release_consistency.sh"])
@pytest.mark.parametrize("case,allowed", [
    ("pinned_debug_subject", True), ("v3_only", True),
    ("unknown_release_subject", False), ("previous_signer", False), ("multiple_signers", False),
    ("v1_only", False), ("v2_only", False), ("v31_only", False), ("missing_lineage", False),
    ("v2_and_v3", False), ("v3_and_v31", False), ("missing_java", False), ("missing_reference", False),
    ("missing_count", False), ("missing_digest", False), ("duplicate_digest", False),
    ("extra_signer_digest", False), ("debuggable", False), ("badging_failed", False),
    ("verify_failed", False), ("keytool_only", False),
])
def test_installer_and_release_check_the_same_signed_apk(tmp_path, script, case, allowed):
    for path in (APK_CHECK, ROOT / "ops/check_release_consistency.sh", SIGNING,
                 ROOT / "ops/VerifyApkLineage.java", ROOT / "proto/android_signing.lineage"):
        target = tmp_path / path.relative_to(ROOT)
        target.parent.mkdir(exist_ok=True)
        shutil.copy2(path, target)
    profile = tmp_path / "profiles/out/open.json"
    profile.parent.mkdir(parents=True)
    profile.write_text(json.dumps({"identity": {"android_app_id": "dev.yoli.pam"},
                                   "android": {"cn": {"app_id": "dev.yoli.pam"}}}))
    apk = tmp_path / "release.apk"
    with zipfile.ZipFile(apk, "w") as z:
        z.writestr("classes.dex", "test")
    (tmp_path / "ota-manifest.json").write_text(json.dumps({"android-cn": {"build": 10, "file": apk.name}}))

    def tool(name, body):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
        return str(path)

    pin = fingerprints()[0].replace(":", "").lower()
    previous = fingerprints("previous_sha256_cert_fingerprints")[0].replace(":", "").lower()
    digest = {"unknown_release_subject": "b" * 64, "previous_signer": previous}.get(case, pin)
    subject = "Android Debug" if case == "pinned_debug_subject" else "Familiar Release"
    versions = {"v1_only": {"1"}, "v2_only": {"2"}, "v31_only": {"3.1"},
                "v2_and_v3": {"2", "3"}, "v3_and_v31": {"3", "3.1"}}.get(case, {"3"})
    output = ["Verifies", f"Verified using v1 scheme (JAR signing): {str('1' in versions).lower()}"]
    for v in ("2", "3", "3.1"):
        output.append(f"Verified using v{v} scheme (APK Signature Scheme v{v}): {str(v in versions).lower()}")
    if case != "missing_count":
        output.append(f"Number of signers: {2 if case == 'multiple_signers' else 1}")
    output.append(f"Signer #1 certificate DN: CN={subject}")
    if case != "missing_digest":
        output.append(f"Signer #1 certificate SHA-256 digest: {digest}")
    if case == "duplicate_digest":
        output.append(output[-1])
    output.append(f"Signer #1 public key SHA-256 digest: {'e' * 64}")
    if case == "extra_signer_digest":
        output.append(f"Signer #2 certificate SHA-256 digest: {'c' * 64}")
    signer = tool("apksigner", '''[ "$1" = verify ] && [ "$4" = "$APK" ] || exit 10
case "$2 $3" in '--verbose --print-certs'|'--print-certs --verbose') ;; *) exit 11 ;; esac
cat <<'EOF'
''' + "\n".join(output) + f"\nEOF\nexit {int(case == 'verify_failed')}")
    if case == "keytool_only":
        Path(signer).unlink()
    badging = tool("aapt2", '''[ "$1 $2" = 'dump badging' ] && [ "$3" = "$APK" ] || exit 10
echo "package: name='dev.yoli.pam' versionCode='10' versionName='1.0'"
''' + ("echo application-debuggable\n" if case == "debuggable" else "") + f"exit {int(case == 'badging_failed')}")
    # 当前指纹和 v3 验签都通过时，仍须核验实包内的签名历史。记录调用以区分拒绝原因。
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib/apksigner.jar").write_bytes(b"sdk")
    if case == "missing_reference":
        (tmp_path / "proto/android_signing.lineage").unlink()
    if case != "missing_java":
        tool("java/bin/java", '''[ "$1" = -cp ] && [ "$2" = "$HOME/lib/apksigner.jar" ] || exit 11
[ "$3" = "$HOME/ops/VerifyApkLineage.java" ] && [ "$4" = "$APK" ] || exit 12
[ "$5" = "$HOME/proto/android_signing.lineage" ] && [ -s "$5" ] || exit 13
[ "$6" = "$EXPECTED_PREVIOUS" ] && [ "$7" = "$EXPECTED_CURRENT" ] || exit 14
echo checked > "$HOME/lineage-checked"
''' + f"exit {int(case == 'missing_lineage')}")
    env = {**os.environ, "HOME": str(tmp_path), "APK": str(apk), "APKSIGNER": signer, "AAPT2": badging,
           "JAVA_HOME": str(tmp_path / "java"), "EXPECTED_PREVIOUS": previous, "EXPECTED_CURRENT": pin,
           "KEYTOOL": tool("keytool", "echo 'Owner: CN=Familiar Release'"), "APK_BUILD_TOOLS": str(tmp_path)}
    args = [str(apk), "dev.yoli.pam", "10"] if script == "apk_check.sh" else [
        "--dist", str(tmp_path), "--skip-macos", "--skip-sums"]
    result = subprocess.run(["bash", f"ops/{script}", *args], cwd=tmp_path, env=env, capture_output=True,
                            text=True, timeout=30)
    assert result.returncode == (0 if allowed else 1), (result.stdout, result.stderr)
    if allowed or case == "missing_lineage":
        assert (tmp_path / "lineage-checked").exists(), (result.stdout, result.stderr)
