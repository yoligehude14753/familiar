#!/usr/bin/env python3
"""分发地址真源 + 探活：R2 内容寻址主链（dl.familiar.yoliyoli.uk）+ 魔搭国内直链 + 旧国内下载口（:28811，切流后退休）。

地址只在本文件里拼（r2_url / modelscope_url / github_url）。ops/release_ota.sh、ops/publish_public.sh 写
ota-manifest.json / dl.json 时 import 本模块取地址，别在 shell 里拼字符串：魔搭的 `/datasets/<ns>/<name>/file/master/<path>`
回的是 200 + text/html 外壳页，拼错了照样「下载成功」，下到的是 HTML；而 302 跳到的 CDN 地址带 auth_key 签名，会过期，
所以只存「仓库 + 相对路径」，每次现取。

探活方式：GET（读 Content-Length 并核对 manifest 登记的 size）+ `Range: bytes=0-0`（要 206），只取 1 字节、不下整包。
  R2 另要求 `Cache-Control: public, max-age=31536000, immutable`：内容寻址路径（sha16）不可变，缓存头写错 Cloudflare
      边缘就不长期缓存，国内每次下载都要回源。
  魔搭另要求 Content-Type 不是 text/html（外壳页），且走 API 直链（能 302 到 cdn-lfs 的对象地址）。

结果 code：
  ok             200/206 且总长 == size（R2 另需 immutable 缓存头）
  bad-size       长度对不上（镜像上是别的内容 / 被截断 / 传了一半）
  bad-cache      R2 的 Cache-Control 不是 immutable
  bad-html-shell 魔搭回的是 text/html 外壳页（地址写成了 /file/master/）
  bad-url        地址本身违规（魔搭用了 /file/master/ 或带 auth_key 的 302 CDN 地址）：manifest 被人手改坏了
  no-range       Range 0-0 没回 206（断点续传 / 断链续传不可用）
  unavailable    5xx、连不上、超时、空响应（旧下载口是隧道断了，就是 502）
  not-published  404/403：对象还没推上去（先跑 ops/publish_dist.py --apply）
  bad-status     其它状态码（旧下载口没带 X-Familiar-Cache 的 404 = 不是下载口那条 location，地址大概率写错了）

命令行：
  mirror_probe.py sources <manifest.json>   发版后核对：manifest 里每条 url(R2) / cn_url(魔搭) 都要 ok；有不 ok 的 exit 1
  mirror_probe.py ms-ping                   魔搭仓库健康探针（_probe/ping.txt；魔搭没有 /healthz）
  mirror_probe.py check <manifest.json>     旧国内下载口核对：带 mirror 的包都要 ok（ops/release/tools/release_now.sh 用）
  mirror_probe.py watch <站点根地址> [平台:渠道 …]  旧下载口常驻监控：读 <站点>/v1/app/manifest?platform=&channel=
                                            （默认 windows:zh macos:zh android:cn），拿 mirror 和 size 逐个探；
                                            有不 ok 的 exit 1，读不到 manifest exit 3
  mirror_probe.py url <地址> <size>          探一个地址，打印结果
"""
from __future__ import annotations

import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, NamedTuple

# ── 分发地址真源（改地址只改这里；环境变量只在本地自测/灰度时覆盖）────────────────────────
R2_BASE = os.environ.get("PAM_R2_BASE", "https://dl.familiar.yoliyoli.uk").rstrip("/")
# 公开分发基址（配置表 PAM_PUBLIC_BASE）：默认由站点派生，运维要用别的镜像时在这里覆盖
PUBLIC_BASE = os.environ.get("PAM_PUBLIC_BASE", "").rstrip("/")
R2_CONTENT_PREFIX = "/v1/app/i"                                   # 内容寻址：/v1/app/i/<sha16>/<file>
R2_IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
MS_ENDPOINT = os.environ.get("PAM_MS_ENDPOINT", "https://www.modelscope.cn").rstrip("/")
MS_REPO = os.environ.get("PAM_MS_REPO", "yoligehude/familiar-releases")
MS_REPO_TYPE = "dataset"
MS_DEST_DIR = "stable"                                            # 魔搭仓里的目录（ops/ms_push.py --dest-dir）
MS_PROBE_PATH = "_probe/ping.txt"                                 # 42 字节健康探针，代替不存在的 /healthz
GH_REPO = os.environ.get("PAM_GH_REPO", "yoligehude14753/familiar")
GH_RELEASE_BASE = "https://github.com"

