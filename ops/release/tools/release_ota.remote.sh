#!/usr/bin/env bash
# 用途：OTA 一键发版：构建 web(zh)、Android cn/global、macOS zh/en、Windows zh/en（windows/scripts/build_win.mjs，同一个 build 号；可改在部署主机上打，见 PAM_WIN_REMOTE）+ Core 安装包 core-src.zip（ops/package_core_src.sh，「装到自己的机器」下载它）
#       → 生成 ota-manifest.json → ops/deploy_group.sh 上传到服务器组每台（单机部署就是那一台）的 ~/.pam/dist/ 并重启 pam-core。
# 用法：ops/release_ota.sh [--apply]（默认只构建并打印部署命令；--apply 才部署）。上传前对 APK 跑 ops/apk_check.sh（aapt2 / apksigner / zip），不过就停。可设 PAM_BUILD 指定 build 号、PAM_OTA_NOTES 写更新说明、HOST（单机部署时的 ssh 别名，默认组配置 HA_SERVERS 里那一台）。
#   PAM_BOOTSTRAP：首次连接种子（逗号或空白分隔的 http(s) 入口），Android（app/build.gradle.kts）和 macOS（build_app.sh）同读这一个变量；
#   不设则取服务器组配置的公网入口 HA_PUBLIC_URLS（ops/bootstrap_seed.sh）；显式设成空（PAM_BOOTSTRAP=）才是两端安装包都不带服务器入口，
#   新装的设备首次打开走分流页（扫码 / 填地址 / 认领）。上传前核对 APK 里确实有这串种子。公开版用 ops/publish_public.sh（恒不带入口）。
#   PAM_DISPLAY_VERSION：用户看到的版本号（发版时由 ops/release_seq.sh next 算出，如 0.3.2），写进 versionName / CFBundleShortVersionString / web 关于页 / manifest；不设就用 VERSION。
#   PAM_WIN_REMOTE：Windows 安装包已在部署主机上用同一 SHA / 版本 / build / 种子构建好并留在那里时，指向那边写出的 windows.json
#     （{sha, version, build, bootstrap, host, dir, files: {windows-zh|windows-en: {file, sha256, size}}}）。本机不打、不传 Windows，
#     manifest 的两条 windows 取 json 里的 file / sha256 / size；sha / 版本 / build / 种子与本次不符就停。只给发版工具用，不能与 --apply 同用（包放进 dist 由发版工具做）。
#   PAM_ANDROID_REMOTE：同上，Android cn / global 两个 APK 已在部署主机上构建、并在那边跑过 ops/apk_check.sh 与种子检查时，指向那边的 android.json
#     （多一项 cert = 签名证书 SHA-256、checks 含 apk_check / seed）；本机不拷、不重复校验 APK，只用本机 debug keystore 核对 cert，manifest 的两条 android 取 json 里的值。
# 需要：JDK 17（默认 /opt/homebrew/opt/openjdk@17）、Android SDK（android/local.properties）、~/.android/debug.keystore（签名固定）、ops/secrets/ha.token（不存在就停，避免生成新密钥覆盖线上）、
#   钥匙串里的 Developer ID 证书（见 macos/scripts/build_app.sh；缺证书就停，不发 ad-hoc 包）。
# 授权继承：Android 固定 ~/.android/debug.keystore + 原 applicationId，覆盖安装保留运行时权限 / 通知 / 无障碍 / 默认助手；
#   macOS 固定 Developer ID + 原 bundle id，DR 不变，TCC 授权沿用。两者都在本脚本里核对，对不上就停。只在本机跑：CI 构建的包不进 OTA 渠道。
set -euo pipefail
[[ -z "${CI:-}${GITHUB_ACTIONS:-}" ]] || { echo "release_ota.sh 只在本机发版机上跑：CI 构建的包签名不受控，不进 OTA 渠道" >&2; exit 2; }
REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOST="${HOST:-}"
PAM_BUILD="${PAM_BUILD:-$(( ($(git -C "${REPO}" log -1 --format=%ct) - 1767225600) / 60 ))}"; [[ "${PAM_BUILD}" -gt 0 ]] || PAM_BUILD=1   # 默认由 HEAD 提交时间推导（2026-01-01 起的分钟数，与 CI 同式）：同一 SHA 恒得同一号才命中 gradle cache；号只增不减的闸在 release_daheng_build.sh（推导值 ≤ 线上就取线上+1，经 PAM_BUILD 传进来），直接跑本脚本没有这道闸
VERSION="${PAM_DISPLAY_VERSION:-$(tr -d '[:space:]' < "${REPO}/VERSION")}"
NOTES="${PAM_OTA_NOTES:-$(git -C "${REPO}" log -1 --format=%s 2>/dev/null || true)}"
# 三端都把这次的版本号和更新说明打进包里（设置 → 关于显示「当前版本」和这版改了什么）
export PAM_DISPLAY_VERSION="${VERSION}" PAM_RELEASE_NOTES="${NOTES}"
OTA="${REPO}/build/ota"
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@17}"
export PAM_HA_TOKEN="${PAM_HA_TOKEN:-${REPO}/ops/secrets/ha.token}"
[[ -s "${PAM_HA_TOKEN}" ]] || { echo "缺 ${PAM_HA_TOKEN}：设 PAM_HA_TOKEN 指向现有的 ha.token（主工作区 ops/secrets/ha.token），不要新生成" >&2; exit 2; }
[[ -f "${REPO}/android/local.properties" ]] || { echo "缺 android/local.properties（sdk.dir）" >&2; exit 2; }
# Android 签名固定本机 debug keystore：不吃外部 PAM_KEYSTORE* 覆盖（gradle 默认值同此）
KEYSTORE="${HOME}/.android/debug.keystore"
[[ -f "${KEYSTORE}" ]] || { echo "缺 ${KEYSTORE}：OTA 包必须用它签名，换 key 会导致覆盖安装失败" >&2; exit 2; }
export PAM_KEYSTORE="${KEYSTORE}" PAM_KEYSTORE_PASSWORD=android PAM_KEY_ALIAS=androiddebugkey PAM_KEY_PASSWORD=android
unset PAM_SIGN_IDENTITY  # macOS 用 build_app.sh 头部的默认 Developer ID
# 首次连接种子：没显式给 PAM_BOOTSTRAP 就取组配置的公网入口（ops/bootstrap_seed.sh）；以前没人设，0.3.8–0.3.9.9 的 Android 包一个入口都没带
PAM_BOOTSTRAP="$("${REPO}/ops/bootstrap_seed.sh")" || { echo "✗ 首次连接种子不合法，停止发版" >&2; exit 2; }
export PAM_BOOTSTRAP
echo "# 首次连接种子：${PAM_BOOTSTRAP:-（空：新装设备首次打开走分流页）}"

