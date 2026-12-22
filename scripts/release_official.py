#!/usr/bin/env python3
# 整理正式版产物并幂等上传 Gitee，不部署 OTA 服务。
# 用法：python3 scripts/release_official.py --version V --ref SHA --artifacts DIR [--prepare|--apply]
#       [--prerelease|--release] [--token-file FILE]
# 默认 dry-run（只打印，不写文件、不联网）；--prepare 生成本地清单；--apply 才读凭证并上传。
# Release 默认标 prerelease（与 ser.1 一致），要转正必须显式 --release。
# 需要：Python 3.11+、git、curl；复核 Windows 桌面包另需 7z；完整签名产物；仅 --apply 读取凭证和访问 Gitee。
# 上传回执写固定目录（$PAM_STATE_DIR，缺省 ~/.pam/release-state/），不随产物目录重建而丢。
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import verify_desktop_artifact
except ImportError:  # 从 scripts/ 之外的目录导入本模块时，补上同目录以便复用离线验证器。
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import verify_desktop_artifact

ROOT = Path(__file__).resolve().parents[1]
PART_SIZE = 90 * 1024 * 1024
# Gitee 单个附件上限 100 MB。非 exe 附件不分卷，超限时 curl --fail 只会失败；
# 这里留出余量提前报错，否则「可重跑」的提示会指向一个必然再次失败的路径。
MAX_ATTACHMENT = 96 * 1024 * 1024
PAGE_SIZE = 100
MAX_PAGES = 200
STATE_VERSION = 1
DEFAULT_REPO = "yoligehude/familiar123"
# 版本表（[version_base] / [version_suffix]）按语言键写，Android 的 cn / global 变体跟随 zh / en。
VERSION_KEY = {"cn": "zh", "global": "en"}
# 已经发出 ser.1 的基础版本：这些线上只允许 ser.2 及以后；新基础版本（如 0.4.0.9）从 ser.1 起。
PUBLISHED_SER1_BASES = {"0.4.0.5"}
# 正式版清单独立命名，与日常线 build/ota/ota-manifest.json 区分，不会被日常发版整份覆盖。
OFFICIAL_MANIFEST_NAME = "ota-manifest-official.json"