# GitHub Release 上的附件名（与 scripts/lib/release_assets.txt 一一对应；{tag} 是 v<版本>）。
# 三处共用这一张表：ops/publish_dist.py 上传时改名、dl.json 的 github_url、check_release_assets.sh 的核对。
RELEASE_ASSET_NAMES: dict[tuple[str, str], str] = {
    ("seed", "macos-zh"): "Familiar-zh-{tag}.app.zip",
    ("seed", "macos-en"): "Familiar-en-{tag}.app.zip",
    ("seed", "android-cn"): "Familiar-android-cn-{tag}.apk",
    ("seed", "android-global"): "Familiar-android-global-{tag}.apk",
    ("seed", "windows-zh"): "Familiar-windows-zh-{tag}.exe",
    ("seed", "windows-en"): "Familiar-windows-en-{tag}.exe",
    ("seed", "linux-deb"): "Familiar-linux-{tag}.deb",
    ("seed", "linux-appimage"): "Familiar-linux-{tag}.AppImage",
    ("ota", "macos-zh"): "Familiar-ota-macos-zh-{tag}.zip",
    ("ota", "macos-en"): "Familiar-ota-macos-en-{tag}.zip",
    ("ota", "windows-zh"): "Familiar-ota-windows-zh-{tag}.exe",
    ("ota", "windows-en"): "Familiar-ota-windows-en-{tag}.exe",
    ("ota", "linux-deb"): "Familiar-ota-linux-{tag}.deb",
    ("ota", "linux-appimage"): "Familiar-ota-linux-{tag}.AppImage",
}

DEFAULT_TARGETS = ("windows:zh", "macos:zh", "android:cn")


class Result(NamedTuple):
    code: str
    detail: str

    @property
    def ok(self) -> bool:
        return self.code == "ok"


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 不走本机代理：国内用户就是直连
_UA = {"User-Agent": "familiar-dist-probe"}


def _pause() -> float:
    return float(os.environ.get("PAM_MIRROR_PROBE_PAUSE", "3"))   # 自测用环境变量把重试间隔压到 0


def _total(status: int, headers) -> int | None:
    if status == 206:
        cr = headers.get("Content-Range", "")
        if "/" in cr and cr.rsplit("/", 1)[1].strip().isdigit():
            return int(cr.rsplit("/", 1)[1])
        return None
    cl = headers.get("Content-Length", "")
    return int(cl) if cl.isdigit() else None


# ── 地址构造（唯一真源）──────────────────────────────────────────────────────

def content_key(sha256: str) -> str:
    """内容寻址键：sha256 前 16 位（路径不可变，配合 immutable 缓存头）。"""
    return sha256[:16]


def r2_key(file: str, sha256: str) -> str:
    return f"{R2_CONTENT_PREFIX}/{content_key(sha256)}/{file}"


def r2_url(file: str, sha256: str) -> str:
    return R2_BASE + r2_key(file, sha256)


def modelscope_path(file: str, dest_dir: str = MS_DEST_DIR) -> str:
    """魔搭仓里的相对路径（存这个，不存 302 后的带 auth_key 的 CDN 地址）。"""
    return f"{dest_dir.strip('/')}/{file}" if dest_dir.strip("/") else file


def assert_modelscope_url(url: str) -> str:
    """魔搭直链铁律：只认 API 直链；`/file/master/` 是 HTML 外壳页，带 auth_key 的是会过期的 302 CDN 地址。"""
    if "/file/master/" in url:
        raise ValueError(f"魔搭直链不能用 /file/master/（回的是 text/html 外壳页）：{url}")
    if "auth_key" in url:
        raise ValueError(f"魔搭直链不能存 302 CDN 地址（auth_key 会过期）：{url}")
    if not url.startswith(f"{MS_ENDPOINT}/api/v1/"):
        raise ValueError(f"魔搭直链必须是 {MS_ENDPOINT}/api/v1/<type>s/<repo>/repo?Revision=master&FilePath=<rel>：{url}")
    return url


def modelscope_url(path_in_repo: str) -> str:
    return assert_modelscope_url(
        f"{MS_ENDPOINT}/api/v1/{MS_REPO_TYPE}s/{MS_REPO}/repo?Revision=master&FilePath={urllib.parse.quote(path_in_repo)}")


def github_url(file: str, tag: str) -> str:
    return f"{GH_RELEASE_BASE}/{GH_REPO}/releases/download/{urllib.parse.quote(tag)}/{urllib.parse.quote(file)}"


def release_asset_name(role: str, key: str, tag: str) -> str | None:
    """产物在 GitHub Release 上的附件名（按 release_assets.txt 的口径改名）；表里没有就是 None。"""
    name = RELEASE_ASSET_NAMES.get((role, key))
    return name.format(tag=tag) if name else None


