# 各端 App 现在发布的最新版（devices.list 的 behind / latest_version 用，docs/design/ota-sync.md）：
#   发布方的服务器读 <数据目录>/dist/ota-manifest.json（ops/release_ota.sh 写，键为 <platform>-<channel>），同一平台各渠道取 build 最大的那条；
#   iPhone 标准版走 TestFlight、没有安装包，最新版另记在 dist/ios-testflight.json（ops/ios_testflight_publish.sh 在 TestFlight 传成功后写）；
#   自己装的 Core 没有这份清单，用 selfupdate 转问公开站点时记下的那份（端上问过 /v1/app/manifest 才有），都没有就不比。
from __future__ import annotations

import json
from pathlib import Path

from . import selfupdate

MANIFEST = "ota-manifest.json"
IOS_TESTFLIGHT = "ios-testflight.json"  # {version, build, notes}；不进 ota-manifest.json（那份每次发版整份重写）
_memo: dict[str, tuple[tuple[int, int], object]] = {}


def _parse(raw: dict) -> dict[str, tuple[int, str]]:
    out: dict[str, tuple[int, str]] = {}
    for key, e in raw.items():
        if not isinstance(key, str) or "-" not in key or not isinstance(e, dict):
            continue
        try:
            build = int(e.get("build") or 0)
        except (TypeError, ValueError):
            continue
        plat = key.split("-", 1)[0]
        if build > 0 and build > out.get(plat, (0, ""))[0]:
            out[plat] = (build, str(e.get("version") or "").split("+")[0])
    return out


def _read(f: Path) -> object | None:
    """读 JSON，按 (大小, mtime) 记住，换版即重读；文件不在返回 None，坏了返回 {}。"""
    try:
        st = f.stat()
    except OSError:
        return None
    sig = (st.st_size, st.st_mtime_ns)
    hit = _memo.get(str(f))
    if hit and hit[0] == sig:
        return hit[1]
    try:
        raw = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw = {}
    _memo[str(f)] = (sig, raw)
    return raw


def ios_testflight(data_dir: Path | str) -> dict | None:
    """TestFlight 上标准版的最新版 {version, build, notes}；没记过或不对为 None。"""
    raw = _read(Path(data_dir) / "dist" / IOS_TESTFLIGHT)
    if not isinstance(raw, dict):
        return None
    try:
        build = int(raw.get("build") or 0)
    except (TypeError, ValueError):
        return None
    if build <= 0:
        return None
    return {"version": str(raw.get("version") or ""), "build": build, "notes": str(raw.get("notes") or "")}


def latest(data_dir: Path | str) -> dict[str, tuple[int, str]]:
    """{platform: (build, version)}"""
    raw = _read(Path(data_dir) / "dist" / MANIFEST)
    if raw is None:
        got: dict[str, tuple[int, str]] = {}
        for (plat, _ch), (_t, pub) in list(selfupdate._cache.items()):
            if pub and int(pub.get("build") or 0) > got.get(plat, (0, ""))[0]:
                got[plat] = (int(pub["build"]), str(pub.get("version") or "").split("+")[0])
    else:
        got = _parse(raw) if isinstance(raw, dict) else {}
    if tf := ios_testflight(data_dir):
        got = {**got, "ios": (tf["build"], tf["version"].split("+")[0])}
    return got


def behind(build: str | int | None, platform: str, table: dict[str, tuple[int, str]]) -> tuple[bool | None, str | None]:
    """(这台是不是没跟上, 最新版的版本号)。不知道最新版、端没报 build 或 build 不是数字时 (None, None)。"""
    want = table.get(platform)
    try:
        have = int(str(build))
    except (TypeError, ValueError):
        return None, None
    if not want or have <= 0:
        return None, None
    return (True, want[1] or None) if have < want[0] else (False, None)
