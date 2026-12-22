#!/usr/bin/env python3
"""干什么：一发多源分发。把发版产物推到三个源（替代已退休的 ops/cn_mirror_push.sh 与 :28811 国内下载口）：

  1) Cloudflare R2（S3 兼容，`dl.familiar.yoliyoli.uk`）：全部**轻量 OTA 包** + **离线首装包** + Android APK，
     走内容寻址路径 `/v1/app/i/<sha16>/<file>`，强写 `Cache-Control: public, max-age=31536000, immutable`；
     传完自动校验公共域名的 `Content-Length` 与 `Range: bytes=0-0` → 206（ops/mirror_probe.py 的 probe_r2）。
  2) 魔搭（`yoligehude/familiar-releases`）：全部**离线首装包**（Mac/Win/Linux）与 Android APK，
     直接复用已验活的 `ops/ms_push.py --apply`；产出稳定 API 直链
     `https://www.modelscope.cn/api/v1/datasets/yoligehude/familiar-releases/repo?Revision=master&FilePath=<rel>`
     （严禁 `/file/master/` 与带 `auth_key` 的 302 CDN 地址，ops/mirror_probe.py 的 assert_modelscope_url 会拦）。
  3) GitHub Releases（可选 `--github`，测试版可跳过，开公开仓后打开）：传到 `yoligehude14753/familiar`
     的 `v<版本>` Release，按 `scripts/lib/release_assets.txt` 的附件名重命名，传完过 `scripts/lib/check_release_assets.sh`。

怎么跑：
  python3 ops/publish_dist.py --ota-dir build/ota --seed-dir build/public --version 0.6.2
      **默认就是 dry-run**：只打印「本地文件 → 认领到的 key / role → R2 键 → 三个源上的地址 → sha256 / 大小」，
      不传、不需要凭据。文档/工单里的 --dry-run 是兼容写法，等价于不传 --apply；两个一起显式给视为歧义，退出 2。
  python3 ops/publish_dist.py --ota-dir build/ota --seed-dir build/public --version 0.6.2 --apply
      真传：R2 PUT + 探活 → 魔搭 ms_push --apply → 打印可直接写进 dl.json 的清单。
  python3 ops/publish_dist.py --seed-dir build/public --version 0.6.2 --apply --manifest-out build/dist/dist-manifest.json
      额外落一份 dist-manifest.json（ops/publish_public.sh 的 --site-only 从这里取离线首装包写 dl.json）。
  python3 ops/publish_dist.py --asset linux-deb=build/linux/Familiar-0.6.2.deb ... --version 0.6.2 --apply --github
      Windows/Linux 首装包由 windows/scripts/build_win.mjs --seed / build_linux.mjs 产出，可用 --asset 显式给；
      不给也行：--seed-dir 会按「平台 + 扩展名 + 角色」认真实产物名
      （Familiar-<ver>-amd64.deb / Familiar-<ver>-x86_64.AppImage），带 -ota 的轻量包不会被认成首装包。

凭据（都不入库）：
  R2：`R2_ENDPOINT` / `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` / `R2_BUCKET`（默认 familiar-releases），
      也可写进 `ops/secrets/r2.env`（0600）；缺就只走 dry-run，不会假装传上去。
  魔搭：`ops/secrets/modelscope.env` 的 `MODELSCOPE_API_TOKEN` / `MODELSCOPE_REPO`（由 ops/ms_push.py 读）。
  幂等：R2 上同路径已经 Content-Length == size 且 Cache-Control 是 immutable 就跳过（内容寻址路径不会变）。
退出码：0 全部就位；1 有产物没传上/没探过；2 参数或凭据缺失（含 --apply 与 --dry-run 同给）。
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

OPS = Path(__file__).resolve().parent
REPO = OPS.parent
sys.path.insert(0, str(OPS))
import mirror_probe  # noqa: E402  地址真源与探活都在这里

R2_BUCKET_DEFAULT = "familiar-releases"
R2_REGION = "auto"
R2_ENV_FILES = (REPO / "ops/secrets/r2.env",)
MS_PUSH_FILES = (OPS / "ms_push.py", Path.home() / "Documents/Familiar147/ops/ms_push.py")
ASSET_CHECKER = REPO / "scripts/lib/check_release_assets.sh"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 离线首装包在产物目录里的**旧文件名**（build/public 的 familiar-*、build/ota 的 macos-zh.zip；--asset 可显式覆盖）。
# 键与 ops/release_ota.sh 的 ota-manifest.json、dl.json 同一套词汇。
# 这里只是「先试一把」的兼容名单：真实产物名跟着 electron-builder 的 artifactName 走
# （windows/scripts/build_linux.mjs 的 '${productName}-${version}-${arch}.${ext}' →
#  Familiar-<ver>-amd64.deb / Familiar-<ver>-x86_64.AppImage），所以下面还有一层按「平台 + 扩展名 + 角色」
# 认领的口径（match_seed_key），旧名先试、认不到再按模式认，两套都留着。
SEED_NAMES: dict[str, tuple[str, ...]] = {
    "macos-zh": ("familiar-mac.zip", "macos-zh.zip"),
    "macos-en": ("familiar-mac-global.zip", "macos-en.zip"),
    "windows-zh": ("windows-zh.exe", "familiar-windows-zh.exe"),
    "windows-en": ("windows-en.exe", "familiar-windows-en.exe"),
    "linux-deb": ("familiar-linux.deb", "linux.deb"),
    "linux-appimage": ("familiar-linux.AppImage", "linux.AppImage"),
    "android-cn": ("familiar-android.apk", "android-cn.apk"),
    "android-global": ("familiar-android-global.apk", "android-global.apk"),
}

# 认领用的词表：产物名按 [^a-z0-9] 切成词再判定，不写死完整名（版本号 / 架构号每次都变）。
_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")
_OTA_MARKS = {"ota"}                                  # 轻量 OTA 包（*-ota.deb / Familiar-Setup-zh-ota.exe）
_GLOBAL_MARKS = {"en", "global", "intl"}              # 第二语言 / 海外档 → 走 *-en / *-global 的 key
_MAC_MARKS = {"mac", "macos", "darwin", "osx"}
_WIN_MARKS = {"win", "windows", "setup", "installer", "nsis"}
_ART_EXTS = {".deb", ".appimage", ".apk", ".zip", ".exe", ".dmg", ".pkg"}


def _tokens(name: str) -> tuple[set[str], str]:
    low = name.lower()
    return set(_TOKEN_SPLIT.split(low)), Path(low).suffix


def match_seed_key(name: str) -> str | None:
    """把一个产物文件名按「平台 + 扩展名 + 角色」认成离线首装包的 key；认不出返回 None。

    为什么不写死完整名：Linux 产物是 Familiar-<ver>-amd64.deb / Familiar-<ver>-x86_64.AppImage，
    Windows 是 Familiar-Setup-<lang>-<seed|ota>.exe，版本和架构号一直在变。
    带 ota 标记的一律不认：那是轻量 OTA 包，只走 R2 + ota-manifest 那一路，
    混进首装清单会让下载页给出一个没有运行时种子的轻包。
    """
    toks, ext = _tokens(name)
    if toks & _OTA_MARKS:
        return None
    if ext == ".deb":
        return "linux-deb"
    if ext == ".appimage":
        return "linux-appimage"
    if ext == ".apk":
        # 自包含包：一套文件既是首装也是 OTA，只有 cn / global 两条；debug 包不发版
        return None if "debug" in toks else ("android-global" if toks & _GLOBAL_MARKS else "android-cn")
    if ext == ".zip":
        if not toks & _MAC_MARKS:
            return None
        return "macos-en" if toks & _GLOBAL_MARKS else "macos-zh"
    if ext == ".exe":
        if not toks & _WIN_MARKS:
            return None
        return "windows-en" if toks & _GLOBAL_MARKS else "windows-zh"
    return None


def skip_reason(name: str) -> str | None:
    """没被认领的产物给一句原因（认领清单里逐行打印，不做静默跳过）；不相干的文件返回 None、不制造噪音。"""
    toks, ext = _tokens(name)
    if toks & _OTA_MARKS:
        return "带 ota 标记：轻量 OTA 包只走 R2 + ota 清单，不当离线首装包（要它请用 --ota-dir）"
    if ext == ".apk" and "debug" in toks:
        return "debug 包不发版（要推首装包请给 release APK）"
    if ext in _ART_EXTS and match_seed_key(name) is None:
        return f"按「平台+扩展名({ext})+角色」认不出对应的 key，没认领"
    return None
def say(name: str, status: str, detail: str = "") -> None:
    print(f"{name:<34} {status:<6} {detail}".rstrip())


def sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


# ── 产物清单 ────────────────────────────────────────────────────────────────

def ota_assets(manifest: Path) -> list[dict]:
    """轻量 OTA 包：ota-manifest.json 里的每个包（key 就是渠道名，如 android-cn）。"""
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    out = []
    for key, e in (doc.get("assets") if "assets" in doc else doc).items():
        out.append({"key": key, "role": "ota", "file": e["file"], "sha256": e["sha256"], "size": int(e["size"]),
                    "source_dir": manifest.parent, "path": None})
    return out


def _claim_in_dir(d: Path, key: str, taken: set[Path]) -> Path | None:
    """在一个产物目录里给某个 key 找文件：旧名（SEED_NAMES）先试，认不到再按「平台+扩展名+角色」认。"""
    for n in SEED_NAMES.get(key, ()):
        p = d / n
        if p.is_file() and p not in taken:
            return p
    cands = sorted(p for p in d.iterdir() if p.is_file() and p not in taken and match_seed_key(p.name) == key)
    return cands[0] if cands else None


def seed_assets(dirs: list[Path], explicit: list[str], report: list[tuple[str, str, str]] | None = None) -> list[dict]:
    """离线首装包：显式 --asset key=path 优先，其余在 --seed-dir 里按「旧名 → 平台+扩展名+角色」认领。

    认领到的、和没认领的原因都写进 report（主流程按顺序打印成认领清单）：同名文件既在 ota 清单又在
    seed 目录时不再静默跳过——这里照样认下来，主流程合并去重时升成 role=both。
    """
    report = [] if report is None else report
    out: list[dict] = []
    claimed: dict[str, Path] = {}
    via: dict[str, str] = {}
    for spec in explicit:
        key, _, path = spec.partition("=")
        if not path or not Path(path).is_file():
            sys.exit(f"--asset {spec}：{path or '缺路径'} 不存在")
        out.append({"key": key, "role": "seed", "path": Path(path)})
        claimed[key] = Path(path)
        via[key] = "显式 --asset"
        report.append((Path(path).name, "seed", f"key={key} ← 显式 --asset（优先级最高，覆盖自动认领）"))
    for d in dirs:
        if not d.is_dir():
            sys.exit(f"--seed-dir {d}：不是目录（产物目录用 --seed-dir，ota-manifest.json 用 --ota-dir）")
        taken: set[Path] = set()
        for key in SEED_NAMES:                      # 键顺序固定：同一个目录里的认领结果可复现
            if key in claimed:
                continue
            hit = _claim_in_dir(d, key, taken)
            if hit is None:
                continue
            out.append({"key": key, "role": "seed", "path": hit})
            claimed[key] = hit
            via[key] = "自动认领"
            taken.add(hit)
            origin = "旧名直取" if hit.name in SEED_NAMES[key] else "按平台+扩展名+角色认领"
            report.append((hit.name, "seed", f"key={key} ← {origin}（{d}）"))
        for p in sorted(x for x in d.iterdir() if x.is_file() and x not in taken):
            k = match_seed_key(p.name)
            if k is not None and k in claimed:
                same = claimed[k].resolve() == p.resolve()
                report.append((p.name, "skip", f"与{via[k]}的 {k} 是同一条路径，不重复推" if same else
                               f"认成 {k}，但该 key 本轮已由{via[k]}领走（{claimed[k]}），不重复推"))
                continue
            why = skip_reason(p.name)
            if why:
                report.append((p.name, "skip", why))
    for a in out:
        a["file"] = a["path"].name
        a["sha256"], a["size"] = sha256_file(a["path"])
    return out


def plan_row(asset: dict, tag: str, dest_dir: str) -> dict:
    urls = mirror_probe.dist_urls(asset["file"], asset["sha256"], tag, dest_dir=dest_dir,
                                  role=asset["role"], key=asset["key"])
    return {**{k: asset[k] for k in ("key", "role", "file", "sha256", "size")},
            "source": str(asset.get("path") or (asset["source_dir"] / asset["file"])),
            "r2_key": mirror_probe.r2_key(asset["file"], asset["sha256"]),
            **urls,
            "ms_path": mirror_probe.modelscope_path(asset["file"], dest_dir)}


# ── R2（S3 兼容，SigV4 手写：只用标准库）────────────────────────────────────

def r2_config() -> dict | None:
    env = {}
    for f in R2_ENV_FILES:
        if f.is_file():
            for line in f.read_text(encoding="utf-8").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
            break
    for k in ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    need = ("R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    if not all(env.get(k) for k in need):
        return None
    return {"endpoint": env["R2_ENDPOINT"].rstrip("/"), "access_key": env["R2_ACCESS_KEY_ID"],
            "secret_key": env["R2_SECRET_ACCESS_KEY"], "bucket": env.get("R2_BUCKET") or R2_BUCKET_DEFAULT}


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_headers(method: str, host: str, path: str, payload_sha: str, cfg: dict,
                   extra: dict[str, str], now: time.struct_time | None = None) -> dict[str, str]:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", now or time.gmtime())
    datestamp = stamp[:8]
    headers = {"host": host, "x-amz-content-sha256": payload_sha, "x-amz-date": stamp,
               **{k.lower(): v for k, v in extra.items()}}
    signed = ";".join(sorted(headers))
    canonical = "\n".join([method, path, "",
                           "".join(f"{k}:{headers[k].strip()}\n" for k in sorted(headers)),
                           signed, payload_sha])
    scope = f"{datestamp}/{R2_REGION}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope,
                         hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    k = _sign(_sign(_sign(_sign(f"AWS4{cfg['secret_key']}".encode(), datestamp), R2_REGION), "s3"), "aws4_request")
    sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return {**headers,
            "Authorization": f"AWS4-HMAC-SHA256 Credential={cfg['access_key']}/{scope}, "
                             f"SignedHeaders={signed}, Signature={sig}"}


def r2_put(cfg: dict, row: dict, timeout: float = 1800.0) -> None:
    path = f"/{cfg['bucket']}/{mirror_probe.r2_key(row['file'], row['sha256'])}"
    host = urllib.parse.urlparse(cfg["endpoint"]).netloc
    headers = _sigv4_headers("PUT", host, urllib.parse.quote(path, safe="/"), row["sha256"], cfg,
                             {"content-type": "application/octet-stream",
                              "cache-control": mirror_probe.R2_IMMUTABLE_CACHE})
    url = f"{cfg['endpoint']}{urllib.parse.quote(path, safe='/')}"
    with Path(row["source"]).open("rb") as fh:
        req = urllib.request.Request(url, data=fh, method="PUT",
                                     headers={**headers, "Content-Length": str(row["size"])})
        with _OPENER.open(req, timeout=timeout) as r:
            if r.status not in (200, 201):
                raise RuntimeError(f"HTTP {r.status}")


def push_r2(rows: list[dict], cfg: dict | None, apply: bool) -> int:
    """内容寻址路径幂等：已就位（长度对 + immutable）就跳过，否则 PUT 再探活。"""
    if not apply:
        for row in rows:
            say(row["file"], "plan", f"R2 {mirror_probe.r2_key(row['file'], row['sha256'])}")
        return 0
    if cfg is None:
        say("R2", "SKIP", "缺 R2_ENDPOINT / R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY（环境变量或 ops/secrets/r2.env）")
        return 2
    bad = 0
    for row in rows:
        res = mirror_probe.probe_r2(row["url"], row["size"])
        if res.ok:
            say(row["file"], "cached", f"R2 已就位（{res.detail}）")
            continue
        try:
            r2_put(cfg, row)
        except Exception as exc:  # noqa: BLE001  上传失败要说清楚是哪一条，不吞
            bad += 1
            say(row["file"], "FAIL", f"R2 PUT {type(exc).__name__}: {str(exc)[:160]}")
            continue
        res = mirror_probe.probe_r2(row["url"], row["size"], retries=4, pause=5.0)
        say(row["file"], "OK" if res.ok else "FAIL", f"R2 传完探活 {res.code}：{res.detail}")
        bad += not res.ok
    return 1 if bad else 0


# ── 魔搭（复用已验活的 ops/ms_push.py）───────────────────────────────────────

def ms_push_bin() -> Path | None:
    return next((p for p in MS_PUSH_FILES if p.is_file()), None)


def push_ms(rows: list[dict], dest_dir: str, apply: bool) -> int:
    seeds = [r for r in rows if r["role"] in ("seed", "both")]
    if not seeds:
        say("魔搭", "SKIP", "没有离线首装包可推（轻量 OTA 包只走 R2）")
        return 0
    if not apply:
        for row in seeds:
            say(row["file"], "plan", f"魔搭 {row['ms_path']}")
        return 0
    bin_path = ms_push_bin()
    if bin_path is None:
        say("魔搭", "SKIP", "找不到 ops/ms_push.py（发版机上它在仓库或主工作区 ops/ 下）")
        return 2
    # 用 ms_push.py 自己的 shebang 跑（它指定了装 modelscope 的那个解释器），不可执行才退回当前解释器
    launcher = [str(bin_path)] if os.access(bin_path, os.X_OK) else [sys.executable, str(bin_path)]
    cmd = [*launcher, "--dest-dir", dest_dir, "--apply", *[r["source"] for r in seeds]]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    print(proc.stdout.rstrip())
    if proc.returncode != 0:
        print(proc.stderr.rstrip(), file=sys.stderr)
        say("魔搭", "FAIL", f"ms_push.py 退出 {proc.returncode}")
        return 1
    # ms_push --apply 里已经逐包验过 API 直链（200 + 非 HTML + 字节数 + Range 206），这里再按 dl.json 的口径核一遍地址
    bad = 0
    for row in seeds:
        res = mirror_probe.probe_modelscope(row["cn_url"], row["size"])
        say(row["file"], "OK" if res.ok else "FAIL", f"魔搭直链 {res.code}：{res.detail}")
        bad += not res.ok
    return 1 if bad else 0


# ── GitHub Releases（可选）──────────────────────────────────────────────────

def push_github(rows: list[dict], tag: str, staging: Path) -> int:
    """按 release_assets.txt 的附件名重命名后上传，最后过 scripts/lib/check_release_assets.sh。"""
    names = []
    staging.mkdir(parents=True, exist_ok=True)
    for row in rows:
        name = mirror_probe.release_asset_name(row["role"], row["key"], tag)
        if name is None:
            continue
        dst = staging / name
        dst.unlink(missing_ok=True)
        try:
            os.link(row["source"], dst)          # 同一文件系统用硬链接，不占额外空间
        except OSError:
            shutil.copy2(row["source"], dst)
        names.append(str(dst))
    if not names:
        say("GitHub", "SKIP", "没有能对上 release_assets.txt 的产物")
        return 0
    env = {**os.environ, "GH_REPO": mirror_probe.GH_REPO}
    up = subprocess.run(["gh", "release", "upload", tag, *names, "--clobber"], capture_output=True, text=True,
                        encoding="utf-8", env=env)
    if up.returncode != 0:
        print(up.stderr.rstrip(), file=sys.stderr)
        say("GitHub", "FAIL", f"gh release upload 退出 {up.returncode}（先确认 gh 已登录、Release {tag} 已建）")
        return 1
    view = subprocess.run(["gh", "release", "view", tag, "--json", "assets"], capture_output=True, text=True,
                          encoding="utf-8", env=env)
    chk = subprocess.run(["bash", str(ASSET_CHECKER), tag], input=view.stdout, text=True, capture_output=True,
                         encoding="utf-8")
    ok = view.returncode == 0 and chk.returncode == 0
    say("GitHub", "OK" if ok else "FAIL", f"{tag} 附件清单核对{'通过' if ok else '：' + (chk.stderr or view.stderr).strip()[:200]}")
    return 0 if ok else 1


# ── main ───────────────────────────────────────────────────────────────────

def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="Familiar 多源分发：R2（内容寻址）+ 魔搭（国内直链）+ GitHub Releases（可选）。"
                    "默认就是演练（dry-run）：不加 --apply 只打印计划，不传、不需要凭据。",
        epilog="--dry-run 是兼容写法（文档/工单里的 publish_dist.py --dry-run），等价于不传 --apply；"
               "默认就是演练。显式同给 --apply 与 --dry-run 视为歧义，退出 2。")
    ap.add_argument("--ota-dir", type=Path, default=None, help="含 ota-manifest.json 的目录（轻量 OTA 包）")
    ap.add_argument("--ota-manifest", type=Path, default=None, help="显式指定 ota-manifest.json")
    ap.add_argument("--seed-dir", type=Path, action="append", default=[], help="离线首装包目录（可多次）")
    ap.add_argument("--asset", action="append", default=[], help="显式指定离线首装包 key=path（如 linux-deb=build/linux/x.deb）")
    ap.add_argument("--version", required=True, help="版本号（写进 manifest，tag = v<版本>）")
    ap.add_argument("--build", type=int, default=0, help="build 号（写进 manifest，dl.json 用）")
    ap.add_argument("--tag", default=None, help="Release tag，默认 v<版本>")
    ap.add_argument("--dest-dir", default=mirror_probe.MS_DEST_DIR, help="魔搭仓内目录，默认 stable")
    ap.add_argument("--manifest-out", type=Path, default=None, help="落一份 dist-manifest.json（dl.json 的来源）")
    ap.add_argument("--github", action="store_true", help="同时传 GitHub Releases 并过 check_release_assets.sh")
    ap.add_argument("--no-r2", action="store_true", help="不推 R2")
    ap.add_argument("--no-ms", action="store_true", help="不推魔搭")
    ap.add_argument("--apply", action="store_true", help="真上传（默认就是演练 dry-run：只打印计划，不传、不需要凭据）")
    ap.add_argument("--dry-run", action="store_true",
                    help="兼容开关：默认就是演练，等价于不传 --apply；与 --apply 同给会报错退出 2")
    args = ap.parse_args(argv[1:])
    if args.apply and args.dry_run:
        ap.error("--apply 与 --dry-run 互斥：默认就是演练（dry-run），要真上传只加 --apply")

    tag = args.tag or f"v{args.version.lstrip('v')}"
    manifest = args.ota_manifest or (args.ota_dir / "ota-manifest.json" if args.ota_dir else None)
    assets: list[dict] = []
    if manifest:
        if not manifest.is_file():
            sys.exit(f"缺 {manifest}：先跑 ops/release_ota.sh 生成轻量 OTA 包")
        assets += ota_assets(manifest)
    report: list[tuple[str, str, str]] = []
    seeds = seed_assets(args.seed_dir, args.asset, report)
    if not assets and not seeds:
        print("# 认领清单（--seed-dir 自动识别）")
        for name, status, detail in report:
            say(name, status, detail)
        sys.exit("没有可推的产物：给 --ota-dir / --seed-dir / --asset")
    # 同一份产物既是轻 OTA 又是首装包时（Android APK 自包含）合成一条 role=both，两个源都推：
    # 不再像以前那样「同名就静默跳过 seed」——那样魔搭（国内直链）拿不到 APK。
    by_file = {a["file"]: a for a in assets}
    extra_seeds = []
    for a in seeds:
        hit = by_file.get(a["file"])
        if hit is None:
            extra_seeds.append(a)
            continue
        if hit["sha256"] != a["sha256"]:
            sys.exit(f"同名产物内容不同：{a['file']}（ota {hit['source_dir']} sha {hit['sha256'][:12]}… vs "
                     f"seed {a['path']} sha {a['sha256'][:12]}…）——R2 按内容寻址、魔搭按文件名各一套路径，"
                     "混淆会给出坏地址：先改名，或用 --asset 显式指定 key")
        hit["role"] = "both"
        report.append((a["file"], "both",
                       f"key={hit['key']} ← 同名产物同时命中 ota 清单与 seed（{a['path'].parent}）→ role=both：R2 与魔搭都推"))
    assets += extra_seeds

    rows = [plan_row(a, tag, args.dest_dir) for a in assets]
    print(f"# 分发 {args.version}（{tag}）→ R2 {mirror_probe.R2_BASE}｜魔搭 {mirror_probe.MS_REPO}｜GitHub {mirror_probe.GH_REPO}")
    if report:
        print("# 认领清单（--asset 显式优先；其余按「平台+扩展名+角色」在 --seed-dir 里认，认不到/跳过都说明原因）")
        for name, status, detail in report:
            say(name, status, detail)
    for row in rows:
        say(row["file"], row["role"], f"{row['size']:,}B sha256 {row['sha256'][:12]}… → {row['url']}")
    print("# 探活口径：R2 = Content-Length + Cache-Control immutable + Range 0-0 → 206；魔搭 = API 直链 200 非 HTML + Range → 206")

    codes: list[int] = []
    if not args.no_r2:
        codes.append(push_r2(rows, r2_config(), args.apply))
    if not args.no_ms:
        codes.append(push_ms(rows, args.dest_dir, args.apply))
    if args.github and args.apply:
        codes.append(push_github(rows, tag, (args.manifest_out.parent if args.manifest_out else Path("build/dist")) / "gh-assets"))

    if args.manifest_out:
        args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
        doc = {"version": args.version, "build": args.build, "tag": tag, "r2_base": mirror_probe.R2_BASE,
               "ms_repo": mirror_probe.MS_REPO, "dest_dir": args.dest_dir,
               "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               # assets = 离线首装包（dl.json 只读这一块）；ota = 轻量 OTA 包（同一平台两种内容，键会撞，所以分两块）
               "assets": {r["key"]: r for r in rows if r["role"] in ("seed", "both")},
               "ota": {r["key"]: r for r in rows if r["role"] in ("ota", "both")}}
        args.manifest_out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"# 已写 {args.manifest_out}")

    if not args.apply:
        print("# （dry-run）确认无误后加 --apply 真上传；R2 凭据放环境变量或 ops/secrets/r2.env")
        return max(codes, default=0)
    if 1 in codes:
        print("# 有产物没过（看上面 FAIL 行）：修好再跑，别把没传上去的地址写进 manifest")
        return 1
    if 2 in codes:
        print("# 缺凭据，没真传（看上面 SKIP 行）")
        return 2
    print("# 全部就位")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
