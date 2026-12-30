# 安装包与本机入口的 HTTP 面：安装脚本、桌面壳入口、本机命令行入口、OTA 清单与安装包、iPhone 操控版清单、MCP 推荐清单、识别模型与磁盘镜像下载。
# 安装包与清单不鉴权（包里没有令牌或密钥，公网也要能直接下载安装）。用法：add_routes(router, app)（gateway.make_app 里调用）。
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import plistlib
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from aiohttp import web

from ..base import respath
from ..identity import trust
from ..identity.auth import AuthError
from .http_common import auth_error, err, json_body, send_ranged

if TYPE_CHECKING:
    from ..app import App

# GET /v1/app/android.apk 返回 <PAM_HOME>/dist/ 下第一个存在的：OTA 发的中文版，没有再给旧发版脚本另存的那份
APK_NAMES = ("android-cn.apk", "app-cn-debug.apk")
OTA_MANIFEST = "ota-manifest.json"  # ops/release_ota.sh 随包生成：{"android-cn": {version, build, file, sha256, size, notes}, ...}
# 正式版的清单单独一份（scripts/release_official.py 生成），见 ota_manifest_entry 里的合并说明。
# 正式档的键是 <platform>-<profile 里配的 ota_channel>，渠道名一定以 official- 开头（release_official.py 强制），所以形如
# android-official-cn / android-official-global / macos-official-zh / macos-official-en / windows-official-zh /
# windows-official-en / core-official-cn / core-official-global；日常档仍是 android-cn / macos-zh / windows-zh / core-src 这些。
OTA_MANIFEST_OFFICIAL = "ota-manifest-official.json"
# GET /v1/app/{file} 只放行 dist/ 下的安装包（Windows 是 NSIS .exe，iPhone 操控版是 .ipa，Linux 是 .deb / .AppImage）
OTA_FILE_RE = re.compile(r"^[A-Za-z0-9._-]+\.(apk|zip|exe|ipa|deb|AppImage)$")
# 清单里的包地址也可以是**绝对 https 直链**（NEW-08：R2 公网域名，端上直接从那边下，不经这台机器 / 隧道回源）。
# 校验和相对地址一样，只多了 https：内容寻址的路径（/v1/app/i/<sha256 前 16 位>/<file>）+ 合法扩展名，
# 地址里的那 16 位必须是清单 sha256 的前 16 位——换包就换地址，旧地址不会把别的内容发出去。
OTA_URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~-]+)*"
                        r"/v1/app/i/(?P<digest_prefix>[0-9a-f]{16})/(?P<name>[A-Za-z0-9._-]+\.(?:apk|zip|exe|ipa|deb|AppImage))$")
# iPhone 操控版（侧载）的清单：ops/ios_control_publish.sh 写进 dist/，{version, build, file, sha256, size, notes}；
# 不在 ota-manifest.json 里，那份每次发版整份重写。标准版走 TestFlight，没有安装包，加入方式见 policies/update.toml [ios]。
IOS_CONTROL_MANIFEST = "ios-control.json"
OTA_CTYPE = {"apk": "application/vnd.android.package-archive", "exe": "application/vnd.microsoft.portable-executable",
             "ipa": "application/octet-stream", "deb": "application/vnd.debian.binary-package", "AppImage": "application/octet-stream"}
# GET /v1/app/i/<sha256 前 16 位>/<file>：内容寻址的安装包地址，manifest 只在 dist 里的文件真是这个 sha256 时给出。
# 地址和内容一一对应，Cloudflare 和浏览器可以长期缓存（不再每次经隧道回源）；文件换了，旧地址回 404，不会把别的内容记在旧地址下。
OTA_SHA_LEN = 16
OTA_IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
_OTA_IMMUTABLE_PATH_RE = re.compile(
    r"^/v1/app/i/(?P<digest_prefix>[0-9a-f]{16})/(?P<name>[A-Za-z0-9._-]+\.(?:apk|zip|exe|ipa|deb|AppImage))$"
)
_MODELSCOPE_RAW_PREFIX_RE = re.compile(
    r"^https://(?:www\.)?modelscope\.cn/api/v1/datasets/(?!\.\.?(?:/|$))[\w.-]+/(?!\.\.?(?:/|$))[\w.-]+/repo\?"
)
_MODELSCOPE_MIRROR_PATH_RE = re.compile(
    r"^/api/v1/datasets/(?!\.\.?(?:/|$))[\w.-]+/(?!\.\.?(?:/|$))[\w.-]+/repo$"
)
_CN_FILE_ALIASES: dict[str, tuple[str, ...]] = {
    "android-cn.apk": ("android-cn.apk", "familiar-android.apk"),
    "macos-zh.zip": ("macos-zh.zip", "familiar-mac.zip"),
    "windows-zh.exe": ("windows-zh.exe", "familiar-windows-zh.exe"),
}
_ota_sha: dict[tuple[int, int, int, int], str] = {}


