"""实际走两种交付容器，通过后再逐项污染来源、版本和身份。
运行：pytest -q core/tests/test_desktop_artifact_verification.py
需要 git；Windows 测例另用 makensis 和 7z，所有构造均在临时目录中完成。
"""
import io
import json
from importlib import import_module
import plistlib
import shutil
import struct
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
verifier = import_module("verify_desktop_artifact")


@pytest.fixture
def release(tmp_path, monkeypatch):
    if shutil.which("git") is None:
        pytest.skip("需要 git，本机没有")
    inside_repo = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--is-inside-work-tree"], capture_output=True).returncode == 0
    if not inside_repo:
        pytest.skip(f"{ROOT} 不是 git 仓库（如只同步了源码的测试机），无法按提交构造包")
    # 以目标提交中的源码构造包，工作树可能含另一项尚未提交的修改。
    ref = verifier.git("rev-parse", "HEAD").decode().strip()
    monkeypatch.setenv("FAMILIAR_OVERLAY_DIR", str(ROOT / "profiles/testdata/overlay"))
    core = tmp_path / "Core"
    core.mkdir()
    archive = verifier.git("archive", ref, "--", "core/src", "diary/src", *verifier.CORE_FILES)
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        source.extractall(core, filter="data")
    return ref, core


def core_metadata(path, profile, scheme, ref, version):
    payload = {"sha": ref[:8], "version": version, "profile_id": profile["id"],
               "core_update_channel": profile["core"]["ota_channel"],
               "seed": profile["core_seed"], "url_scheme": scheme}
    (path / "core/BUILD_INFO.json").write_text(json.dumps(payload))


def test_mac_package_and_zip(release, tmp_path):
    ref, core = release
    profile = verifier.profile_for(ref, "official-global")
    mac = profile["mac"]["en"]
    version = "0.4.0.6" + profile.get("version_suffix", {}).get("en", "")
    core_metadata(core, profile, mac["url_scheme"], ref, version)
    app = tmp_path / "Familiar.app"
    resources = app / "Contents/Resources"
    resources.mkdir(parents=True)
    core.rename(resources / "Core")
    plist_file = app / "Contents/Info.plist"
    plist = dict(CFBundleIdentifier=mac["bundle_id"], CFBundleDisplayName=mac["app_name"],
                 PamSoloHome=mac["data_dir"], PamSoloPort=str(mac["port"]), PamOtaChannel=mac["ota_channel"],
                 PamVariant="en", PamLocale="en", PamSoloLabel=mac["launchd_label"], PamSupportDir=mac["support_dir"],
                 CFBundleShortVersionString=version, CFBundleURLTypes=[{"CFBundleURLSchemes": [mac["url_scheme"]]}],
                 PamPermDefaults=profile["defaults"]["permissions"]["mac"], PamSourceDefaults=profile["defaults"]["sources"])
    plist_file.write_bytes(plistlib.dumps(plist))
    args = (ref, "official-global", "0.4.0.6", "en")
    assert verifier.verify(app, *args).startswith("PASS")
    zipped = tmp_path / "global.app.zip"
    with zipfile.ZipFile(zipped, "w") as archive:
        for path in app.rglob("*"):
            if path.is_file():
                archive.write(path, path.relative_to(tmp_path))
    assert verifier.verify(zipped, *args).startswith("PASS")
    with pytest.raises(verifier.VerificationError, match="Core version mismatch"):
        verifier.verify(app, ref, "official-global", "0.4.0.7", "en")
    plist_file.write_bytes(plistlib.dumps(dict(plist, CFBundleIdentifier="test.wrong")))
    with pytest.raises(verifier.VerificationError, match="CFBundleIdentifier mismatch"):
        verifier.verify(app, *args)
    (resources / "Core/core/src/pam/store/db.py").write_bytes(b"# mixed source")
    with pytest.raises(verifier.VerificationError, match="source differs"):
        verifier.verify(app, *args)


@pytest.mark.skipif(not (shutil.which("7z") and shutil.which("makensis")), reason="requires 7z and makensis")
def test_windows_installer(release, tmp_path):
    ref, core = release
    profile = verifier.profile_for(ref, "official-cn")
    win = profile["windows"]["zh"]
    version = "0.4.0.6" + profile.get("version_suffix", {}).get("zh", "")
    core_metadata(core, profile, win["url_scheme"], ref, version)
    resources = tmp_path / "resources"
    resources.mkdir()
    core.rename(resources / "Core")
    info = {"version": version, "locale": "zh", "defaults": profile["defaults"], "variant": {
        "productName": win["product_name"], "appId": win["app_id"], "dataDir": win["data_dir"], "port": win["port"],
        "protocol": win["url_scheme"], "otaChannel": win["ota_channel"], "nsisGuid": win["nsis_guid"],
    }}
    package = {"productName": win["product_name"], "name": win["exe_name"].lower() + "-windows", "version": "0.4.0"}
    members = [json.dumps(value).encode() for value in (info, package)]
    file1 = {"offset": "0", "size": len(members[0])}
    file2 = {"offset": str(len(members[0])), "size": len(members[1])}
    header = json.dumps({"files": {"resources": {"files": {"build-info.json": file1}}, "package.json": file2}}).encode()
    aligned = (len(header) + 3) // 4 * 4
    preamble = struct.pack("<IIII", 4, 8 + aligned, 4 + aligned, len(header))
    (resources / "app.asar").write_bytes(preamble + header.ljust(aligned, b"\0") + b"".join(members))
    subprocess.run(["7z", "a", "-mx=1", "app-64.7z", "resources"], cwd=tmp_path, check=True, capture_output=True)
    spec = tmp_path / "build.nsi"
    spec.write_text('OutFile "Mock.exe"\nSection\nSetOutPath "$PLUGINSDIR"\nFile "app-64.7z"\nSectionEnd\n')
    subprocess.run(["makensis", spec.name], cwd=tmp_path, check=True, capture_output=True)
    assert verifier.verify(tmp_path / "Mock.exe", ref, "official-cn", "0.4.0.6", "zh").startswith("PASS")