def dist_urls(file: str, sha256: str, tag: str, *, dest_dir: str = MS_DEST_DIR,
              role: str | None = None, key: str | None = None) -> dict[str, str]:
    """一份产物在三个源上的地址：R2 主链 / 魔搭国内直链 / GitHub Releases（有 role+key 就按 Release 附件名）。"""
    gh_file = (release_asset_name(role, key, tag) if role and key else None) or file
    return {"url": r2_url(file, sha256),
            "cn_url": modelscope_url(modelscope_path(file, dest_dir)),
            "github_url": github_url(gh_file, tag)}


# ── 探活 ────────────────────────────────────────────────────────────────────

def _range_206(url: str, size: int, timeout: float) -> Result | None:
    """Range: bytes=0-0 必须 206 且总长对得上；过了返回 None。"""
    req = urllib.request.Request(url, headers={**_UA, "Range": "bytes=0-0"})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            r.read(1)
            if r.status != 206:
                return Result("no-range", f"Range 0-0 回 HTTP {r.status}（要 206：断点续传不可用）")
            total = _total(r.status, r.headers)
            if total is not None and total != size:
                return Result("bad-size", f"Range 总长 {total} ≠ 登记的 {size}")
            return None
    except urllib.error.HTTPError as e:
        return Result("no-range", f"Range 0-0 回 HTTP {e.code}（要 206）")
    except Exception as e:  # 连不上 / 超时 / 空响应
        return Result("unavailable", f"Range 探活 {type(e).__name__}: {e}")


def probe_r2(url: str, size: int, *, timeout: float = 20.0, retries: int = 2,
             pause: float | None = None) -> Result:
    """R2 公共域名探活：200 且 Content-Length == size、Cache-Control 是 immutable，再要 Range 0-0 → 206。"""
    last = Result("unavailable", "没有响应")
    pause = _pause() if pause is None else pause
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(pause)
        try:
            with _OPENER.open(urllib.request.Request(url, headers=_UA), timeout=timeout) as r:
                total = _total(r.status, r.headers)
                cache = r.headers.get("Cache-Control", "")
                if r.status not in (200, 206):
                    return Result("bad-status", f"HTTP {r.status}")
                if total is None:
                    return Result("bad-size", "200 但读不到 Content-Length")
                if total != size:
                    return Result("bad-size", f"Content-Length {total} ≠ 登记的 {size}")
                if "immutable" not in cache:
                    return Result("bad-cache", f"Cache-Control 不是 immutable（{cache or '无'}）：云端不会长期缓存，国内每次下载都回源")
        except urllib.error.HTTPError as e:
            if e.code in (404, 403):
                last = Result("not-published", f"HTTP {e.code}（对象还没推上去，先跑 ops/publish_dist.py --apply）")
                if e.code == 403:   # 自定义域没绑 / 权限不对，重试没用
                    return last
                continue
            if e.code >= 500:
                last = Result("unavailable", f"HTTP {e.code}")
                continue
            return Result("bad-status", f"HTTP {e.code}")
        except Exception as e:
            last = Result("unavailable", f"{type(e).__name__}: {e}")
            continue
        res = _range_206(url, size, timeout)
        if res is not None:
            return res
        return Result("ok", f"200 {total}B｜Cache-Control immutable｜Range 206")
    return last


def probe_modelscope(url: str, size: int, *, timeout: float = 30.0, retries: int = 1,
                     pause: float | None = None) -> Result:
    """魔搭 API 直链探活：真下到文件（200，非 text/html），长度对得上，Range 0-0 → 206。"""
    try:
        assert_modelscope_url(url)
    except ValueError as e:
        return Result("bad-url", str(e))
    last = Result("unavailable", "没有响应")
    pause = _pause() if pause is None else pause
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(pause)
        try:
            with _OPENER.open(urllib.request.Request(url, headers=_UA), timeout=timeout) as r:
                total = _total(r.status, r.headers)
                ctype = r.headers.get("Content-Type", "")
                if "text/html" in ctype:
                    return Result("bad-html-shell", f"{ctype}：下到的是网页外壳，不是文件（地址写错了）")
                if r.status not in (200, 206):
                    return Result("bad-status", f"HTTP {r.status}")
                if total is None:
                    return Result("bad-size", "200 但读不到 Content-Length")
                if total != size:
                    return Result("bad-size", f"Content-Length {total} ≠ 登记的 {size}")
        except urllib.error.HTTPError as e:
            if e.code in (404, 403):
                last = Result("not-published", f"HTTP {e.code}（魔搭仓里还没有这个文件）")
                continue
            if e.code >= 500:
                last = Result("unavailable", f"HTTP {e.code}")
                continue
            return Result("bad-status", f"HTTP {e.code}")
        except Exception as e:
            last = Result("unavailable", f"{type(e).__name__}: {e}")
            continue
        res = _range_206(url, size, timeout)
        if res is not None:
            return res
        return Result("ok", f"200 {total}B｜API 直链｜Range 206")
    return last