def ota_modelscope_url(raw: Any, expected_name: str) -> str:
    """严格校验魔搭数据集 API HTTPS 直链（与 Worker / Windows 同口径）：
    只收 https://(www.)modelscope.cn/api/v1/datasets/<owner>/<repo>/repo?...FilePath=<...>/<expected_name>，
    拒收显式端口（含 :443）、userinfo、#fragment、/file/master/、auth_key、重复 FilePath、路径穿越、非 ASCII 与反斜杠。"""
    if (not isinstance(raw, str) or not raw
            or not all(0x21 <= ord(ch) <= 0x7e for ch in raw)
            or "\\" in raw or "/file/master/" in raw
            or not _MODELSCOPE_RAW_PREFIX_RE.match(raw)):
        return ""
    if not expected_name or not OTA_FILE_RE.match(expected_name):
        return ""
    try:
        p = urlsplit(raw)
        _ = p.port
    except ValueError:
        return ""
    if p.scheme != "https" or not p.hostname or p.username is not None or p.password is not None or p.fragment:
        return ""
    if ":" in p.netloc or p.hostname.lower() not in ("www.modelscope.cn", "modelscope.cn"):
        return ""
    if not _MODELSCOPE_MIRROR_PATH_RE.fullmatch(p.path):
        return ""
    qs = parse_qs(p.query, keep_blank_values=True)
    if any(k.lower() == "auth_key" for k in qs):
        return ""
    fps = qs.get("FilePath") or []
    if len(fps) != 1:
        return ""
    fp = fps[0]
    if not fp or ".." in fp or "\\" in fp:
        return ""
    allowed = _CN_FILE_ALIASES.get(expected_name, (expected_name,))
    return raw if fp.rsplit("/", 1)[-1] in allowed else ""


def ota_mirror_url(raw_mirror: Any, url: str, sha: str) -> str:
    """校验 manifest 里的国内镜像 mirror（端上仍强制校验 64 位 sha256）：
    1) 旧式内容寻址镜像：http(s)://<host[:port]>/v1/app/i/<sha16>/<name>（精确匹配 url）；
    2) HTTPS 内容寻址 302 镜像：https://<host[:port]>/v1/app/cn/<sha16>/<name>（兼容 v0.6.3–v0.6.4.3 Windows 端）；
    3) 魔搭数据集 API HTTPS 直链（ota_modelscope_url，要求 FilePath 文件名精确等于 <name>）。
    畸形地址（非法端口 / 坏 IPv6 等）一律返回空串，绝不抛 ValueError 影响主清单。"""
    if (not isinstance(raw_mirror, str) or not raw_mirror
            or not all(0x21 <= ord(ch) <= 0x7e for ch in raw_mirror)
            or "\\" in raw_mirror):
        return ""
    sha_l = (sha or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha_l):
        return ""
    try:
        url_path = urlsplit(url).path if "://" in url else url
    except ValueError:
        return ""
    um = _OTA_IMMUTABLE_PATH_RE.fullmatch(url_path)
    if not um or not sha_l.startswith(um["digest_prefix"]):
        return ""
    name = um["name"]
    # 1) 旧式精确内容寻址镜像（含原 http://<IP>:<port>/v1/app/i/<sha16>/<name>）
    if url.startswith("/") and re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]+", raw_mirror.removesuffix(url)) and raw_mirror.endswith(url):
        try:
            _ = urlsplit(raw_mirror).port
            return raw_mirror
        except ValueError:
            return ""
    try:
        p = urlsplit(raw_mirror)
        _ = p.port
    except ValueError:
        return ""
    if p.scheme != "https" or not p.hostname or p.username is not None or p.password is not None or p.fragment:
        return ""
    # 2) HTTPS 内容寻址 302 跳转镜像（/v1/app/cn/<sha16>/<name>）
    if not p.query and p.path == f"/v1/app/cn/{sha_l[:OTA_SHA_LEN]}/{name}":
        return raw_mirror
    # 3) 魔搭数据集 API HTTPS 直链
    return ota_modelscope_url(raw_mirror, name)