echo "# 发版前编译检查"
"${REPO}/ops/verify_build.sh" --quick core android || { echo "✗ 编译检查失败，停止发版" >&2; exit 2; }

echo "# 发版 ${VERSION}+${PAM_BUILD}"
# pamBuild 由 HEAD 提交时间推导（与 CI 同式），保证同一 SHA 恒得同一号，能命中 gradle build cache
PAM_BUILD_FROM_HEAD=$(( ($(git -C "${REPO}" log -1 --format=%ct) - 1767225600) / 60 ))
[[ "${PAM_BUILD_FROM_HEAD}" -gt 0 ]] || PAM_BUILD_FROM_HEAD=1
# 外部指定 PAM_BUILD 时仍然优先使用，但打印警告
if [[ "${PAM_BUILD}" != "${PAM_BUILD_FROM_HEAD}" ]]; then
  echo "# 警告：PAM_BUILD=${PAM_BUILD} != HEAD 推导值 ${PAM_BUILD_FROM_HEAD}，后续构建可能不命中 cache" >&2
fi
(cd "${REPO}/web" && { [[ -d node_modules ]] || npm ci; } && PAM_BUILD="${PAM_BUILD}" npm run -s build:zh && PAM_BUILD="${PAM_BUILD}" npm run -s build:en)  # 关于页的 build 号（中英两份 dist）
(cd "${REPO}/android" && ./gradlew -q -PpamBuild="${PAM_BUILD}" -PpamDisplayVersion="${VERSION}" -PpamNotes="${NOTES}" assembleCnDebug assembleGlobalDebug)
PAM_BUILD="${PAM_BUILD}" "${REPO}/macos/scripts/build_app.sh" --locale zh
PAM_BUILD="${PAM_BUILD}" "${REPO}/macos/scripts/build_app.sh" --locale en
# Windows（NSIS 安装包，交叉构建：macOS 上 electron-builder 自带 wine，Linux 上要 PATH 里有 wine；没有代码签名证书，未签名）：zh 带 web/dist、en 带 web/dist-en，版本 / build / 种子同上。
# 每轮都构建（以后每次发版都带 Windows）；种子和 build 号真的打进包里了才往下走（安装包本身是压缩的，查解包后的 app.asar）
# remote_check <json> windows|android [发版参数…]：部署主机上已构建好的包（PAM_WIN_REMOTE / PAM_ANDROID_REMOTE），核对与本次同 SHA / 版本 / build / 种子、
# 每个包的文件名 / sha256 / 大小像样；android 另核签名证书 = 本机 debug keystore（KEY_SHA）、那边跑过 apk_check 与种子检查。不符就停。
remote_check() {
  local json="$1" kind="$2"; shift 2
  [[ " $* " != *" --apply "* ]] || { echo "PAM_WIN_REMOTE / PAM_ANDROID_REMOTE 不能与 --apply 同用：远端的包由发版工具放进 dist" >&2; exit 2; }
  python3 - "${json}" "${kind}" "$(git -C "${REPO}" rev-parse HEAD)" "${VERSION}" "${PAM_BUILD}" "${PAM_BOOTSTRAP}" "${KEY_SHA:-}" <<'EOF' || { echo "✗ ${json} 与本次发版对不上，停止发版" >&2; exit 2; }
import json, re, sys
j = json.load(open(sys.argv[1]))
kind, sha, ver, build, boot, cert = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5]), sys.argv[6], sys.argv[7]
seeds = lambda s: [u.rstrip("/") for u in re.split(r"[,\s]+", s.strip()) if u]
bad = [f"{k}={j.get(k)!r}≠{want!r}" for k, want in (("sha", sha), ("version", ver), ("build", build)) if j.get(k) != want]
if seeds(j.get("bootstrap", "")) != seeds(boot):
    bad.append(f"bootstrap={j.get('bootstrap')!r}≠{boot!r}")