def git(*args: str) -> str:
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True, encoding="utf-8").strip()


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(version: str, profiles: dict) -> dict[str, dict]:
    """每个 OTA 键对应的产物文件名、平台与配置档变体（变体用于复核包内身份与 build）。"""
    result = {}
    for profile, lang, android, installer in (
        ("official-cn", "zh", "cn", "FamiliarOfficial"),
        ("official-global", "en", "global", "FamiliarOfficialGlobal"),
    ):
        doc = profiles[profile]
        for platform, channel, filename, variant in (
            ("android", doc["android"][android]["ota_channel"], f"android-{profile}-{version}.apk", android),
            ("macos", doc["mac"][lang]["ota_channel"], f"Familiar-official-{lang}-{version}.app.zip", lang),
            ("windows", doc["windows"][lang]["ota_channel"], f"{installer}-Setup-{lang}-{version}.exe", lang),
            ("core", doc["core"]["ota_channel"], f"core-{profile}-{version}.zip", None),
        ):
            if not channel.startswith("official-"):
                raise ValueError(f"拒绝非正式更新渠道：{platform}/{channel}")
            key = f"{platform}-{channel}"
            if key in result:
                raise ValueError(f"重复更新渠道：{key}")
            result[key] = {"file": filename, "platform": platform, "profile": profile, "variant": variant}
    return result


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("字节", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{size} 字节" if unit == "字节" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def check_attachment_sizes(paths: list[Path]) -> None:
    """非 exe 附件不分卷：上传前就按 Gitee 上限拦下，并指出是哪个文件多大。"""
    oversized = [(path.name, path.stat().st_size) for path in paths
                 if path.suffix != ".exe" and path.stat().st_size > MAX_ATTACHMENT]
    if oversized:
        detail = "、".join(f"{name} {human_size(size)}" for name, size in oversized)
        raise ValueError(f"非 exe 附件超过上限 {human_size(MAX_ATTACHMENT)}（不分卷）：{detail}")


def verify_desktop(path: Path, *, ref: str, profile: str, base_version: str, variant: str) -> str:
    """复用离线验证器：SHA、源码字节、配置档、渠道、seed、桌面包身份；失败抛 VerificationError。"""
    return verify_desktop_artifact.verify(path, ref, profile, base_version, variant)


def packaged_build(path: Path, platform: str) -> int:
    """读包内构建号：Windows 是 resources/build-info.json 的 build，macOS 是 Info.plist 的 CFBundleVersion。"""
    label = "Info.plist CFBundleVersion" if platform == "macos" else "resources/build-info.json build"
    try:
        files = verify_desktop_artifact.artifact_files(path)
        if platform == "macos":
            value = plistlib.loads(files["__desktop_metadata__"]).get("CFBundleVersion")
        else:
            value = json.loads(files["resources/build-info.json"]).get("build")
    except (KeyError, ValueError, plistlib.InvalidFileException,
            verify_desktop_artifact.VerificationError) as exc:
        raise ValueError(f"读不出包内 build：{path.name}（{label}；{exc}）") from None
    try:
        return int(str(value))
    except ValueError:
        raise ValueError(f"包内 {label} 不是整数：{path.name}（{value!r}）") from None


def check_desktop_packages(*, sha: str, build: int, profiles: dict,
                           entries: dict[str, dict], artifacts: Path) -> None:
    """桌面包逐个过离线验证器，并要求包内 build 等于清单 build；不通过就不生成清单。"""
    for key, entry in entries.items():
        if entry["platform"] not in ("windows", "macos"):
            continue
        path = artifacts / entry["file"]
        base_version = profiles[entry["profile"]]["version_base"][entry["variant"]]
        try:
            message = verify_desktop(path, ref=sha, profile=entry["profile"],
                                     base_version=base_version, variant=entry["variant"])
        except verify_desktop_artifact.VerificationError as exc:
            raise ValueError(f"{key} 桌面产物校验未通过：{path.name}：{exc}；不生成清单") from None
        print(message)
        actual = packaged_build(path, entry["platform"])
        if actual != build:
            raise ValueError(f"{key} 包内 build 为 {actual}，与清单 build {build} 不一致；不生成清单")


def prepare(args) -> tuple[str, list[Path]]:
    match = re.fullmatch(r"(\d+\.\d+\.\d+(?:\.\d+)?)-ser\.(\d+)", args.version)
    if not match:
        raise ValueError("正式版版本号须为 x.y.z[.n]-ser.N")
    if int(match[2]) < 1 or (match[1] in PUBLISHED_SER1_BASES and int(match[2]) < 2):
        raise ValueError(f"{match[1]} 已发过 ser.1：只允许 -ser.2 及后续正式修订；禁止覆盖 ser.1")
    sha = git("rev-parse", "--verify", f"{args.ref}^{{commit}}")
    profiles, profile_hashes = {}, {}
    for name in ("official-cn", "official-global"):
        source = git("show", f"{sha}:profiles/{name}.toml")
        profiles[name] = tomllib.loads(source)
        profile_hashes[name] = git("rev-parse", f"{sha}:profiles/{name}.toml")
        tables = profiles[name]
        # Android 变体名（cn / global）在版本表里按语言键（zh / en）取，与 android/app/build.gradle.kts 一致。
        for variant in ("zh", "cn") if name == "official-cn" else ("en", "global"):
            key = VERSION_KEY.get(variant, variant)
            actual = tables["version_base"].get(key, "") + tables["version_suffix"].get(key, "")
            if actual != args.version:
                raise ValueError(f"{name}/{variant} 在指定提交的版本为 {actual or '空'}，不是 {args.version}")
    build = (int(git("show", "-s", "--format=%ct", sha)) - 1767225600) // 60
    if build <= 471700:
        raise ValueError("新构建号必须高于 ser.1 的 471700")
    entries = inventory(args.version, profiles)
    web = [f"web-official-{lang}-{args.version}.tar.gz" for lang in ("zh", "en")]
    paths = [args.artifacts / entry["file"] for entry in entries.values()]
    paths += [args.artifacts / name for name in web]
    missing = [p.name for p in paths if not p.is_file() or p.stat().st_size == 0]
    if missing:
        raise ValueError("缺少非空产物：" + ", ".join(missing))
    check_attachment_sizes(paths)
    check_desktop_packages(sha=sha, build=build, profiles=profiles,
                           entries=entries, artifacts=args.artifacts)
    manifest = {
        key: {"version": args.version, "build": build, "file": entry["file"],
              "sha256": digest(args.artifacts / entry["file"]),
              "size": (args.artifacts / entry["file"]).stat().st_size,
              "notes": args.notes}
        for key, entry in entries.items()
    }
    info = {"version": args.version, "sha": sha, "build": build,
            "profile_git_blobs": profile_hashes, "ota_channels": sorted(manifest)}
    print(json.dumps(info, ensure_ascii=False, indent=2))
    if not (args.prepare or args.apply):
        print("DRY RUN：未写文件、未连接 Gitee。--prepare 生成本地清单；--apply 上传。")
        return sha, []
    metadata = {
        OFFICIAL_MANIFEST_NAME: json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        "release-info.json": json.dumps(info, ensure_ascii=False, indent=2) + "\n",
        "SHA256SUMS": "".join(f"{digest(p)}  {p.name}\n" for p in paths),
        "README-安装说明.md": f"# Familiar 正式版 {args.version}\n\n{args.notes}\n\n"
            f"源码：`{sha}`；构建号：`{build}`。正式版独立安装与更新，保留已有数据。\n\n"
            "Windows 完整 EXE 用于 OTA；Gitee 两个分卷须先按 aa、ab 顺序拼接回同名 EXE。"
            "macOS/Linux 用 `cat <文件>.part-aa <文件>.part-ab > <文件>`；"
            "Windows 用 `copy /b <文件>.part-aa+<文件>.part-ab <文件>`。"
            "拼好后按 SHA256SUMS 校验；静默安装使用 `/S /D=<原安装目录>`。\n\n"
            "Mac ZIP 解压后覆盖对应正式版 App；Android APK 覆盖同语言正式版。"
            "Core 的 cn/global 归档必须与已有发行档一致。Web tar.gz 为对应语言静态资源。\n",
    }
    uploads = []
    for path in paths:
        if path.suffix != ".exe":
            uploads.append(path)
            continue
        with path.open("rb") as stream:
            for index in range((path.stat().st_size + PART_SIZE - 1) // PART_SIZE):
                suffix = chr(97 + index // 26) + chr(97 + index % 26)
                part = path.with_name(path.name + ".part-" + suffix)
                part.write_bytes(stream.read(PART_SIZE))
                uploads.append(part)
    for name, content in metadata.items():
        path = args.artifacts / name
        path.write_text(content, encoding="utf-8")
        uploads.append(path)
    return sha, uploads


class Gitee:
    def __init__(self, repo: str, token_file: Path):
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ValueError("仓库应为 owner/repo")
        self.repo = repo
        self.base = f"https://gitee.com/api/v5/repos/{repo}"
        self.token = token_file.read_text(encoding="utf-8").strip()
        if not self.token or any(c in self.token for c in "\r\n"):
            raise ValueError("凭证文件为空或包含换行")

    def api(self, path: str, body=None, method: str | None = None):
        data = {"access_token": self.token, **(body or {})}
        encoded = urllib.parse.urlencode(data).encode()
        url = self.base + path
        separator = "&" if "?" in url else "?"
        if method is None:
            target = url + (separator + encoded.decode() if body is None else "")
            req = urllib.request.Request(target, data=None if body is None else encoded)
        else:
            # Gitee v5 的更新用 form 体 + method=PATCH（见 update_release）。
            req = urllib.request.Request(url + separator + encoded.decode(), method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and body is None:
                return None
            raise ValueError(f"Gitee 请求失败：HTTP {exc.code}") from None
        except urllib.error.URLError:
            raise ValueError("Gitee 连接失败（未输出含凭证的请求地址）") from None

    def upload(self, release_id: int, path: Path):
        # curl 从 stdin 配置读取凭证；命令行与错误输出都不包含 token。
        quote = lambda value: json.dumps(str(value), ensure_ascii=False)
        config = f'url = {quote(self.base + f"/releases/{release_id}/attach_files")}\n'
        config += f'form-string = {quote("access_token=" + self.token)}\n'
        config += f'form = {quote("file=@" + str(path))}\n'
        proc = subprocess.run(["curl", "--silent", "--fail", "--max-time", "600", "--config", "-"],
                              input=config, text=True, encoding="utf-8", capture_output=True)
        if proc.returncode:
            raise ValueError(f"上传失败：{path.name}（curl {proc.returncode}）；可重跑")
        try:
            result = json.loads(proc.stdout)
        except json.JSONDecodeError:
            raise ValueError(f"上传返回非 JSON：{path.name}") from None
        if result.get("name") != path.name:
            raise ValueError(f"上传未确认：{path.name}")


def page_key(item) -> str:
    if isinstance(item, dict) and isinstance(item.get("name"), str):
        return item["name"]
    return json.dumps(item, sort_keys=True, ensure_ascii=False)


def paged(api, path: str, key=page_key) -> list[dict]:
    """逐页取全量列表：Gitee 默认每页 20 条，标签或附件多于 100 个时只读一页会误判「没有」而重复上传。

    某页没有带来新条目就停：有的接口会忽略 page 参数一直返回同一页，靠去重分辨，
    既不把已有条目漏判成缺失，也不会为同一页死循环。
    """
    items: list[dict] = []
    seen: set[str] = set()
    page = 1
    while True:
        if page > MAX_PAGES:
            raise ValueError(f"分页超过 {MAX_PAGES} 页：{path}")
        separator = "&" if "?" in path else "?"
        batch = api.api(f"{path}{separator}per_page={PAGE_SIZE}&page={page}")
        if not batch:
            return items
        if not isinstance(batch, list):
            raise ValueError(f"分页响应不是列表：{path}")
        fresh = 0
        for item in batch:
            identity = key(item)
            if identity in seen:
                continue
            seen.add(identity)
            items.append(item)
            fresh += 1
        if fresh == 0 or len(batch) < PAGE_SIZE:
            return items
        page += 1


def release_assets(api, release: dict) -> dict[str, dict]:
    """附件清单：按页取 attach_files 全量，再并入 Release 自带列表（自带列表可能被截断）。"""
    assets: dict[str, dict] = {}
    try:
        listed = paged(api, f"/releases/{release['id']}/attach_files")
    except ValueError as exc:
        # 不静默退回可能被截断的列表：那会让已上传的附件被当成不存在而重复上传。
        raise ValueError(f"读取附件列表失败：{exc}") from None
    for asset in listed:
        if isinstance(asset, dict) and isinstance(asset.get("name"), str):
            assets[asset["name"]] = asset
    for asset in release.get("assets") or []:
        if isinstance(asset, dict) and isinstance(asset.get("name"), str):
            assets.setdefault(asset["name"], asset)
    return assets


def asset_digest(asset: dict, token: str | None = None) -> str:
    """下载已有附件算 sha256。Gitee v5 的列表不给 sha256，回执丢了也不能靠 size 判定「已上传」。"""
    name = asset.get("name")
    url = asset.get("browser_download_url") or ""
    if not url.startswith("https://gitee.com/"):
        raise ValueError(f"附件地址不属于 Gitee：{name}；停止，未重复上传")
    if token:
        separator = "&" if "?" in url else "?"
        url = url + separator + urllib.parse.urlencode({"access_token": token})
    hasher = hashlib.sha256()
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=300) as response:
            for chunk in iter(lambda: response.read(1 << 20), b""):
                hasher.update(chunk)
    except (urllib.error.URLError, OSError, ValueError):
        raise ValueError(f"无法确认已有附件内容：{name}；停止，未重复上传") from None
    return hasher.hexdigest()


def state_file(repo: str, tag: str) -> Path:
    """回执放固定目录（$PAM_STATE_DIR，缺省 ~/.pam/release-state/），不随产物目录重建而丢。

    文件名带格式版本号（v1），以后改格式可以并存而不用猜旧文件含义。
    """
    root = os.environ.get("PAM_STATE_DIR") or str(Path.home() / ".pam" / "release-state")
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "__", repo)
    return Path(root) / f"gitee-upload-state-v{STATE_VERSION}-{slug}-{tag}.json"


def load_state(path: Path) -> dict:
    """回执读不出来时当作没有回执：宁可用远端 sha256 复核，也不凭 size 跳过。"""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"警告：回执不可读，按没有回执处理：{path}（{exc}）")
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: Path, payload: dict) -> None:
    """写临时文件 + 原子 rename：中断不会留下半个回执。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temp.open("w", encoding="utf-8") as stream:
        stream.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def status_text(prerelease: bool) -> str:
    return "prerelease（预发布）" if prerelease else "正式（非 prerelease）"


def as_bool(value, default: bool = True) -> bool:
    """Gitee 通常回布尔；也接受表单里那种 "true"/"false" 字符串。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no")
    if isinstance(value, int):
        return bool(value)
    return default


