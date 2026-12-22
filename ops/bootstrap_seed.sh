#!/usr/bin/env bash
# 用途：发版链的「安装包不带服务器入口」闸门。用户 2026-11-12 定：安装包一律不写服务器入口——包会被转给任何人，带入口就等于把这台服务器交出去
#   （10:23 朋友装了转来的包，直接连进用户的 Core、登记成用户的设备）。新装设备首次打开走分流页；已连过的老设备靠客户端 seedApplies 兜底，不靠包。
# 用法：
#   ops/bootstrap_seed.sh                 打印要打进安装包的入口：恒为空。PAM_BOOTSTRAP 设了非空值就报错停（发版链里谁还在注入入口，当场暴露）
#   ops/bootstrap_seed.sh --check 包…     发版前查本轮的包（.apk / Mac .zip / Windows .exe）：有一个带入口就非零退出。
#                                          Mac 看 Info.plist 的 PamBootstrap、Windows 看 app.asar 里 build-info.json 的 bootstrap，这两项不依赖配置；
#                                          APK 按组配置的公网入口 ∪ PAM_BOOTSTRAP 找 dex 里的入口常量，这台机器上两者都没有时（如部署主机的构建目录）APK 只告警不拦。
#   ops/bootstrap_seed.sh --absent 包…     同 --check，但不知道该查哪些入口时一律不放行。给公开分发（分享页、下载页）用。
#   Windows 要 7z。
# 组配置：ops/secrets/ha_group.env 的 HA_PUBLIC_URLS（路径同 ops/ha_env.sh：PAM_HA_GROUP，或 PAM_HA_TOKEN 所在目录）。
# 需要：bash、python3。不联网、不改任何文件。
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"

group_urls() {
  local group="${PAM_HA_GROUP:-$(dirname "${PAM_HA_TOKEN:-${REPO}/ops/secrets/ha.token}")/ha_group.env}"
  # shellcheck disable=SC1090
  [[ -f "${group}" ]] && (set +eu; source "${group}" >/dev/null 2>&1; printf '%s' "${HA_PUBLIC_URLS:-}")
  return 0
}

seed() {
  [[ -z "$(norm "${PAM_BOOTSTRAP:-}")" ]] || { echo "✗ 安装包一律不写服务器入口，PAM_BOOTSTRAP 不能设值（现在是 ${PAM_BOOTSTRAP}）" >&2; exit 2; }
  echo ""
}

norm() {
  RAW="$1" python3 - <<'PY'
import os, re
from urllib.parse import urlsplit
out = []
for u in re.split(r"[,\s]+", os.environ["RAW"].strip()):
    u = u.rstrip("/")
    if not u:
        continue
    p = urlsplit(u)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise SystemExit(f"首次连接种子必须是无凭据、查询参数或片段的 HTTP(S) 入口：{u}")
    if u not in out:
        out.append(u)
print(",".join(out))
PY
}