def manifest_int(v: Any) -> int:
    """清单里的 build / size：发版脚本写的，写坏了（非数字、空串、null）就当没有这一项（0），不让「检查更新」整个 500。"""
    try:
        return int(v or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def ota_sha256(fp: Any) -> str:
    """打开着的安装包的 sha256；按 (设备, inode, 大小, mtime) 记住，同一个文件只算一次。发版是先传临时名再 mv，换包即换 inode。"""
    st = os.fstat(fp.fileno())
    key = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    if (h := _ota_sha.get(key)) is None:
        d = hashlib.sha256()
        fp.seek(0)
        while chunk := fp.read(1 << 20):
            d.update(chunk)
        h = d.hexdigest()
        if len(_ota_sha) >= 64:
            _ota_sha.clear()
        _ota_sha[key] = h
    return h


def ota_sha256_of(path: Path) -> str:
    try:
        with path.open("rb") as fp:
            return ota_sha256(fp)
    except OSError:
        return ""


def ota_direct(url: str, sha: str) -> bool:
    """绝对 https 直链能不能原样给端上用：https、扩展名合法、地址里的内容前缀就是清单 sha256 的前 16 位。
    直链的包不在这台机器上（R2 公网域名），所以不查本地文件，只查地址与清单对得上——地址和内容一一对应，
    端上照样按整份 sha256 校验。"""
    m = OTA_URL_RE.match(url)
    return bool(m and re.fullmatch(r"[0-9a-f]{64}", sha) and sha.startswith(m["digest_prefix"]))


def _read_manifest(path: Path) -> dict:
    """一个清单文件：不是对象、坏了、没有都当空（一次坏清单不能让「检查更新」整个 500）。"""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # ValueError 含 JSONDecodeError
        return {}
    return doc if isinstance(doc, dict) else {}


def ota_manifest_entry(dist: Path, key: str) -> Any:
    """dist 下清单里 key 这一项：先主清单（ota-manifest.json），再用正式版清单（ota-manifest-official.json）按同名键覆盖。

    为什么正式版用独立清单：主清单由 ops/release_ota.sh 每次发版**整份重写**（只含日常档：android-cn / macos-zh /
    windows-zh / core-src …），正式版由 scripts/release_official.py 单独出包、单独上传，两套发版节奏互不相干。
    各写各的文件，日常发版就不会把正式档的条目冲掉，正式发版也不用去改日常那份。合并时「正式优先」：同一个键
    两边都有时以正式清单为准（正式清单只会写 official-* 的键，主清单里万一留了同名的旧值也不读）。
    正式清单不存在时只看主清单，行为与以前只有主清单时完全一样。
    """
    entry: Any = None
    for name in (OTA_MANIFEST, OTA_MANIFEST_OFFICIAL):
        doc = _read_manifest(dist / name)
        if key in doc:
            entry = doc[key]
    return entry


# GET /v1/app/asr-models/{name}：voice_input 的端上本机识别模型（docs/design/voice-input.md），<PAM_HOME>/dist/asr/ 下平铺的文件，
# 清单 <模型>.json 列出各文件的 size / sha256。Core 只托管文件，不加载、不识别，音频不经 Core。
ASR_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
# GET /v1/ddi/{build}/{file}：iPhone 操控版运行时下载的开发者磁盘镜像的备用源（ios/FamiliarControl/Link/LinkDiskImage.swift），
# <PAM_HOME>/dist/ddi/<build>/ 下的文件（ops/iphone/ddi_mirror.sh 下载核对后放上来）。内容按 build 钉死、App 按写死的 SHA-384 校验，可长期缓存。
DDI_BUILD_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")
DDI_CACHE = "public, max-age=31536000, immutable"


class ReleaseHttp:
    """安装包、OTA、本机入口的处理器。"""

    def __init__(self, app: "App"):
        self.app = app
        self.cfg = app.cfg  # 构造时存一份（App 里只赋值一次）

    async def h_desktop(self, req: web.Request) -> web.Response:
        # 无浏览器 Origin、无反代/Noise 隧道；只给本机 App 的原生睡眠通知使用。
        if not trust.allows(None, "this_machine", origin=trust.origin_of(req, self.app), page_ok=False):
            return err(403, "denied", "只允许本机 App 访问")
        try:
            body = await json_body(req)
            method = body.get("method")
            if method not in ("desktop.status", "desktop.configure", "desktop.sleep", "desktop.wake"):
                return err(400, "bad_request", "未知桌面操作")
            params = body.get("params") or {}
            if not isinstance(params, dict):
                return err(400, "bad_request", "params 必须是对象")
            return web.json_response(await self.app.hybrid.rpc(method, params, None))
        except AuthError as e:
            return auth_error(e)
        except Exception as e:
            from ..hybrid.remote import RemoteError
            if isinstance(e, RemoteError):
                return err(400, e.code, str(e))
            raise

    async def h_local_cli(self, req: web.Request) -> web.StreamResponse:
        """本机 pam 命令行：只收回环直连（不收隧道 / 反代 / 浏览器转来的），凭 core.json 里这次进程的口令。"""
        import hmac

        from .. import cli_local

        token = getattr(self.app, "local_token", "") or ""
        given = req.headers.get(cli_local.HEADER, "")
        if not trust.allows(None, "this_machine", origin=trust.origin_of(req, self.app), page_ok=False) or not token or not hmac.compare_digest(given, token):
            return err(403, "denied", "只允许本机命令行访问")
        try:
            body = await json_body(req)
        except AuthError as e:
            return auth_error(e)
        argv, secret = body.get("argv"), body.get("secret")
        if not isinstance(argv, list) or not all(isinstance(x, str) for x in argv) or (secret is not None and not isinstance(secret, str)):
            return err(400, "bad_request", "argv 必须是字符串数组")
        resp = web.StreamResponse(headers={"Content-Type": "application/x-ndjson; charset=utf-8", "Cache-Control": "no-cache"})
        await resp.prepare(req)
        frames = cli_local.run_in_core(self.app, argv, secret)
        try:
            async for f in frames:
                await resp.write((json.dumps(f, ensure_ascii=False) + "\n").encode())
        except (ConnectionError, RuntimeError):
            pass  # 终端那边断了（Ctrl-C）：生成器收尾时取消这条命令
        finally:
            await frames.aclose()
        return resp

    async def h_install_script(self, req: web.Request) -> web.Response:
        """GET /install：返回 core/scripts/install_core.sh 内容（text/plain）。
        用法：curl -fsSL familiar.yoliyoli.uk/install | bash -s -- --join J-xxxxxxxx"""
        root = respath.core_dir()  # core/
        try:
            script = (root / "scripts" / "install_core.sh").read_bytes()
        except OSError:
            return web.Response(text="install_core.sh not found", status=500)
        from ..conf import familiar_env

        from ..datalife import selfupdate

        profile, channel = selfupdate.core_update_identity()
        if not channel:
            return err(409, "update_channel_missing", selfupdate.core_update_off())
        pinned = req.headers.get("Accept") == "application/vnd.familiar.pinned-installer"
        if pinned:
            # 新版 npx @yoliyoli/familiar install：要「原样脚本字节 + 身份头」。字节一个都不能改——CLI 按 cli/data/install_core.sh.sha256
            # 校验（core/tests/test_install_script_pin.py 守着），注入过就对不上、拒绝运行。配置档和渠道放响应头，
            # 由 CLI 作为 --profile / --core-channel 交给脚本（core/scripts/install_core.sh 本来就认这两个参数，会按已有
            # Core 的身份核对）。开源档（profile=open）也照样带头，CLI 只在非 open 时加参数。
            return web.Response(body=script, content_type="text/plain", charset="utf-8",
                                headers={"Vary": "Accept", "Cache-Control": "no-store",
                                         "X-Familiar-Profile": profile, "X-Familiar-Core-Channel": channel})
        if profile != "open":
            script = script.replace(b'BOOTSTRAP_PROFILE=""', b"BOOTSTRAP_PROFILE=" + shlex.quote(profile).encode(), 1)
            script = script.replace(b'BOOTSTRAP_CORE_CHANNEL=""', b"BOOTSTRAP_CORE_CHANNEL=" + shlex.quote(channel).encode(), 1)
        # Publish only explicitly configured public download endpoints, never relay credentials.
        configured = familiar_env.read(self.cfg.data_dir)
        site = configured.get("PAM_SITE_URL", "").rstrip("/")
        bases = configured.get("PAM_DIST_URL") or (f"{site}/v1/app" if site else "")
        endpoints = bases.replace("${PAM_SITE_URL}", site).split()
        if endpoints and all(re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:/[A-Za-z0-9._~/-]*)?", value) for value in endpoints):
            script = script.replace(b'BOOTSTRAP_DIST_URL=""',
                                    b"BOOTSTRAP_DIST_URL=" + shlex.quote(" ".join(endpoints)).encode(), 1)
        return web.Response(body=script, content_type="text/plain", charset="utf-8",
                            headers={"Vary": "Accept", "Cache-Control": "no-store"})

    async def h_mcp_catalog(self, req: web.Request) -> web.Response:
        """GET /v1/mcp/catalog → {version, entries[]}：这台 Core 现在的 MCP 推荐清单（包内 + 同步来的，撤掉的带 retired）。清单里没有任何密钥和个人数据。"""
        from ..tools.mcp import mcp_catalog

        if not self.app.modules.enabled("connectors"):
            return err(404, "not_found", "没有这个页面")
        doc = await asyncio.to_thread(mcp_catalog.publish_doc, self.cfg.data_dir)
        return web.json_response(doc, headers={"Cache-Control": "public, max-age=300"})

    async def h_app_manifest(self, req: web.Request) -> web.Response:
        """GET /v1/app/manifest?platform=android|macos|windows&channel=cn|global|zh|en → {version, build, url, sha256, size, notes}。"""
        if (bad := self._dist_guard(req)) is not None:
            return bad
        if req.query.get("platform") == "ios":
            return await self._ios_manifest(req.query.get("channel", ""))
        key = f"{req.query.get('platform', '')}-{req.query.get('channel', '')}"
        dist = self.cfg.data_dir / "dist"
        entry = ota_manifest_entry(dist, key)  # 日常清单 + 正式清单合并，正式优先（见 ota_manifest_entry）
        if not isinstance(entry, dict) or not entry.get("file"):
            from ..datalife import selfupdate  # 自己装的 Core 没有清单：转去公开站点，包地址是那边的绝对地址

            # 这个安装压根没有更新服务（自编译 / open 档没有官方更新源、或更新检查被关了）：明说一句，
            # 端上别把「没有服务」当成「检查失败」（settings-structure §6.3）。保持 404：别的端照旧「问下一个地方」。
            if off := selfupdate.no_service_reason(self.app):
                return web.json_response({"error": {"code": "no_update_service", "reason": off,
                                                    "message": selfupdate.no_service_text(off)}},
                                         status=404, headers={"Cache-Control": "no-store"})
            # why_off 是「本机不转去公开站点」：发布方自己的服务器、开发目录都不转（否则会转回自己）
            pub = None if selfupdate.why_off(self.app) else await selfupdate.fetch(self.app, req.query.get("platform", ""), req.query.get("channel", ""))
            if not pub:
                return err(404, "not_found", f"没有 {key} 的安装包")
            body = {k: pub[k] for k in ("version", "build", "url", "sha256", "size", "notes")}
            if pub.get("mirror"):
                body["mirror"] = pub["mirror"]
            return web.json_response(body, headers={"Cache-Control": "no-cache"})
        raw, sha = str(entry["file"]), str(entry.get("sha256", "")).lower()
        url, mirror, addressed = ("" if "://" in raw else f"/v1/app/{raw}"), "", False
        if ota_direct(raw, sha):
            url, addressed = raw, True  # 绝对 https 直链（R2）：端上直接从那边下，不经这台机器
        elif OTA_FILE_RE.match(raw) and re.fullmatch(r"[0-9a-f]{64}", sha) \
                and await asyncio.to_thread(ota_sha256_of, dist / raw) == sha:
            url, addressed = f"/v1/app/i/{sha[:OTA_SHA_LEN]}/{raw}", True
        if not url:  # 写了绝对地址又对不上（不是 https / 前 16 位与 sha256 不符 / 扩展名不认）：不给这个地址
            return err(404, "not_found", f"{key} 的安装包地址不对：{raw}")
        if addressed:
            mirror = ota_mirror_url(entry.get("mirror"), url, sha)
        body = {"version": entry.get("version", ""), "build": manifest_int(entry.get("build")),
                "url": url, "sha256": entry.get("sha256", ""),
                "size": manifest_int(entry.get("size")), "notes": entry.get("notes", "")}
        if mirror:
            body["mirror"] = mirror
        return web.json_response(body, headers={"Cache-Control": "no-cache"})

    def _ios_control_entry(self) -> dict | None:
        """dist 里的操控版安装包真是清单上那个 sha256 时才给。"""
        d = self.cfg.data_dir / "dist"
        try:
            e = json.loads((d / IOS_CONTROL_MANIFEST).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(e, dict):
            return None
        name, sha = str(e.get("file", "")), str(e.get("sha256", "")).lower()
        if not (name.endswith(".ipa") and OTA_FILE_RE.match(name) and re.fullmatch(r"[0-9a-f]{64}", sha)):
            return None
        if ota_sha256_of(d / name) != sha:
            return None
        return {**e, "file": name, "sha256": sha}

    async def _ios_manifest(self, channel: str) -> web.Response:
        """platform=ios：channel=testflight 标准版（TestFlight，没有安装包）；channel=control 操控版（侧载 .ipa，按设备注册）。"""
        no_cache = {"Cache-Control": "no-cache"}
        if channel == "testflight":
            from ..base import design

            ios = design.policy("update").get("ios", {})
            link = ios.get("testflight_url", "") if isinstance(ios, dict) else ""
            link = link if isinstance(link, str) and link.startswith("https://testflight.apple.com/") else ""
            # TestFlight 上最新的那一版（ops/ios_testflight_publish.sh 在传成功后写）；没记过为 "" / 0
            from ..datalife import app_latest

            tf = app_latest.ios_testflight(self.cfg.data_dir) or {"version": "", "build": 0, "notes": ""}
            return web.json_response({"version": tf["version"], "build": tf["build"], "url": link, "install": "testflight",
                                      "invite_only": not link, "notes": tf["notes"]}, headers=no_cache)
        if channel == "control":
            e = await asyncio.to_thread(self._ios_control_entry)
            if not e:
                return err(404, "not_found", "没有 ios-control 的安装包")
            return web.json_response({"version": str(e.get("version", "")), "build": manifest_int(e.get("build")),
                                      "url": f"/v1/app/i/{e['sha256'][:OTA_SHA_LEN]}/{e['file']}", "sha256": e["sha256"],
                                      "size": manifest_int(e.get("size")), "notes": str(e.get("notes", "")),
                                      "install": "itms-services", "plist": "/v1/app/ios-control.plist"}, headers=no_cache)
        return err(404, "not_found", f"没有 ios-{channel} 的安装包")

    async def h_ios_control_plist(self, req: web.Request) -> web.Response:
        """iPhone 的「itms-services://?action=download-manifest&url=…」读的安装清单；包地址必须是 https 绝对地址，按来访的主机拼。"""
        e = await asyncio.to_thread(self._ios_control_entry)
        if not e:
            return err(404, "not_found", "没有 ios-control 的安装包")
        if not trust.host_ok(self.app, req.host or ""):  # 公网来的请求不过 admit 的 Host 白名单：这里自己卡，别把任意 Host 拼进安装清单
            # 码不叫 bad_host：那是网关 Host 白名单的 403（见 entry/http_status.py 与 tests/test_gateway_origin.py）。
            # 这里是「按这个 Host 拼不出可信的安装清单」——请求参数问题，400 + bad_request，同一个码全栈一个 status。
            return err(400, "bad_request", "这个地址不是这台 Familiar 的入口")
        proto = trust.origin_of(req, self.app).scheme
        ipa = f"{proto}://{req.host}/v1/app/i/{e['sha256'][:OTA_SHA_LEN]}/{e['file']}"
        body = plistlib.dumps({"items": [{
            "assets": [{"kind": "software-package", "url": ipa}],
            "metadata": {"bundle-identifier": "dev.yoli.pam.ios.control", "bundle-version": str(e.get("version", "")),
                         "kind": "software", "title": "Familiar 操控"},
        }]})
        return web.Response(body=body, content_type="application/xml", headers={"Cache-Control": "no-store"})

    async def h_app_file(self, req: web.Request) -> web.StreamResponse:
        if (bad := self._dist_guard(req)) is not None:
            return bad
        name = req.match_info["file"]
        f = self.cfg.data_dir / "dist" / name
        if not OTA_FILE_RE.match(name) or not f.is_file():
            return err(404, "not_found", f"没有安装包 {name}")
        ctype = OTA_CTYPE.get(name.rsplit(".", 1)[-1], "application/zip")
        # 文件名每版不变（android-cn.apk 等）：不让 Cloudflare / 浏览器缓存，换版后不会拿到上一版
        return web.FileResponse(f, headers={"Content-Type": ctype, "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    async def h_app_cn_redirect(self, req: web.Request) -> web.Response:
        """GET /v1/app/cn/<sha16>/<file>：同主机走 Noise 隧道或直连 Core 时，核对清单 sha16 与文件名一致后 302 跳魔搭。"""
        if (bad := self._dist_guard(req)) is not None:
            return bad
        want, name = req.match_info["sha"], req.match_info["file"]
        no_store = {"Cache-Control": "no-store"}
        if not re.fullmatch(rf"[0-9a-f]{{{OTA_SHA_LEN}}}", want) or not OTA_FILE_RE.match(name):
            return web.Response(status=404, text="not found", headers=no_store)
        dist = self.cfg.data_dir / "dist"
        merged: dict[str, Any] = {}
        for mname in (OTA_MANIFEST, OTA_MANIFEST_OFFICIAL):
            merged.update(_read_manifest(dist / mname))
        for entry in merged.values():
            if not isinstance(entry, dict):
                continue
            raw, sha = str(entry.get("file", "")), str(entry.get("sha256", "")).lower()
            if not re.fullmatch(r"[0-9a-f]{64}", sha) or not sha.startswith(want):
                continue
            try:
                fname = urlsplit(raw).path.rsplit("/", 1)[-1] if "://" in raw else raw
            except ValueError:
                continue
            if fname != name:
                continue
            if not (ota_direct(raw, sha) or (OTA_FILE_RE.match(raw) and await asyncio.to_thread(ota_sha256_of, dist / raw) == sha)):
                continue
            target = ota_modelscope_url(entry.get("cn_url"), name) or ota_modelscope_url(entry.get("mirror"), name)
            if target:
                return web.Response(status=302, headers={
                    "Location": target,
                    "Cache-Control": "no-store",
                    "Referrer-Policy": "no-referrer",
                    "X-Content-Type-Options": "nosniff",
                })
        return web.Response(status=404, text="not found", headers=no_store)

    async def h_app_file_immutable(self, req: web.Request) -> web.StreamResponse:
        """GET /v1/app/i/<sha16>/<file>：dist 里这个文件的 sha256 以 sha16 开头才给，长期缓存；对不上（已换版）回 404 且不许缓存。
        校验和发送用同一个打开的文件，校验过后被替换也只会发校验过的那份。"""
        if (bad := self._dist_guard(req)) is not None:
            return bad
        want, name = req.match_info["sha"], req.match_info["file"]
        f = self.cfg.data_dir / "dist" / name
        fp = None
        if re.fullmatch(rf"[0-9a-f]{{{OTA_SHA_LEN}}}", want) and OTA_FILE_RE.match(name):
            try:
                fp = await asyncio.to_thread(f.open, "rb")
            except OSError:
                fp = None
        if fp is None or not (sha := await asyncio.to_thread(ota_sha256, fp)).startswith(want):
            if fp is not None:
                fp.close()
            return web.json_response({"error": {"code": "not_found", "message": f"没有这一版安装包 {name}，请重新读 /v1/app/manifest"}},
                                     status=404, headers={"Cache-Control": "no-store"})
        ctype = OTA_CTYPE.get(name.rsplit(".", 1)[-1], "application/zip")
        headers = {"Content-Type": ctype, "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": OTA_IMMUTABLE_CACHE, "ETag": f'"{sha}"'}
        size = os.fstat(fp.fileno()).st_size
        if req.headers.get("If-None-Match") == f'"{sha}"':
            fp.close()
            return web.Response(status=304, headers={"Cache-Control": OTA_IMMUTABLE_CACHE, "ETag": f'"{sha}"'})

        def open_at(a: int) -> Any:
            fp.seek(a)
            return fp

        try:
            return await send_ranged(req, headers, size, open_at)
        finally:
            if not fp.closed:
                fp.close()

    async def h_asr_model(self, req: web.Request) -> web.StreamResponse:
        """<PAM_HOME>/dist/asr/<name>：清单（.json）或模型文件；不鉴权（同 _dist_guard，开源模型、不含用户数据），FileResponse 自带 Range。"""
        if (bad := self._dist_guard(req)) is not None:
            return bad
        name = req.match_info["name"]
        f = self.cfg.data_dir / "dist" / "asr" / name
        if not ASR_FILE_RE.match(name) or not f.is_file():
            return err(404, "not_found", f"没有识别模型文件 {name}")
        ctype = "application/json" if name.endswith(".json") else "application/octet-stream"
        return web.FileResponse(f, headers={"Content-Type": ctype, "Cache-Control": "no-cache"})

    async def h_ddi_file(self, req: web.Request) -> web.StreamResponse:
        """<PAM_HOME>/dist/ddi/<build>/<file>：只读这一层；不鉴权（同 _dist_guard，Apple 公开的镜像、不含用户数据），FileResponse 自带 Range。"""
        if (bad := self._dist_guard(req)) is not None:
            return bad
        build, name = req.match_info["build"], req.match_info["file"]
        root = (self.cfg.data_dir / "dist" / "ddi" / build).resolve() if DDI_BUILD_RE.match(build) else None
        f = (root / name).resolve() if root is not None and ASR_FILE_RE.match(name) else None
        if f is None or f.parent != root or not f.is_file():
            return err(404, "not_found", f"没有镜像文件 {build}/{name}")
        return web.FileResponse(f, headers={"Content-Type": "application/octet-stream", "Cache-Control": DDI_CACHE})

    async def h_android_apk(self, req: web.Request) -> web.StreamResponse:
        """<PAM_HOME>/dist/ 下 APK_NAMES 里第一个存在的；不鉴权（同 _dist_guard）。"""
        dist = self.cfg.data_dir / "dist"
        f = next((dist / n for n in APK_NAMES if (dist / n).is_file()), None)
        if f is None:
            return err(404, "not_found", f"没有 APK：{dist} 下没有 {' / '.join(APK_NAMES)}")
        return web.FileResponse(f, headers={"Content-Type": "application/vnd.android.package-archive",
                                            "Content-Disposition": f'attachment; filename="{f.name}"', "Cache-Control": "no-store"})

    def _dist_guard(self, req: web.Request) -> web.Response | None:
        """安装包与 manifest 不鉴权：包里没有令牌或密钥，公网也要能直接下载安装（手机不在局域网时第一次装 / 升级）。"""
        return None


def add_routes(router, app: "App") -> None:
    h = ReleaseHttp(app)
    router.add_get("/install", h.h_install_script)  # 安装脚本（install_core.sh），返回 text/plain；curl -fsSL familiar.yoliyoli.uk/install | bash
    router.add_post("/v1/desktop", h.h_desktop)
    router.add_post("/v1/local/cli", h.h_local_cli)  # 本机命令行经回环请 Core 执行（cli_local.py）
    router.add_get("/v1/app/android.apk", h.h_android_apk)
    router.add_get("/v1/app/manifest", h.h_app_manifest)
    router.add_get("/v1/mcp/catalog", h.h_mcp_catalog)  # MCP 服务推荐清单（mcp_catalog.py）：不鉴权，别的 Core 联网同步用
    router.add_get("/v1/app/ios-control.plist", h.h_ios_control_plist)
    router.add_get("/v1/app/asr-models/{name}", h.h_asr_model)  # voice_input：端上识别模型（Range 续传）
    router.add_get("/v1/ddi/{build}/{file}", h.h_ddi_file)  # iPhone 操控版：开发者磁盘镜像备用源（Range 续传）
    router.add_get("/v1/app/cn/{sha}/{file}", h.h_app_cn_redirect)  # 国内镜像 302（同主机隧道 / 直连兜底）
    router.add_get("/v1/app/i/{sha}/{file}", h.h_app_file_immutable)  # 内容寻址：可长期缓存
    router.add_get("/v1/app/{file}", h.h_app_file)