def probe_mirror(url: str, size: int, *, timeout: float = 20.0, retries: int = 2, pause: float | None = None) -> Result:
    """旧国内下载口（:28811 的 nginx，切流后退休）探测：Range 0-0 要 200/206 且总长 == size；502/503/超时重试。"""
    last = Result("unavailable", "没有响应")
    pause = _pause() if pause is None else pause
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(pause)
        req = urllib.request.Request(url, headers={**_UA, "Range": "bytes=0-0"})
        try:
            with _OPENER.open(req, timeout=timeout) as r:
                r.read(1)
                total = _total(r.status, r.headers)
                if r.status not in (200, 206):
                    return Result("bad-status", f"HTTP {r.status}")
                if total is None:
                    return Result("bad-size", f"HTTP {r.status} 但读不到总长度")
                if total != size:
                    return Result("bad-size", f"总长 {total} ≠ manifest 登记的 {size}")
                return Result("ok", f"HTTP {r.status}，总长 {total}，缓存 {r.headers.get('X-Familiar-Cache', '?')}")
        except urllib.error.HTTPError as e:
            if e.code in (404, 403, 410):
                if e.headers.get("X-Familiar-Cache"):
                    return Result("not-published", f"HTTP {e.code}（下载口回源到了 Core，但 Core 还没有这个包）")
                return Result("bad-status", f"HTTP {e.code}（没带 X-Familiar-Cache，不是下载口的那条 location，地址对吗？）")
            if e.code >= 500:
                last = Result("unavailable", f"HTTP {e.code}")
                continue
            return Result("bad-status", f"HTTP {e.code}")
        except Exception as e:
            last = Result("unavailable", f"{type(e).__name__}: {e}")
    return last


def ms_ping(*, timeout: float = 20.0) -> Result:
    """魔搭仓库健康探针：`_probe/ping.txt`（42 字节）。魔搭没有 /healthz。"""
    url = modelscope_url(MS_PROBE_PATH)
    try:
        with _OPENER.open(urllib.request.Request(url, headers=_UA), timeout=timeout) as r:
            body = r.read(4096)
            if "text/html" in r.headers.get("Content-Type", ""):
                return Result("bad-html-shell", f"{r.headers.get('Content-Type')}：拿到的是网页外壳")
            return Result("ok", f"pong {len(body)}B｜{url}")
    except urllib.error.HTTPError as e:
        return Result("unavailable" if e.code >= 500 else "bad-status", f"HTTP {e.code}（{url}）")
    except Exception as e:
        return Result("unavailable", f"{type(e).__name__}: {e}")


CERT_WARN_DAYS = 10   # https 镜像的证书剩不到这么多天就报警（续期在发版后台步骤里：ops/public_cn_dl.sh --cert）


def days_left(not_after: str, now: float | None = None) -> float:
    """证书 notAfter（getpeercert 的格式，如 'Feb 14 02:25:35 2027 GMT'）距 now 还有几天。"""
    return (ssl.cert_time_to_seconds(not_after) - (time.time() if now is None else now)) / 86400


def cert_days_left(url: str, timeout: float = 10.0) -> float | None:
    """https 地址的证书还剩几天；不是 https 或连不上返回 None（连不上由包的探测去报，这里不重复）。"""
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or not u.hostname:
        return None
    try:
        with socket.create_connection((u.hostname, u.port or 443), timeout=timeout) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=u.hostname) as tls:
                return days_left(tls.getpeercert()["notAfter"])
    except Exception:
        return None


def cert_problems(urls: list[str], *, check: Callable[[str], float | None] = cert_days_left) -> list[str]:
    """按源站（host:port）去重查证书，返回要报警的行。"""
    seen: dict[str, str] = {}
    for m in urls:
        u = urllib.parse.urlparse(m)
        if u.scheme == "https" and u.netloc not in seen:
            seen[u.netloc] = m
    out = []
    for netloc, m in seen.items():
        d = check(m)
        if d is not None and d < CERT_WARN_DAYS:
            out.append(f"FAIL cert {netloc} 证书还剩 {d:.1f} 天（< {CERT_WARN_DAYS}）：跑 bash ops/public_cn_dl.sh --cert 续期（发版后台步骤也会跑）")
    return out