if [[ "${1:-}" == "--check" || "${1:-}" == "--absent" ]]; then
  mode="$1"; shift
  [[ $# -gt 0 ]] || { echo "用法：$0 ${mode} 包…" >&2; exit 2; }
  urls="$(norm "$(group_urls),${PAM_BOOTSTRAP:-}")"
  [[ -n "${urls}" || "${mode}" == "--check" ]] || { echo "✗ 不知道该查哪些入口：组配置里没有 HA_PUBLIC_URLS，也没设 PAM_BOOTSTRAP" >&2; exit 2; }
  URLS="${urls}" python3 - "$@" <<'PY'
import json, os, plistlib, re, shutil, struct, subprocess, sys, tempfile, zipfile

urls = [u for u in os.environ["URLS"].split(",") if u]
ENTRY = re.compile(r"https?://[^\s,/]+/?")

def dex_hits(b):
    """dex 里整串只由逗号相连的入口组成的字符串常量（BuildConfig.BOOTSTRAP_URLS）。
    App 内嵌的安装说明、分享页链接（https://<域名>/s）里也有这些域名，那是正文不是入口，不算。"""
    out = set()
    for u in urls:
        i = b.find(u.encode())
        while i >= 0:
            s, e = b.rfind(b"\0", 0, i) + 1, b.find(b"\0", i)
            item = b[s:e if e >= 0 else len(b)]
            for k in (1, 2, 3):  # dex 字符串前是 ULEB128 长度（UTF-16 单元数，入口全是 ASCII 时等于字节数）
                n, shift = 0, 0
                for c in item[:k]:
                    n, shift = n | (c & 0x7F) << shift, shift + 7
                text = item[k:]
                if not item[k - 1:k] or item[k - 1] & 0x80 or not all(c & 0x80 for c in item[:k - 1]):
                    continue
                if n == len(text):
                    parts = text.decode("ascii", "replace").split(",")
                    if all(ENTRY.fullmatch(p) for p in parts) and any(p.rstrip("/") in urls for p in parts):
                        out.add(text.decode("ascii"))
                    break
            i = b.find(u.encode(), i + 1)
    return sorted(out)

def site_urls():
    """官方站点地址（下载页、安装页、分享页用的 BuildConfig.SITE_URL）：不是出厂入口，和组配置里的公网入口同域也不算命中。
    出厂入口（BOOTSTRAP_URLS）另有 release_ota.sh 强制为空兜底。可用 PAM_SITE_URL 换成自己的站点。"""
    site = os.environ.get("PAM_SITE_URL") or "https://familiar.yoliyoli.uk"
    return {site.rstrip("/")}

def apk(path):
    if not urls:
        return None
    z = zipfile.ZipFile(path)
    site = site_urls()
    found = []
    for n in z.namelist():
        if not re.fullmatch(r"classes\d*\.dex", n):
            continue
        for h in dex_hits(z.read(n)):
            if all(p.rstrip("/") in site for p in h.split(",")):
                continue
            found.append(f"{n} 里有入口常量 {h}")
    return found

def mac(path):
    z = zipfile.ZipFile(path)
    plists = [n for n in z.namelist() if re.fullmatch(r"[^/]+\.app/Contents/Info\.plist", n)]
    if not plists:
        return ["包里找不到 *.app/Contents/Info.plist"]
    bad = []
    for n in plists:
        boot = plistlib.loads(z.read(n)).get("PamBootstrap") or []
        if boot:
            bad.append(f"{n} 的 PamBootstrap = {boot}")
    return bad

def asar_files(blob):
    hlen = struct.unpack_from("<I", blob, 12)[0]
    header = json.loads(blob[16:16 + hlen])
    base = 8 + struct.unpack_from("<I", blob, 4)[0]
    def walk(node, prefix):
        for name, e in node.get("files", {}).items():
            p = f"{prefix}{name}"
            if "files" in e:
                yield from walk(e, p + "/")
            elif "offset" in e:
                o = base + int(e["offset"])
                yield p, blob[o:o + int(e["size"])]
    return dict(walk(header, ""))

def exe(path):
    sz = shutil.which("7z") or shutil.which("7za") or shutil.which("7zz")
    if not sz:
        return ["没有 7z，查不了 Windows 安装包"]
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([sz, "x", "-y", f"-o{d}/outer", path, "$PLUGINSDIR/app-64.7z"], check=True, capture_output=True)
        inner = os.path.join(d, "outer", "$PLUGINSDIR", "app-64.7z")
        if not os.path.exists(inner):
            return ["安装包里找不到 $PLUGINSDIR/app-64.7z"]
        subprocess.run([sz, "x", "-y", f"-o{d}/app", inner, "resources/app.asar"], check=True, capture_output=True)
        a = os.path.join(d, "app", "resources", "app.asar")
        if not os.path.exists(a):
            return ["安装包里找不到 resources/app.asar"]
        blob = open(a, "rb").read()
    info = asar_files(blob).get("resources/build-info.json")
    if info is None:
        return ["app.asar 里找不到 resources/build-info.json"]
    boot = json.loads(info).get("bootstrap") or []
    return [f"build-info.json 的 bootstrap = {boot}"] if boot else []

rc = 0
for f in sys.argv[1:]:
    kind = apk if f.endswith(".apk") else mac if f.endswith(".zip") else exe if f.endswith(".exe") else None
    try:
        bad = kind(f) if kind else [f"不认识的包类型（只认 .apk / .zip / .exe）"]
    except Exception as e:  # 包坏了、解不开也算不过
        bad = [f"打不开：{e}"]
    if bad is None:
        print(f"# {os.path.basename(f)}：这台机器上没有组配置，不知道该找哪些入口，APK 没查（发版机上的 --check / --absent 会查）", file=sys.stderr)
    elif bad:
        rc = 2
        for b in bad:
            print(f"✗ {os.path.basename(f)}：{b}", file=sys.stderr)
    else:
        print(f"# {os.path.basename(f)} 不带服务器入口")
sys.exit(rc)
PY
  exit $?
fi
seed
