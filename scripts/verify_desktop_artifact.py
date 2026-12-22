#!/usr/bin/env python3
"""离线验证 Windows / macOS 桌面包的来源与配置身份。

用法：python3 scripts/verify_desktop_artifact.py ARTIFACT --ref REF --profile PROFILE --base-version VERSION --variant VARIANT
依赖：Python 3.11+、git；Windows 安装包检查另需 7z。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from lib import variant_version

ROOT = Path(__file__).resolve().parents[1]
CORE_PREFIXES = ("core/src/", "diary/src/")
CORE_FILES = ("core/pyproject.toml", "core/uv.lock", "diary/pyproject.toml")


class VerificationError(Exception):
    pass


def command(args: list[str], *, data: bytes | None = None) -> bytes:
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise VerificationError(result.stderr.decode(errors="replace").strip() or f"command failed: {args[0]}")
    return result.stdout


def git(*args: str) -> bytes:
    return command(["git", "-C", str(ROOT), *args])


def tracked_sources(ref: str) -> dict[str, str]:
    tree = git("ls-tree", "-rz", ref, "--", "core/src", "diary/src", *CORE_FILES)
    result = {}
    for entry in tree.rstrip(b"\0").split(b"\0"):
        meta, name = entry.split(b"\t", 1)
        result[name.decode()] = meta.split()[2].decode()
    return result


def read_asar(data: bytes, name: str) -> bytes:
    _, header_size, _, json_size = struct.unpack_from("<IIII", data)
    node = json.loads(data[16:16 + json_size])
    for part in name.split("/"):
        node = node["files"][part]
    start = 8 + header_size + int(node["offset"])
    return data[start:start + node["size"]]


def artifact_files(path: Path) -> dict[str, bytes]:
    if path.is_dir() and path.suffix == ".app":
        root = path
    elif path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            plists = [n for n in archive.namelist() if re.fullmatch(r"[^/]+\.app/Contents/Info\.plist", n)]
            if len(plists) != 1:
                raise VerificationError("Expected one app Info.plist in zip")
            prefix = plists[0].removesuffix("Info.plist") + "Resources/Core/"
            result = {"__desktop_metadata__": archive.read(plists[0])}
            for entry in archive.infolist():
                if entry.is_dir() or not entry.filename.startswith(prefix):
                    continue
                rel = entry.filename.removeprefix(prefix)
                if rel.startswith(CORE_PREFIXES) or rel in CORE_FILES + ("core/BUILD_INFO.json",):
                    if rel in result:
                        raise VerificationError(f"Duplicate package member: {rel}")
                    result[rel] = archive.read(entry)
            return result
    elif path.suffix.lower() == ".exe":
        return windows_files(path)
    else:
        raise VerificationError("Artifact must be a Windows .exe or a macOS .app/.zip")

    resources = root / "Contents" / "Resources"
    result = {}
    for base in (resources / "Core" / "core" / "src", resources / "Core" / "diary" / "src"):
        if base.is_dir():
            for file in base.rglob("*"):
                if file.is_file():
                    result[file.relative_to(resources / "Core").as_posix()] = file.read_bytes()
    for rel in CORE_FILES + ("core/BUILD_INFO.json",):
        file = resources / "Core" / rel
        if file.is_file():
            result[rel] = file.read_bytes()
    plist = root / "Contents" / "Info.plist"
    if not plist.is_file():
        raise VerificationError("Missing Contents/Info.plist")
    result["__desktop_metadata__"] = plist.read_bytes()
    return result


def windows_files(exe: Path) -> dict[str, bytes]:
    seven_zip = shutil.which("7z")
    if not seven_zip:
        raise VerificationError("7z is required to inspect a Windows installer")
    listing = command([seven_zip, "l", "-ba", str(exe)]).decode(errors="replace")
    archives = re.findall(r"(\$PLUGINSDIR/app-[^ \r\n]+\.7z)", listing.replace("\\", "/"))
    if len(archives) != 1:
        raise VerificationError("Expected one NSIS app archive")
    app_archive = command([seven_zip, "x", "-so", str(exe), archives[0]])
    with tempfile.TemporaryDirectory(prefix="familiar-artifact-") as temp:
        archive_path = Path(temp) / "app.7z"
        archive_path.write_bytes(app_archive)
        core = Path(temp) / "resources" / "Core"
        command([seven_zip, "x", "-y", f"-o{temp}", str(archive_path), "resources/app.asar",
                 "resources/Core/core/src", "resources/Core/diary/src",
                 *(f"resources/Core/{p}" for p in (*CORE_FILES, "core/BUILD_INFO.json"))])
        files = {p.relative_to(core).as_posix(): p.read_bytes() for p in core.rglob("*") if p.is_file()}
        asar = (Path(temp) / "resources/app.asar").read_bytes()
        for name in ("resources/build-info.json", "package.json"):
            files[name] = read_asar(asar, name)
        return files


def profile_for(ref: str, profile: str) -> dict:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", profile):
        raise VerificationError("Invalid profile name")
    # Compile the trusted release ref's profile with the same overlay as the builder.
    # Only the compiler's public JSON is consumed. Its sibling .env stays private.
    paths = ("profiles/compile.py", f"profiles/{profile}.toml", "core/src/pam/data/config_table.json",
             "core/src/pam/modules/REGISTRY.toml", "core/src/pam/prompts/policies")
    with tempfile.TemporaryDirectory(prefix="familiar-verify-profile-") as folder:
        base = Path(folder)
        for name in git("ls-tree", "-rz", "--name-only", ref, "--", *paths).decode().split("\0"):
            if name:
                dest = base / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(git("show", f"{ref}:{name}"))
        cmd = [sys.executable, "-I", str(base / "profiles/compile.py"), "--profile", profile,
               "--out", str(base / "out"), "--quiet"]
        command(cmd)
        doc = json.loads((base / "out" / f"{profile}.json").read_bytes())
        if doc.get("complete") is not True:
            raise VerificationError("Release profile has unresolved inputs")
        return doc


def compare_source_bytes(files: dict[str, bytes], ref: str) -> None:
    expected = tracked_sources(ref)
    actual_source_paths = {name for name in files if name.startswith(CORE_PREFIXES) or name in CORE_FILES}
    missing = sorted(set(expected) - actual_source_paths)
    unexpected = sorted(actual_source_paths - set(expected))
    if missing or unexpected:
        raise VerificationError(f"Core source file set differs from {ref}: missing={missing[:5]} unexpected={unexpected[:5]}")
    for name, blob_oid in expected.items():
        data = files[name]
        header = f"blob {len(data)}\0".encode()
        if hashlib.sha1(header + data).hexdigest() != blob_oid:
            raise VerificationError(f"Packaged source differs from {ref}: {name}")


def verify(path: Path, ref: str, profile: str, base_version: str, variant: str) -> str:
    ref = git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
    files = artifact_files(path)
    try:
        core_info = json.loads(files["core/BUILD_INFO.json"])
    except (KeyError, json.JSONDecodeError) as exc:
        raise VerificationError("Missing or invalid core/BUILD_INFO.json") from exc
    expected_sha = git("rev-parse", "--short=8", ref).decode().strip()
    if core_info.get("sha") not in (ref, expected_sha):
        raise VerificationError(f"Core SHA mismatch: package={core_info.get('sha')!r} release={expected_sha!r}")
    compare_source_bytes(files, ref)
    variant_version.parse(base_version)
    doc = profile_for(ref, profile)
    version = base_version + doc.get("version_suffix", {}).get(variant, "")
    if core_info.get("version") != version:
        raise VerificationError(f"Core version mismatch: package={core_info.get('version')!r} expected={version!r}")
    if core_info.get("profile_id") != profile:
        raise VerificationError(f"Core profile mismatch: package={core_info.get('profile_id')!r} expected={profile!r}")

    if core_info.get("core_update_channel") != doc["core"]["ota_channel"]:
        raise VerificationError("Core update channel mismatch")
    if core_info.get("seed") != doc["core_seed"]:
        raise VerificationError("Core profile seed mismatch")
    if path.suffix.lower() == ".exe":
        identity = doc["windows"][variant]
        desktop = json.loads(files["resources/build-info.json"])
        embedded_variant = desktop.get("variant", {})
        expected_identity = {
            "productName": identity["product_name"], "appId": identity["app_id"],
            "dataDir": identity["data_dir"], "port": identity["port"],
            "protocol": identity["url_scheme"], "otaChannel": identity["ota_channel"], "nsisGuid": identity["nsis_guid"],
        }
        for key, encoded in (("engine_autosetup", "engineAutosetup"), ("relay_auto", "relayAuto"), ("public_update", "publicUpdate")):
            if key in identity:
                expected_identity[encoded] = identity[key]
        locale = "en" if variant == "en" else "zh"
        if embedded_variant != expected_identity or desktop.get("locale") != locale:
            raise VerificationError("Windows variant identity mismatch")
        if desktop.get("defaults") != doc["defaults"]:
            raise VerificationError("Windows profile defaults mismatch")
        if desktop.get("version") != version:
            raise VerificationError(f"Windows display version mismatch: {desktop.get('version')!r} expected={version!r}")
        package = json.loads(files["package.json"])
        if package.get("version") != variant_version.semver3(version):
            raise VerificationError("Electron package version mismatch")
        if package.get("productName") != identity["product_name"] or package.get("name") != f"{identity['exe_name'].lower()}-windows":
            raise VerificationError("Windows package identity mismatch")
    else:
        identity = doc["mac"][variant]
        plist = plistlib.loads(files["__desktop_metadata__"])
        expected_plist = {
            "CFBundleIdentifier": identity["bundle_id"], "CFBundleDisplayName": identity["app_name"],
            "PamSoloHome": identity["data_dir"], "PamSoloPort": str(identity["port"]),
            "PamOtaChannel": identity["ota_channel"], "PamVariant": variant, "PamLocale": identity["locale"],
            "PamSoloLabel": identity["launchd_label"], "PamSupportDir": identity["support_dir"],
            "CFBundleShortVersionString": version,
        }
        for key, expected_value in expected_plist.items():
            if plist.get(key) != expected_value:
                raise VerificationError(f"macOS {key} mismatch: {plist.get(key)!r} expected={expected_value!r}")
        if [s for entry in plist["CFBundleURLTypes"] for s in entry["CFBundleURLSchemes"]] != [identity["url_scheme"]]:
            raise VerificationError("macOS URL scheme mismatch")
        if plist.get("PamPermDefaults") != doc["defaults"]["permissions"]["mac"] or plist.get("PamSourceDefaults") != doc["defaults"]["sources"]:
            raise VerificationError("macOS profile defaults mismatch")
    if core_info.get("url_scheme", "familiar") != identity["url_scheme"]:
        raise VerificationError("Core URL scheme mismatch")
    return f"PASS {path.name}: {profile}/{variant} {version}, sources match {expected_sha}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--ref", required=True, help="release commit or tag")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--base-version", required=True, help="daily release base version")
    parser.add_argument("--variant", required=True)
    args = parser.parse_args()
    try:
        if not args.artifact.is_file() and not args.artifact.is_dir():
            raise VerificationError(f"Artifact not found: {args.artifact}")
        print(verify(args.artifact, args.ref, args.profile, args.base_version, args.variant))
        return 0
    except (VerificationError, KeyError, ValueError, OSError, struct.error, zipfile.BadZipFile, plistlib.InvalidFileException) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