keys, ext = (("windows-zh", "windows-en"), "exe") if kind == "windows" else (("android-cn", "android-global"), "apk")
for key in keys:
    e = j.get("files", {}).get(key, {})
    if e.get("file") != f"{key}.{ext}" or not re.fullmatch(r"[0-9a-f]{64}", e.get("sha256", "")) or not e.get("size", 0) > 20 << 20:
        bad.append(f"{key}={e!r}")
if kind == "android":
    if not cert or j.get("cert") != cert:
        bad.append(f"cert={j.get('cert')!r}≠debug keystore {cert!r}")
    if not {"apk_check", "seed"} <= set(j.get("checks", [])):
        bad.append(f"checks={j.get('checks')!r}（要有 apk_check、seed）")
if bad:
    sys.exit(f"{kind}.json：" + "；".join(bad))
name = "Windows 安装包" if kind == "windows" else "Android APK（那边已过 apk_check / 种子 / 证书）"
print(f"# {name}在 {j['host']}:~/{j['dir']}（同 SHA / build / 种子，本机不打、不传）：" + "，".join(f"{k} {j['files'][k]['size']} 字节" for k in keys))
EOF
}
WIN_REMOTE="${PAM_WIN_REMOTE:-}"
if [[ -z "${WIN_REMOTE}" ]]; then
WIN_OUT="${REPO}/build/windows"; rm -rf "${WIN_OUT}" && mkdir -p "${WIN_OUT}"
for loc in zh en; do
  PAM_BUILD="${PAM_BUILD}" node "${REPO}/windows/scripts/build_win.mjs" --locale "${loc}" --out "${WIN_OUT}/windows-${loc}.exe"
  asar="${REPO}/windows/release/win-unpacked/resources/app.asar"
  LC_ALL=C grep -a -q -F "\"build\": ${PAM_BUILD}," "${asar}" || { echo "windows-${loc}：app.asar 里的 build-info.json 不是 build ${PAM_BUILD}" >&2; exit 2; }
  for seed in ${PAM_BOOTSTRAP//,/ }; do
    LC_ALL=C grep -a -q -F "\"${seed%/}\"" "${asar}" || { echo "windows-${loc}：app.asar 里没有首次连接种子 ${seed}" >&2; exit 2; }
  done
done
else
  remote_check "${WIN_REMOTE}" windows "$@"
fi

# 核对签名：APK 证书 = debug keystore；.app 的 DR 不是 cdhash（= 证书签名，升级不丢授权）
KEY_SHA="$("${JAVA_HOME}/bin/keytool" -list -v -keystore "${KEYSTORE}" -storepass android -alias androiddebugkey | sed -n 's/^[[:space:]]*SHA256: //p' | tr -d ':' | tr 'A-F' 'a-f')"
APK_REMOTE="${PAM_ANDROID_REMOTE:-}"
if [[ -z "${APK_REMOTE}" ]]; then
SDK="$(sed -n 's/^sdk.dir=//p' "${REPO}/android/local.properties")"
APKSIGNER="$(ls -d "${SDK}"/build-tools/*/apksigner | sort -V | tail -1)"
for apk in cn/debug/app-cn-debug.apk global/debug/app-global-debug.apk; do
  got="$("${APKSIGNER}" verify --print-certs "${REPO}/android/app/build/outputs/apk/${apk}" | sed -n 's/^Signer #1 certificate SHA-256 digest: //p')"
  [[ -n "${KEY_SHA}" && "${got}" == "${KEY_SHA}" ]] || { echo "${apk} 签名证书 ${got} ≠ debug keystore ${KEY_SHA}" >&2; exit 2; }
done
else
  remote_check "${APK_REMOTE}" android "$@"
fi
for app in "Familiar.app" "Familiar Global.app"; do
  dr="$(codesign -dr - "${REPO}/macos/build/open/${app}" 2>/dev/null | sed -n 's/^designated => //p')"
  [[ -n "${dr}" && "${dr}" != *cdhash* ]] || { echo "${app} 不是证书签名（DR: ${dr:-无}），升级后授权会失效；检查钥匙串里的 Developer ID 证书" >&2; exit 2; }
  echo "# ${app} DR: ${dr}"
done

# Linux 包（独立构建后摆进 build/ota 或 build/）在清目录时保留：manifest 按它们在不在写出 linux-zh / linux-en / linux-deb-zh / linux-deb-en
LINUX_SAVE="${OTA}.linux-save"
PRIOR_MANIFEST="${OTA}.prior-manifest.json"
rm -f "${PRIOR_MANIFEST}"
if [[ -f "${OTA}/ota-manifest.json" ]]; then cp -p "${OTA}/ota-manifest.json" "${PRIOR_MANIFEST}"
elif [[ -f "${OTA}/ota-manifest.prev.json" ]]; then cp -p "${OTA}/ota-manifest.prev.json" "${PRIOR_MANIFEST}"
elif [[ -f "${REPO}/dist/ota-manifest.json" ]]; then cp -p "${REPO}/dist/ota-manifest.json" "${PRIOR_MANIFEST}"
fi
rm -rf "${LINUX_SAVE}" && mkdir -p "${LINUX_SAVE}"
for f in linux-zh.AppImage linux-en.AppImage linux-zh.deb linux-en.deb; do
  if [[ -f "${OTA}/${f}" ]]; then cp -p "${OTA}/${f}" "${LINUX_SAVE}/${f}"
  elif [[ -f "${REPO}/build/${f}" ]]; then cp -p "${REPO}/build/${f}" "${LINUX_SAVE}/${f}"
  elif [[ -f "${REPO}/build/linux/${f}" ]]; then cp -p "${REPO}/build/linux/${f}" "${LINUX_SAVE}/${f}"
  fi
done
rm -rf "${OTA}" && mkdir -p "${OTA}"
for f in linux-zh.AppImage linux-en.AppImage linux-zh.deb linux-en.deb; do
  if [[ -f "${LINUX_SAVE}/${f}" ]]; then cp -p "${LINUX_SAVE}/${f}" "${OTA}/${f}"; fi
done
rm -rf "${LINUX_SAVE}"
if [[ -z "${APK_REMOTE}" ]]; then
cp "${REPO}/android/app/build/outputs/apk/cn/debug/app-cn-debug.apk" "${OTA}/android-cn.apk"
cp "${REPO}/android/app/build/outputs/apk/global/debug/app-global-debug.apk" "${OTA}/android-global.apk"
# 装包校验（对要上传的那份拷贝）：aapt2 能解析出包名/versionCode=本次 build、apksigner 通过、zip 完整；不过就不发（避免手机上「解析软件包时出现问题」）
source "${REPO}/ops/apk_check.sh"
apk_check "${OTA}/android-cn.apk" dev.yoli.pam "${PAM_BUILD}" || { echo "android-cn.apk 装包校验失败，不发版" >&2; exit 2; }
apk_check "${OTA}/android-global.apk" dev.yoli.pam.global "${PAM_BUILD}" || { echo "android-global.apk 装包校验失败，不发版" >&2; exit 2; }
# 种子真的打进包里了才发（预构建的 APK 也查：在别的机器上构建时环境变量最容易漏）
"${REPO}/ops/bootstrap_seed.sh" --check "${OTA}/android-cn.apk" "${OTA}/android-global.apk" || { echo "APK 没带首次连接种子，不发版" >&2; exit 2; }
fi
ditto -c -k --sequesterRsrc --keepParent "${REPO}/macos/build/open/Familiar.app" "${OTA}/macos-zh.zip"
ditto -c -k --sequesterRsrc --keepParent "${REPO}/macos/build/open/Familiar Global.app" "${OTA}/macos-en.zip"
[[ -n "${WIN_REMOTE}" ]] || for loc in zh en; do
  cp "${WIN_OUT}/windows-${loc}.exe" "${OTA}/windows-${loc}.exe"
  python3 -c 'import sys; f = open(sys.argv[1], "rb"); sys.exit(0 if f.read(2) == b"MZ" and f.seek(0, 2) > 20 << 20 else 1)' "${OTA}/windows-${loc}.exe" \
    || { echo "windows-${loc}.exe 不是 Windows 可执行文件或小于 20MB，不发版" >&2; exit 2; }
done
# 「装到自己的机器」的 Core 安装包：install_core.sh 从 /v1/app/manifest?platform=core&channel=src 取（不再 git clone 私有仓库）
"${REPO}/ops/package_core_src.sh" "${OTA}/core-src.zip" "${VERSION}+${PAM_BUILD}"
python3 -c 'import sys, zipfile; n = zipfile.ZipFile(sys.argv[1]).namelist(); sys.exit(0 if {"core/pyproject.toml", "core/uv.lock", "core/scripts/install_core.sh", "diary/pyproject.toml"} <= set(n) else 1)' "${OTA}/core-src.zip" \
  || { echo "core-src.zip 缺 core/pyproject.toml、uv.lock、install_core.sh 或 diary，不发版" >&2; exit 2; }

python3 - "${OTA}" "${VERSION}+${PAM_BUILD}" "${PAM_BUILD}" "${NOTES}" "${WIN_REMOTE}" "${APK_REMOTE}" "${PRIOR_MANIFEST}" <<'EOF'
import hashlib, json, sys
from pathlib import Path
d, ver, build, notes = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4]
remote = {}
for p in sys.argv[5:7]:
    if p:
        remote.update(json.load(open(p))["files"])
