#!/usr/bin/env python3
"""把发版的安装包放进国内下载口（阿里云）的本地静态目录，国内用户下载不再依赖「回源隧道 → 服务器出口」。

背景：国内下载口 nginx（ops/public_cn_dl.sh）先看本地静态目录 /var/lib/familiar-dl/static/<路径>，有就直接给；没有才经隧道回源。
隧道和服务器办公室出口不稳（持续大流量会重传卡死，11-16 实测），所以每次发版要把新包主动放进静态目录。

怎么跑：
  python3 ops/cn_dl_sync.py <ota-manifest.json> [--src DIR]… [--rsync-src HOST:DIR]… [--site URL] [--keep N] [--dry-run]
  通常不直接跑，用 `bash ops/public_cn_dl.sh --sync-static [manifest]`（它读组配置里的 HA_CN_HOST / HA_CN_KEY / HA_CN_USER，并把 --site 默认设成 PAM_SITE_URL）。

做什么（逐个包，幂等）：
  1. manifest 里 android-cn / android-global / macos-zh / macos-en / windows-zh / windows-en 六个包，目标路径 v1/app/i/<sha256 前 16 位>/<文件名>（和 Core 的内容寻址地址一一对应）。
  2. 云主机上已有同名文件且字节数、sha256 都对 → 跳过。
  3. 找源文件，找到一个 sha256 对得上的就用：--src 本机目录 → --rsync-src 其它机器目录（rsync --partial 续传）→ --site 主链接下载（curl 续传）。
  4. 上传：先传到同目录的临时名 .<文件>.uploading，在云主机上核对字节数和 sha256，再 mv 成正式名（nginx 永远看不到半截文件）。失败重试，不覆盖已对的文件。
  5. 清理：同一个文件名（如 windows-zh.exe）只留最近 --keep 个版本（默认 3）；当前 manifest 引用的永远保留；只删静态目录里符合命名的内容寻址子目录，不碰别处。
退出码：全部就位 0；有包没放成功 1（只是镜像退回回源，不影响主链接）；manifest 读不了 2。
不打印任何凭证；ssh 密钥只通过 -i 指定路径。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

KEYS = ("android-cn", "android-global", "macos-zh", "macos-en", "windows-zh", "windows-en")
FILE_RE = re.compile(r"^[A-Za-z0-9._-]+\.(apk|zip|exe)$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
STATIC_ROOT = "/var/lib/familiar-dl/static"
CACHE_DIR = Path(os.environ.get("CN_DL_SYNC_CACHE", str(Path.home() / ".cache" / "familiar-dl-src")))


def say(msg: str) -> None:
    print(msg, flush=True)


def sha256_file(p: Path, bufsize: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(bufsize):
            h.update(chunk)
    return h.hexdigest()


class Entry:
    def __init__(self, key: str, file: str, sha: str, size: int) -> None:
        self.key, self.file, self.sha, self.size = key, file, sha.lower(), size

    @property
    def rel(self) -> str:
        return f"v1/app/i/{self.sha[:16]}/{self.file}"


def load_entries(manifest: dict) -> list[Entry]:
    out: list[Entry] = []
    for k in KEYS:
        e = manifest.get(k)
        if not isinstance(e, dict):
            continue
        f, s, n = str(e.get("file", "")), str(e.get("sha256", "")).lower(), e.get("size")
        if not (FILE_RE.match(f) and SHA_RE.match(s) and isinstance(n, int) and n > 0):
            say(f"跳过 {k}：manifest 条目缺 file / sha256 / size 或文件名不合规")
            continue
        out.append(Entry(k, f, s, n))
    return out


# ── 云主机（Remote）：真机走 ssh，自测走本地目录 ───────────────────────────────────────────
class Remote:
    def size_sha(self, rel: str) -> tuple[int, str] | None: ...
    def put(self, local: Path, rel: str, tmp_name: str) -> None: ...
    def verify_and_publish(self, rel: str, tmp_name: str, size: int, sha: str) -> bool: ...
    def prune(self, keep_rels: set[str], keep_n: int) -> list[str]: ...


class LocalRemote(Remote):
    """自测用：root 是一个本地目录，行为和 SshRemote 一致。"""

    def __init__(self, root: Path) -> None:
        self.root = root

    def size_sha(self, rel: str) -> tuple[int, str] | None:
        p = self.root / rel
        return (p.stat().st_size, sha256_file(p)) if p.is_file() else None

    def put(self, local: Path, rel: str, tmp_name: str) -> None:
        d = (self.root / rel).parent
        d.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local, d / tmp_name)

    def verify_and_publish(self, rel: str, tmp_name: str, size: int, sha: str) -> bool:
        p = self.root / rel
        t = p.parent / tmp_name
        if not t.is_file() or t.stat().st_size != size or sha256_file(t) != sha:
            return False
        os.chmod(t, 0o644)
        os.replace(t, p)
        return True

    def prune(self, keep_rels: set[str], keep_n: int) -> list[str]:
        return prune_tree(self.root, keep_rels, keep_n)


def prune_tree(root: Path, keep_rels: set[str], keep_n: int) -> list[str]:
    """同一个文件名只留 keep_n 个最新版本（按文件修改时间），keep_rels 里的永远留；只处理 v1/app/i/<16hex>/<合规文件名>。"""
    base = root / "v1" / "app" / "i"
    if not base.is_dir():
        return []
    by_name: dict[str, list[tuple[float, Path]]] = {}
    for d in base.iterdir():
        if not (d.is_dir() and re.fullmatch(r"[0-9a-f]{16}", d.name)):
            continue
        for f in d.iterdir():
            if f.is_file() and FILE_RE.match(f.name):
                by_name.setdefault(f.name, []).append((f.stat().st_mtime, f))
    removed: list[str] = []
    for name, items in by_name.items():
        items.sort(key=lambda x: x[0], reverse=True)
        keepers = {p for _, p in items[:keep_n]} | {p for _, p in items if str(p.relative_to(root)) in keep_rels}
        for _, p in items:
            if p in keepers:
                continue
            p.unlink()
            removed.append(str(p.relative_to(root)))
            try:
                p.parent.rmdir()
            except OSError:
                pass
    return removed


PRUNE_PY = r'''
import json, re, sys
from pathlib import Path
root = Path(sys.argv[1]); keep_rels = set(json.loads(sys.argv[2])); keep_n = int(sys.argv[3])
FILE_RE = re.compile(r"^[A-Za-z0-9._-]+\.(apk|zip|exe)$")
base = root / "v1" / "app" / "i"
by_name = {}
if base.is_dir():
    for d in base.iterdir():
        if not (d.is_dir() and re.fullmatch(r"[0-9a-f]{16}", d.name)):
            continue
        for f in d.iterdir():
            if f.is_file() and FILE_RE.match(f.name):
                by_name.setdefault(f.name, []).append((f.stat().st_mtime, f))
for name, items in by_name.items():
    items.sort(key=lambda x: x[0], reverse=True)
    keepers = {p for _, p in items[:keep_n]} | {p for _, p in items if str(p.relative_to(root)) in keep_rels}
    for _, p in items:
        if p in keepers:
            continue
        p.unlink(); print(p.relative_to(root))
        try: p.parent.rmdir()
        except OSError: pass
'''


class SshRemote(Remote):
    def __init__(self, host: str, user: str, key: str, root: str = STATIC_ROOT) -> None:
        self.host, self.user, self.key, self.root = host, user, key, root
        self.ssh_opts = ["-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                         "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8", "-o", "ControlPath=none"]
        self.sudo = "" if user == "root" else "sudo "

    def _ssh(self, script: str, stdin: str | None = None, timeout: int = 600) -> subprocess.CompletedProcess:
        return subprocess.run(["ssh", *self.ssh_opts, f"{self.user}@{self.host}", script], input=stdin, text=True, encoding="utf-8",
                              capture_output=True, timeout=timeout)

    def size_sha(self, rel: str) -> tuple[int, str] | None:
        p = f"{self.root}/{rel}"
        r = self._ssh(f"test -f '{p}' && stat -c %s '{p}' && sha256sum '{p}' | cut -d' ' -f1")
        if r.returncode != 0:
            return None
        parts = r.stdout.split()
        return (int(parts[0]), parts[1]) if len(parts) == 2 else None

    def put(self, local: Path, rel: str, tmp_name: str) -> None:
        d = os.path.dirname(f"{self.root}/{rel}")
        r = self._ssh(f"{self.sudo}mkdir -p '{d}' && {self.sudo}chmod 755 '{d}'")
        if r.returncode != 0:
            raise RuntimeError(f"建目录失败：{r.stderr.strip()[:200]}")
        rsh = "ssh " + " ".join(self.ssh_opts)
        dest = f"{self.user}@{self.host}:{d}/{tmp_name}"
        bw = os.environ.get("CN_DL_SYNC_BWLIMIT", "")   # KB/s，上传到云主机的限速；空 = 不限（cn_mirror_push.sh 默认给 3000，别占满本机出口）
        r = subprocess.run(["rsync", "-e", rsh, "--partial", "--inplace", "--timeout=120", *([f"--bwlimit={bw}"] if bw.isdigit() else []), str(local), dest],
                           capture_output=True, text=True, encoding="utf-8", timeout=3600)
        if r.returncode != 0:
            raise RuntimeError(f"rsync 失败 rc={r.returncode}：{r.stderr.strip()[:200]}")

    def verify_and_publish(self, rel: str, tmp_name: str, size: int, sha: str) -> bool:
        p = f"{self.root}/{rel}"
        t = f"{os.path.dirname(p)}/{tmp_name}"
        script = (f"set -e; test \"$(stat -c %s '{t}')\" = '{size}'; "
                  f"test \"$(sha256sum '{t}' | cut -d' ' -f1)\" = '{sha}'; "
                  f"{self.sudo}chmod 644 '{t}'; {self.sudo}mv -f '{t}' '{p}'")
        return self._ssh(script).returncode == 0

    def prune(self, keep_rels: set[str], keep_n: int) -> list[str]:
        r = self._ssh(f"python3 - '{self.root}' '{json.dumps(sorted(keep_rels))}' '{keep_n}'", stdin=PRUNE_PY)
        return [x for x in r.stdout.split("\n") if x.strip()] if r.returncode == 0 else []


# ── 源文件 ──────────────────────────────────────────────────────────────────────────────
def find_source(e: Entry, srcs: list[Path], rsync_srcs: list[str], site: str, *, fetch: bool = True,
                rsync_runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
                curl_runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> Path | None:
    def good(p: Path) -> bool:
        return p.is_file() and p.stat().st_size == e.size and sha256_file(p) == e.sha

    for d in srcs:
        for name in (e.file, f"{e.sha[:16]}-{e.file}"):
            if good(d / name):
                return d / name
    if not fetch:
        return None
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = CACHE_DIR / f"{e.sha[:16]}-{e.file}"
    if good(cached):
        return cached
    for rs in rsync_srcs:
        host, _, d = rs.partition(":")
        if not d:
            continue
        part = CACHE_DIR / f"{e.sha[:16]}-{e.file}.part"
        pbw = os.environ.get("CN_DL_SYNC_PULL_BWLIMIT", "")   # KB/s，从发版主机拉包的限速；空 = 不限
        r = rsync_runner(["rsync", "--partial", "--timeout=120", *([f"--bwlimit={pbw}"] if pbw.isdigit() else []), f"{host}:{d.rstrip('/')}/{e.file}", str(part)],
                         capture_output=True, text=True, encoding="utf-8", timeout=3600)
        if r.returncode == 0 and part.is_file() and part.stat().st_size == e.size and sha256_file(part) == e.sha:
            os.replace(part, cached)
            return cached
        if r.returncode == 0:
            part.unlink(missing_ok=True)  # 拉到了但内容对不上（那边是别的版本）：删掉，别让下次续传接上错的内容
    if site:
        part = CACHE_DIR / f"{e.sha[:16]}-{e.file}.part"
        url = f"{site.rstrip('/')}/v1/app/i/{e.sha[:16]}/{e.file}"
        for attempt in range(1, 9):
            # 主链接在国内客户端 / 办公室出口差时会卡住：低速超时就断开、续传重来，总共最多 8 轮
            r = curl_runner(["curl", "-fsSL", "-C", "-", "--retry", "2", "--connect-timeout", "20", "--speed-limit", "20000",
                             "--speed-time", "60", "-o", str(part), url], capture_output=True, text=True, encoding="utf-8", timeout=7200)
            if part.is_file() and part.stat().st_size == e.size:
                if sha256_file(part) == e.sha:
                    os.replace(part, cached)
                    return cached
                part.unlink(missing_ok=True)
                break
            if part.is_file() and part.stat().st_size > e.size:
                part.unlink(missing_ok=True)
            say(f"  {e.key}：主链接下载第 {attempt} 轮没下完（rc={r.returncode}，已有 {part.stat().st_size if part.is_file() else 0} 字节），续传")
            time.sleep(2)
    return None


def sync(entries: list[Entry], remote: Remote, srcs: list[Path], rsync_srcs: list[str], site: str, *,
         keep_n: int = 3, dry_run: bool = False, fetch: bool = True, retries: int = 3) -> int:
    bad = 0
    for e in entries:
        have = remote.size_sha(e.rel)
        if have == (e.size, e.sha):
            say(f"SKIP {e.key} {e.rel}：镜像上已有且 sha256 对")
            continue
        if dry_run:
            say(f"PLAN {e.key} {e.rel}：{'镜像上没有' if have is None else '镜像上的内容对不上，会重传'}")
            continue
        src = find_source(e, srcs, rsync_srcs, site, fetch=fetch)
        if src is None:
            say(f"FAIL {e.key} {e.rel}：找不到 sha256 对得上的源文件（--src / --rsync-src / --site 都没拿到）")
            bad += 1
            continue
        tmp = f".{e.file}.uploading"
        ok = False
        for attempt in range(1, retries + 1):
            t0 = time.time()
            try:
                remote.put(src, e.rel, tmp)
                if remote.verify_and_publish(e.rel, tmp, e.size, e.sha):
                    ok = True
                    say(f"OK   {e.key} {e.rel}：{e.size} 字节，第 {attempt} 次上传，{time.time() - t0:.0f}s")
                    break
                say(f"  {e.key}：第 {attempt} 次上传后云主机上核对字节数/sha256 不对，重试")
            except Exception as ex:  # noqa: BLE001 - 网络类错误一律重试
                say(f"  {e.key}：第 {attempt} 次上传出错：{ex}")
            time.sleep(3)
        if not ok:
            say(f"FAIL {e.key} {e.rel}：上传 {retries} 次都没成功")
            bad += 1
    if not dry_run:
        removed = remote.prune({e.rel for e in entries}, keep_n)
        for r in removed:
            say(f"PRUNE {r}")
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="把安装包放进国内下载口的本地静态目录")
    ap.add_argument("manifest")
    ap.add_argument("--src", action="append", default=[], help="本机上放着包的目录（可多次）")
    ap.add_argument("--rsync-src", action="append", default=[], help="HOST:DIR，其它机器上放着包的目录（可多次）")
    ap.add_argument("--site", default="", help="主链接站点根地址，最后兜底用")
    ap.add_argument("--keep", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-fetch", action="store_true", help="只用 --src 本机目录，不 rsync、不走主链接")
    a = ap.parse_args(argv)
    try:
        manifest = json.load(open(a.manifest, encoding="utf-8"))
    except (OSError, ValueError) as ex:
        print(f"读不了 manifest {a.manifest}：{ex}", file=sys.stderr)
        return 2
    entries = load_entries(manifest)
    if not entries:
        say("manifest 里没有可放的包")
        return 0
    local_root = os.environ.get("CN_DL_SYNC_LOCAL_ROOT")
    if local_root:
        remote: Remote = LocalRemote(Path(local_root))
    else:
        host, key, user = os.environ.get("HA_CN_HOST", ""), os.environ.get("HA_CN_KEY", ""), os.environ.get("HA_CN_USER", "root")
        key = os.path.expanduser(key)
        if not (host and key and os.path.isfile(key)):
            print("缺 HA_CN_HOST / HA_CN_KEY（组配置里的国内云主机），或私钥文件不存在", file=sys.stderr)
            return 2
        remote = SshRemote(host, user, key)
    return sync(entries, remote, [Path(p) for p in a.src], a.rsync_src, a.site, keep_n=max(1, a.keep),
                dry_run=a.dry_run, fetch=not a.no_fetch)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