def publish(api, version: str, sha: str, uploads: list[Path], notes: str, *,
            prerelease: bool | None = None, repo: str = DEFAULT_REPO):
    """prerelease=None 表示「不表态」：新建按 prerelease（与 ser.1 一致），已有的沿用远端状态。"""
    tag = "v" + version
    release = api.api("/releases/tags/" + tag)
    tags = paged(api, "/tags")
    tagged = next((t for t in tags or [] if t.get("name") == tag), None)
    if tagged and tagged.get("commit", {}).get("sha") != sha:
        raise ValueError("远端 tag 已指向不同提交；不覆盖")
    if release and not tagged:
        raise ValueError("已有 Release 未能确认 tag 对应提交；停止")
    if not release:
        desired = True if prerelease is None else prerelease
        release = api.api("/releases", {"tag_name": tag, "target_commitish": sha,
            "name": f"Familiar 正式版 {version}", "body": notes,
            "prerelease": "true" if desired else "false"})
    else:
        remote = as_bool(release.get("prerelease"))
        if prerelease is None:
            print(f"已有 Release 状态：{status_text(remote)}（本次未指定，沿用）")
        elif remote == prerelease:
            print(f"已有 Release 状态：{status_text(remote)}，无需改动")
        else:
            # 只有显式 --prerelease/--release 才改已有 Release 的标记，避免重跑把转正悄悄改回去。
            api.api(f"/releases/{release['id']}",
                    {"prerelease": "true" if prerelease else "false"}, method="PATCH")
            release["prerelease"] = prerelease
            print(f"已把 Release 标记改为：{status_text(prerelease)}")
    status = status_text(as_bool(release.get("prerelease")))
    existing = release_assets(api, release)
    state_path = state_file(repo, tag)
    receipt = load_state(state_path)
    identity = {"release_id": release["id"], "sha": sha, "tag": tag}
    if any(receipt.get(k) != v for k, v in identity.items()):
        receipt = {**identity, "uploaded": {}}
    receipt.setdefault("uploaded", {})
    for path in uploads:
        local = digest(path)
        if path.name in existing:
            # 已有附件一律按 sha256 判定：有回执用回执的 sha，没有就下载回来现算。
            # 只比大小会把「同尺寸不同内容」当成已上传而跳过。
            previous = receipt["uploaded"].get(path.name)
            if previous is None:
                remote_sha = asset_digest(existing[path.name], getattr(api, "token", None))
            else:
                remote_sha = previous.get("sha256")
            if remote_sha != local:
                raise ValueError(f"已有附件与本地内容不同：{path.name}；不覆盖")
            receipt["uploaded"][path.name] = {"size": path.stat().st_size, "sha256": local}
            save_state(state_path, receipt)
            print("已存在，跳过：" + path.name)
        else:
            api.upload(release["id"], path)
            receipt["uploaded"][path.name] = {"size": path.stat().st_size, "sha256": local}
            save_state(state_path, receipt)
            print("已上传：" + path.name)
    final = api.api(f"/releases/{release['id']}")
    names = set(release_assets(api, final))
    missing = sorted({path.name for path in uploads} - names)
    if missing:
        raise ValueError("发布后附件清单不完整：" + ", ".join(missing) + "；可重跑")
    print(f"Gitee Release 附件齐备：{tag}（{status}；未部署 OTA）")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--notes", default="正式版修复更新")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--token-file", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--apply", action="store_true")
    state = parser.add_mutually_exclusive_group()
    # 缺省与 ser.1 一致：新建 Release 标 prerelease。转正必须显式 --release，
    # 已有 Release 也只在显式给开关时才改标记。
    state.add_argument("--prerelease", dest="prerelease", action="store_true",
                       help="Release 标记为 prerelease（新建时的默认）")
    state.add_argument("--release", dest="prerelease", action="store_false",
                       help="Release 标记为正式（非 prerelease）")
    parser.set_defaults(prerelease=None)
    args = parser.parse_args(argv)
    phase = ("未指定（新建为 prerelease，已有沿用远端状态）" if args.prerelease is None
             else status_text(args.prerelease))
    try:
        if args.apply and args.token_file is None:
            raise ValueError("--apply 必须指定 --token-file")
        if not args.apply:
            print(f"Gitee Release 状态：{phase}")
        sha, uploads = prepare(args)
        if args.apply:
            publish(Gitee(args.repo, args.token_file), args.version, sha, uploads, args.notes,
                    prerelease=args.prerelease, repo=args.repo)
    except (ValueError, OSError, subprocess.CalledProcessError,
            verify_desktop_artifact.VerificationError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