prior = {}
try:
    doc = json.loads(Path(sys.argv[7]).read_text())
    if isinstance(doc, dict):
        prior = doc
except (OSError, ValueError):
    prior = {}
m = {}
for key in ("android-cn", "android-global", "macos-zh", "macos-en", "windows-zh", "windows-en", "core-src"):
    if key in remote:
        e = remote[key]
        m[key] = {"version": ver, "build": build, "file": e["file"], "sha256": e["sha256"], "size": e["size"], "notes": notes}
        continue
    f = next(d.glob(key + ".*"))
    m[key] = {"version": ver, "build": build, "file": f.name, "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
              "size": f.stat().st_size, "notes": notes}
for key, fname in (("linux-zh", "linux-zh.AppImage"), ("linux-en", "linux-en.AppImage"),
                   ("linux-deb-zh", "linux-zh.deb"), ("linux-deb-en", "linux-en.deb")):
    if key in remote:
        e = remote[key]
        name, sha, size = e["file"], e["sha256"], e["size"]
    elif (d / fname).is_file():
        f = d / fname
        name, sha, size = f.name, hashlib.sha256(f.read_bytes()).hexdigest(), f.stat().st_size
    else:
        continue
    old = prior.get(key)
    if isinstance(old, dict) and old.get("sha256") == sha:
        m[key] = old  # 本轮没有重建的 Linux 包沿用旧条目，不盖本轮 version/build
    else:
        m[key] = {"version": ver, "build": build, "file": name, "sha256": sha, "size": size, "notes": notes}
(d / "ota-manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=1))
EOF
rm -f "${PRIOR_MANIFEST}"
echo "# 产物：${OTA}"
PAM_OTA_DIR="${OTA}" HOST="${HOST}" "${REPO}/ops/deploy_group.sh" "$@"
# 部署成功后把下载页 / 口令页（Cloudflare Worker familiar-site）也发出去：dl.json 指向本轮 ota-manifest.json 里的包。
# 0.3.7 的教训：站点只有手跑 publish_public.sh 才部署，发版后线上还是旧 site.js + ready=false，下载页显示「即将开放」。失败只告警不回滚（Core 已部署且验证过）。
if [[ " $* " == *" --apply "* ]]; then
  PAM_OTA_MANIFEST="${OTA}/ota-manifest.json" "${REPO}/ops/publish_public.sh" --site-only \
    || echo "警告：站点 familiar-site 没部署成功（Core 已部署，不回滚）；手动补：ops/publish_public.sh --site-only" >&2
fi