def check_entries(entries: dict[str, dict], *, probe: Callable[..., Result] = probe_mirror) -> list[tuple[str, str, Result]]:
    """entries：{名字: {mirror, size}}；返回 [(名字, 地址, 结果)]，只含带 mirror 的（旧下载口）。"""
    out = []
    for name, e in entries.items():
        m = e.get("mirror")
        if m:
            out.append((name, m, probe(m, int(e["size"]))))
    return out


def check_sources(entries: dict[str, dict], *, probe_r2_fn: Callable[..., Result] = probe_r2,
                  probe_ms: Callable[..., Result] = probe_modelscope) -> list[tuple[str, str, str, Result]]:
    """entries：{名字: {url, cn_url, size}}；返回 [(名字, 源, 地址, 结果)]。R2 主链和魔搭直链都核。"""
    out = []
    for name, e in entries.items():
        size = int(e.get("size") or 0)
        if e.get("url"):
            out.append((name, "r2", e["url"], probe_r2_fn(e["url"], size)))
        if e.get("cn_url"):
            out.append((name, "ms", e["cn_url"], probe_ms(e["cn_url"], size)))
    return out


def _fetch_json(url: str, timeout: float = 20.0) -> dict:
    with _OPENER.open(urllib.request.Request(url, headers=_UA), timeout=timeout) as r:
        return json.loads(r.read())


def _manifest_entries(doc: dict) -> dict[str, dict]:
    """ota-manifest.json 是 {key: 条目}；publish_dist 的 dist-manifest.json 是
    {"assets": 离线首装包, "ota": 轻量 OTA 包}（同一平台两种内容，键会撞，所以加前缀分开核）。"""
    if not isinstance(doc.get("assets"), dict) and not isinstance(doc.get("ota"), dict):
        return doc
    return {**{f"ota/{k}": v for k, v in (doc.get("ota") or {}).items()},
            **{f"seed/{k}": v for k, v in (doc.get("assets") or {}).items()}}


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[1] == "sources":
        entries = _manifest_entries(json.load(open(argv[2], encoding="utf-8")))
        rows = check_sources(entries)
        if not rows:
            print("manifest 里没有 url / cn_url，无需核对")
            return 0
        bad = 0
        for name, src, url, res in rows:
            print(f"{'OK  ' if res.ok else 'FAIL'} {name} [{src}] {url} {res.code}：{res.detail}")
            bad += not res.ok
        return 1 if bad else 0
    if len(argv) == 2 and argv[1] == "ms-ping":
        res = ms_ping()
        print(f"{res.code}：{res.detail}")
        return 0 if res.ok else 1
    if len(argv) >= 3 and argv[1] == "check":
        manifest = json.load(open(argv[2], encoding="utf-8"))
        rows = check_entries(manifest)
        if not rows:
            print("manifest 里没有带 mirror 的包，无需核对")
            return 0
        bad = 0
        for name, url, res in rows:
            print(f"{'OK  ' if res.ok else 'FAIL'} {name} {url} {res.code}：{res.detail}")
            bad += not res.ok
        return 1 if bad else 0
    if len(argv) >= 3 and argv[1] == "watch":
        base = argv[2].rstrip("/")
        targets = argv[3:] or list(DEFAULT_TARGETS)
        entries: dict[str, dict] = {}
        for t in targets:
            plat, _, ch = t.partition(":")
            try:
                m = _fetch_json(f"{base}/v1/app/manifest?platform={plat}&channel={ch}")
            except Exception as e:
                print(f"FAIL manifest {t}：读不到 {base}/v1/app/manifest（{type(e).__name__}: {e}）")
                return 3
            if m.get("mirror"):
                entries[f"{plat}-{ch}"] = {"mirror": m["mirror"], "size": m.get("size", 0)}
        if not entries:
            print("线上 manifest 没有带 mirror 的包（没开国内镜像或已被摘掉），不探测")
            return 0
        bad = 0
        for name, url, res in check_entries(entries):
            print(f"{'OK  ' if res.ok else 'FAIL'} {name} {url} {res.code}：{res.detail}")
            bad += not res.ok
        for line in cert_problems([e["mirror"] for e in entries.values()]):
            print(line)
            bad += 1
        return 1 if bad else 0
    if len(argv) == 4 and argv[1] == "url":
        res = probe_mirror(argv[2], int(argv[3]))
        print(f"{res.code}：{res.detail}")
        return 0 if res.ok else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
