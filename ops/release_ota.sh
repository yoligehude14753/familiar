#!/usr/bin/env bash
# 用途：OTA 一键发版：构建 web(zh)、Android cn/global、macOS zh/en、Windows zh/en（windows/scripts/build_win.mjs，同一个 build 号；可改在部署主机上打，见 PAM_WIN_REMOTE）+ Core 安装包 core-src.zip（ops/package_core_src.sh，「装到自己的机器」下载它）
#       → 生成 ota-manifest.json → ops/deploy_group.sh 上传到服务器组每台（单机部署就是那一台）的 ~/.pam/dist/ 并重启 pam-core。
# 用法：ops/release_ota.sh [--apply]（默认只构建并打印部署命令；--apply 才部署）。上传前对 APK 跑 ops/apk_check.sh（aapt2 / apksigner / zip），不过就停。可设 PAM_BUILD 指定 build 号、PAM_OTA_NOTES 写更新说明、HOST（单机部署时的 ssh 别名，默认组配置 HA_SERVERS 里那一台）。
#   安装包一律不写服务器入口（PAM_BOOTSTRAP 恒为空，设了值就停；见 ops/bootstrap_seed.sh）：包会被转给任何人。新装的设备首次打开走分流页（扫码 / 填地址 / 认领）。
#   上传前核对本轮的 APK、Mac zip、Windows exe 里都没有入口，有就不发。
#   PAM_DISPLAY_VERSION：用户看到的版本号（发版时由 ops/release_seq.sh next 算出，如 0.3.2），写进 versionName / CFBundleShortVersionString / web 关于页 / manifest；不设就用 VERSION。
#   PAM_WIN_REMOTE：Windows 安装包已在部署主机上用同一 SHA / 版本 / build / 种子构建好并留在那里时，指向那边写出的 windows.json
#     （{sha, version, build, bootstrap, host, dir, files: {windows-zh|windows-en: {file, sha256, size}}}）。本机不打、不传 Windows，
#     manifest 的两条 windows 取 json 里的 file / sha256 / size；sha / 版本 / build / 种子与本次不符就停。只给发版工具用，不能与 --apply 同用（包放进 dist 由发版工具做）。
#   PAM_ANDROID_REMOTE：同上，Android cn / global 两个 APK 已在部署主机上构建、并在那边跑过 ops/apk_check.sh 与种子检查时，指向那边的 android.json
#     （多一项 cert = 当前发布证书 SHA-256；checks 必须同时含 apk_check / signing_lineage / seed，signing_lineage 表示那边 apk_check 已验过两份 APK 的 v3 签名谱系，
#     缺这项的旧回执一律拒绝、不降级放行）；本机不拷、不重复校验 APK，以 proto/android_signing.json 的唯一当前指纹核对 cert，manifest 的两条 android 取 json 里的值。
# 需要：JDK 17（默认 /opt/homebrew/opt/openjdk@17）、本机构建 Android 时提供 SDK（android/local.properties）与 Gradle 的 PAM_RELEASE_* 签名变量、ops/secrets/ha.token（不存在就停，避免生成新密钥覆盖线上）、
#   钥匙串里的 Developer ID 证书（见 macos/scripts/build_app.sh；缺证书就停，不发 ad-hoc 包）。
# 授权继承：Android 固定 proto/android_signing.json 中的签名指纹与原 applicationId，覆盖安装保留运行时权限 / 通知 / 无障碍 / 默认助手；
#   macOS 固定 Developer ID + 原 bundle id，DR 不变，TCC 授权沿用。两者都在本脚本里核对，对不上就停。只在本机跑：CI 构建的包不进 OTA 渠道。
#   mac 产物在 macos/build/<档>/<app_name>.app（按档隔离）；打包 zip 前用 plutil 断言包里的 bundle id / CFBundleName / CFBundleDisplayName
#   == 配置档声明的值（只验 codesign -dr 只能证明「谁签的」，证明不了「包里是哪一档」），APK 的包名同样要对上配置档声明的包名。
#   --profile <档>（默认 open = 日常线，行为与 0.4.0.8 完全一致）：official-cn / official-global 只构建并把该档四端产物 + Core + Web 按
#     scripts/release_official.py 的文件名放进 build/ota-official/（两档各跑一次、共用同一目录），不生成日常 manifest、不部署、不能与 --apply 同用；
#     之后由 scripts/release_official.py --prepare 生成独立清单 ota-manifest-official.json。官方档的 @inject 值来自 FAMILIAR_OVERLAY_DIR 覆盖层。
set -euo pipefail
[[ -z "${CI:-}${GITHUB_ACTIONS:-}" ]] || { echo "release_ota.sh 只在本机发版机上跑：CI 构建的包签名不受控，不进 OTA 渠道" >&2; exit 2; }
REPO="$(cd "$(dirname "$0")/.." && pwd)"
RELEASE_PROFILE="open"
PASSTHROUGH_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile) RELEASE_PROFILE="${2:-}"; shift 2 ;;
    --profile=*) RELEASE_PROFILE="${1#--profile=}"; shift ;;
    *) PASSTHROUGH_ARGS+=("$1"); shift ;;
  esac
done
set -- ${PASSTHROUGH_ARGS[@]+"${PASSTHROUGH_ARGS[@]}"}
case "${RELEASE_PROFILE}" in
  open) ;;
  official-cn|official-global)
    [[ " $* " != *" --apply "* ]] || { echo "--profile ${RELEASE_PROFILE} 不能与 --apply 同用：正式版走 scripts/release_official.py，不部署日常 OTA" >&2; exit 2; }
    [[ -z "${PAM_WIN_REMOTE:-}${PAM_ANDROID_REMOTE:-}" ]] || { echo "--profile ${RELEASE_PROFILE} 不支持 PAM_WIN_REMOTE / PAM_ANDROID_REMOTE" >&2; exit 2; }
    ;;
  *) echo "--profile 只能是 open / official-cn / official-global（收到 ${RELEASE_PROFILE}）" >&2; exit 2 ;;
esac
export FAMILIAR_PROFILE="${RELEASE_PROFILE}"
# 配置档编译产物与字段读取（唯一身份来源；档没编译过就报错，不拿空值拼路径——空值会拼出 "macos/build//.app" 这种看着成功的错身份）
PROFILE_JSON="${REPO}/profiles/out/${RELEASE_PROFILE}.json"
# 身份只有一个来源：不论哪一档，先把该档编译出来（open 档没有 @inject，成本就是一次 toml 解析）。
# 以前只有正式版分支编译，日常线靠手抄字面量；identity 成为唯一来源后，任何用到 PROFILE_JSON 的分支都必须先有它。
python3 "${REPO}/profiles/compile.py" --profile "${RELEASE_PROFILE}" --quiet \
  || { echo "✗ 配置档 ${RELEASE_PROFILE} 编译失败（检查 FAMILIAR_OVERLAY_DIR 覆盖层）" >&2; exit 2; }
profile_field() { python3 -c 'import json, sys; doc = json.load(open(sys.argv[1])); node = doc
for key in sys.argv[2:]: node = node[key]
print(node)' "${PROFILE_JSON}" "$@"; }
# mac 产物身份断言（M-04）：Info.plist 的 bundle id / CFBundleName / CFBundleDisplayName 必须等于档里该变体声明的值。
# 后面的 codesign -dr 只证明「谁签的」，证明不了「包里是哪一档」：两档同名时旧包被原地替换，DR 照样通过。
# 用法：assert_mac_identity <配置档 json> <mac 变体> <xxx.app 路径>
assert_mac_identity() {
  local json="$1" variant="$2" app="$3" plist want_id want_name key want got
  plist="$3/Contents/Info.plist"
  [[ -f "${plist}" ]] || { echo "mac 产物缺 Info.plist：${app}（先跑 macos/scripts/build_app.sh）" >&2; return 1; }
  want_id="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["mac"][sys.argv[2]]["bundle_id"])' "${json}" "${variant}")" || return 1
  want_name="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["mac"][sys.argv[2]]["app_name"])' "${json}" "${variant}")" || return 1
  for key in CFBundleIdentifier CFBundleName CFBundleDisplayName; do
    if [[ "${key}" == CFBundleIdentifier ]]; then want="${want_id}"; else want="${want_name}"; fi
    got="$(plutil -extract "${key}" raw "${plist}" 2>/dev/null || true)"
    [[ "${got}" == "${want}" ]] || { echo "mac 产物身份与配置档不一致：${app} 的 ${key} 是「${got:-读不出}」，档 $(basename "${json}" .json) 的 mac.${variant} 声明的是「${want}」" >&2; return 1; }
  done
  echo "# mac 身份 OK ${app##*/}: CFBundleIdentifier=${want_id} CFBundleName=CFBundleDisplayName=${want_name}"
}
# 日常线（open 档）的 mac 产物路径：macos/build/<档>/<app_name>.app（按档隔离，见 macos/scripts/build_app.sh）
mac_app_path() { python3 -c 'import json, sys; print(sys.argv[2] + "/" + json.load(open(sys.argv[1]))["mac"][sys.argv[3]]["app_name"] + ".app")' "${PROFILE_JSON}" "${REPO}/macos/build/${RELEASE_PROFILE}" "$1"; }
# 日常线的构建配置文件仍是 ops/secrets/familiar.env（Android 的 Gradle 只认 FAMILIAR_ENV_FILE / 覆盖层 / profiles/out，显式传给它，四端同一份）
if [[ "${RELEASE_PROFILE}" == open && -z "${FAMILIAR_ENV_FILE:-}" ]]; then
  for daily_env_file in "${REPO}/ops/secrets/familiar.env" "${HOME}/Documents/personal-ai-muse/ops/secrets/familiar.env"; do
    [[ -f "${daily_env_file}" ]] && { export FAMILIAR_ENV_FILE="${daily_env_file}"; break; }
  done
fi
HOST="${HOST:-}"
PAM_BUILD="${PAM_BUILD:-$(( ($(git -C "${REPO}" log -1 --format=%ct) - 1767225600) / 60 ))}"; [[ "${PAM_BUILD}" -gt 0 ]] || PAM_BUILD=1   # 默认由 HEAD 提交时间推导（2026-01-01 起的分钟数，与 CI 同式）：同一 SHA 恒得同一号才命中 gradle cache；号只增不减的闸在 release_daheng_build.sh（推导值 ≤ 线上就取线上+1，经 PAM_BUILD 传进来），直接跑本脚本没有这道闸
VERSION="${PAM_DISPLAY_VERSION:-$(tr -d '[:space:]' < "${REPO}/VERSION")}"
NOTES="${PAM_OTA_NOTES:-$(git -C "${REPO}" log -1 --format=%s 2>/dev/null || true)}"
# 三端都把这次的版本号和更新说明打进包里（设置 → 关于显示「当前版本」和这版改了什么）
export PAM_DISPLAY_VERSION="${VERSION}" PAM_RELEASE_NOTES="${NOTES}"
OTA="${REPO}/build/ota"
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@17}"
export PAM_HA_TOKEN="${PAM_HA_TOKEN:-${REPO}/ops/secrets/ha.token}"
[[ "${RELEASE_PROFILE}" != open || -s "${PAM_HA_TOKEN}" ]] || { echo "缺 ${PAM_HA_TOKEN}：设 PAM_HA_TOKEN 指向现有的 ha.token（主工作区 ops/secrets/ha.token），不要新生成" >&2; exit 2; }
APK_REMOTE="${PAM_ANDROID_REMOTE:-}"
VERIFY_STEPS=(core)
if [[ -z "${APK_REMOTE}" ]]; then
  [[ -f "${REPO}/android/local.properties" ]] || { echo "缺 android/local.properties（sdk.dir）" >&2; exit 2; }
  SDK="$(sed -n 's/^sdk\.dir=//p' "${REPO}/android/local.properties")"
  [[ -n "${SDK}" ]] || { echo "android/local.properties 缺 sdk.dir" >&2; exit 2; }
  APK_BUILD_TOOLS="${APK_BUILD_TOOLS:-$(ls -d "${SDK}"/build-tools/*/apksigner | sort -V | tail -1)}"
  export APK_BUILD_TOOLS="${APK_BUILD_TOOLS%/apksigner}"
  VERIFY_STEPS+=(android)
fi
source "${REPO}/ops/apk_check.sh"
unset PAM_SIGN_IDENTITY  # macOS 用 build_app.sh 头部的默认 Developer ID
PAM_BOOTSTRAP="$("${REPO}/ops/bootstrap_seed.sh")" || { echo "✗ 发版环境里还在注入服务器入口，停止发版" >&2; exit 2; }
export PAM_BOOTSTRAP
echo "# 发版前编译检查"
"${REPO}/ops/verify_build.sh" --quick "${VERIFY_STEPS[@]}" || { echo "✗ 编译检查失败，停止发版" >&2; exit 2; }

echo "# 发版 ${VERSION}+${PAM_BUILD}"
# pamBuild 由 HEAD 提交时间推导（与 CI 同式），保证同一 SHA 恒得同一号，能命中 gradle build cache
PAM_BUILD_FROM_HEAD=$(( ($(git -C "${REPO}" log -1 --format=%ct) - 1767225600) / 60 ))
[[ "${PAM_BUILD_FROM_HEAD}" -gt 0 ]] || PAM_BUILD_FROM_HEAD=1
# 外部指定 PAM_BUILD 时仍然优先使用，但打印警告
if [[ "${PAM_BUILD}" != "${PAM_BUILD_FROM_HEAD}" ]]; then
  echo "# 警告：PAM_BUILD=${PAM_BUILD} != HEAD 推导值 ${PAM_BUILD_FROM_HEAD}，后续构建可能不命中 cache" >&2
fi
if [[ "${RELEASE_PROFILE}" != open ]]; then
  # 正式版：版本号、身份、出厂入口全部取自配置档（PAM_DISPLAY_VERSION / PAM_BOOTSTRAP 不再覆盖档里的值）
  unset PAM_DISPLAY_VERSION PAM_BOOTSTRAP
  if [[ "${RELEASE_PROFILE}" == official-cn ]]; then
    OFFICIAL_LANG=zh; OFFICIAL_ANDROID=cn; OFFICIAL_GRADLE_TASK=assembleCnRelease; OFFICIAL_INSTALLER=FamiliarOfficial; OFFICIAL_WEB_DIST="${REPO}/web/dist"
  else
    OFFICIAL_LANG=en; OFFICIAL_ANDROID=global; OFFICIAL_GRADLE_TASK=assembleGlobalRelease; OFFICIAL_INSTALLER=FamiliarOfficialGlobal; OFFICIAL_WEB_DIST="${REPO}/web/dist-en"
  fi
  OFFICIAL_VERSION="$(profile_field version_base "${OFFICIAL_LANG}")$(profile_field version_suffix "${OFFICIAL_LANG}")"
  OFFICIAL_APP_ID="$(profile_field android "${OFFICIAL_ANDROID}" app_id)"
  OFFICIAL_MAC_APP="$(mac_app_path "${OFFICIAL_LANG}")"   # 带档的路径：macos/build/<档>/<app_name>.app
  OFFICIAL_OUT="${REPO}/build/ota-official"; mkdir -p "${OFFICIAL_OUT}"
  echo "# 正式版 ${RELEASE_PROFILE} ${OFFICIAL_VERSION}+${PAM_BUILD} → ${OFFICIAL_OUT}"
  (cd "${REPO}/web" && { [[ -d node_modules ]] || npm ci; } && PAM_BUILD="${PAM_BUILD}" npm run -s "build:${OFFICIAL_LANG}")
  (cd "${REPO}/android" && ./gradlew -q -PpamProfile="${RELEASE_PROFILE}" -PpamBuild="${PAM_BUILD}" -PpamNotes="${NOTES}" "${OFFICIAL_GRADLE_TASK}")
  PAM_BUILD="${PAM_BUILD}" "${REPO}/macos/scripts/build_app.sh" --profile "${RELEASE_PROFILE}" --locale "${OFFICIAL_LANG}"
  OFFICIAL_WIN_EXE="${OFFICIAL_OUT}/${OFFICIAL_INSTALLER}-Setup-${OFFICIAL_LANG}-${OFFICIAL_VERSION}.exe"
  PAM_BUILD="${PAM_BUILD}" node "${REPO}/windows/scripts/build_win.mjs" --profile "${RELEASE_PROFILE}" --locale "${OFFICIAL_LANG}" --out "${OFFICIAL_WIN_EXE}"
  LC_ALL=C grep -a -q -F "\"build\": ${PAM_BUILD}," "${REPO}/windows/release/win-unpacked/resources/app.asar" || { echo "${RELEASE_PROFILE}：app.asar 里的 build-info.json 不是 build ${PAM_BUILD}" >&2; exit 2; }
  OFFICIAL_APK="${OFFICIAL_OUT}/android-${RELEASE_PROFILE}-${OFFICIAL_VERSION}.apk"
  cp "${REPO}/android/app/build/outputs/apk/${OFFICIAL_ANDROID}/release/app-${OFFICIAL_ANDROID}-release.apk" "${OFFICIAL_APK}"
  apk_check "${OFFICIAL_APK}" "${OFFICIAL_APP_ID}" "${PAM_BUILD}" "${RELEASE_PROFILE}" || { echo "${OFFICIAL_APK##*/} 装包校验失败" >&2; exit 2; }
  assert_mac_identity "${PROFILE_JSON}" "${OFFICIAL_LANG}" "${OFFICIAL_MAC_APP}" || { echo "${OFFICIAL_MAC_APP##*/} 身份与配置档不一致，不发版" >&2; exit 2; }
  dr="$(codesign -dr - "${OFFICIAL_MAC_APP}" 2>/dev/null | sed -n 's/^designated => //p')"
  [[ -n "${dr}" && "${dr}" != *cdhash* ]] || { echo "${OFFICIAL_MAC_APP##*/} 不是证书签名（DR: ${dr:-无}）" >&2; exit 2; }
  ditto -c -k --sequesterRsrc --keepParent "${OFFICIAL_MAC_APP}" "${OFFICIAL_OUT}/Familiar-official-${OFFICIAL_LANG}-${OFFICIAL_VERSION}.app.zip"
  FAMILIAR_PROFILE_JSON="${PROFILE_JSON}" "${REPO}/ops/package_core_src.sh" "${OFFICIAL_OUT}/core-${RELEASE_PROFILE}-${OFFICIAL_VERSION}.zip" "${OFFICIAL_VERSION}+${PAM_BUILD}"
  tar -C "${OFFICIAL_WEB_DIST}" -czf "${OFFICIAL_OUT}/web-official-${OFFICIAL_LANG}-${OFFICIAL_VERSION}.tar.gz" .
  echo "# ${RELEASE_PROFILE} 产物已放进 ${OFFICIAL_OUT}；两档都跑完后："
  echo "  python3 scripts/release_official.py --version ${OFFICIAL_VERSION} --ref $(git -C "${REPO}" rev-parse HEAD) --artifacts ${OFFICIAL_OUT} --prepare"
  exit 0
fi
(cd "${REPO}/web" && { [[ -d node_modules ]] || npm ci; } && PAM_BUILD="${PAM_BUILD}" npm run -s build:zh && PAM_BUILD="${PAM_BUILD}" npm run -s build:en)  # 关于页的 build 号（中英两份 dist）
[[ -n "${APK_REMOTE}" ]] || (cd "${REPO}/android" && ./gradlew -q -PpamBuild="${PAM_BUILD}" -PpamDisplayVersion="${VERSION}" -PpamNotes="${NOTES}" assembleCnRelease assembleGlobalRelease)
PAM_BUILD="${PAM_BUILD}" "${REPO}/macos/scripts/build_app.sh" --locale zh
PAM_BUILD="${PAM_BUILD}" "${REPO}/macos/scripts/build_app.sh" --locale en
# Windows（NSIS 安装包，交叉构建：macOS 上 electron-builder 自带 wine，Linux 上要 PATH 里有 wine；没有代码签名证书，未签名）：zh 带 web/dist、en 带 web/dist-en，版本 / build / 种子同上。
# 每轮都构建（以后每次发版都带 Windows）；build 号真的打进包里了才往下走（安装包本身是压缩的，查解包后的 app.asar）
# remote_check <json> windows|android [发版参数…]：部署主机上已构建好的包（PAM_WIN_REMOTE / PAM_ANDROID_REMOTE），核对与本次同 SHA / 版本 / build / 种子、
# 每个包的文件名 / sha256 / 大小像样；android 另核签名证书 = 仓库登记的当前发布指纹（KEY_SHA），回执 checks 必须含 apk_check / signing_lineage / seed
# （旧回执缺 signing_lineage 一律拒绝）。不符就停。
remote_check() {
  local json="$1" kind="$2"; shift 2
  [[ " $* " != *" --apply "* ]] || { echo "PAM_WIN_REMOTE / PAM_ANDROID_REMOTE 不能与 --apply 同用：远端的包由发版工具放进 dist" >&2; exit 2; }
  local KEY_SHA=""
  if [[ "${kind}" == android ]]; then
    KEY_SHA="$(profile_cert_fingerprints)" || exit 2
    [[ "${KEY_SHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "Android 发布必须登记唯一的 SHA-256 证书指纹" >&2; exit 2; }
  fi
  python3 - "${json}" "${kind}" "$(git -C "${REPO}" rev-parse HEAD)" "${VERSION}" "${PAM_BUILD}" "${PAM_BOOTSTRAP}" "${KEY_SHA}" <<'EOF' || { echo "✗ ${json} 与本次发版对不上，停止发版" >&2; exit 2; }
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
    if kind == "android" and "cert" in e and e["cert"] != cert:
        bad.append(f"{key} cert={e['cert']!r}≠{cert!r}")
if kind == "android":
    if j.get("cert") != cert:
        bad.append(f"cert={j.get('cert')!r}≠{cert!r}")
    if not {"apk_check", "seed", "signing_lineage"} <= set(j.get("checks", [])):
        bad.append(f"checks={j.get('checks')!r}（要有 apk_check、signing_lineage、seed）")
if bad:
    sys.exit(f"{kind}.json：" + "；".join(bad))
name = "Windows 安装包" if kind == "windows" else "Android APK（那边已过 apk_check / v3 签名谱系 / 种子 / 证书）"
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
done
else
  remote_check "${WIN_REMOTE}" windows "$@"
fi

# 本机包在复制到 OTA 目录后由 apk_check 验签（含 v3 签名谱系），远端包在构建端逐一验签并写回执，此处核对回执
# （checks 必须有 signing_lineage：缺了说明构建端没验谱系，按旧回执拒绝）。
if [[ -n "${APK_REMOTE}" ]]; then
  remote_check "${APK_REMOTE}" android "$@"
fi
for loc in zh en; do
  mac_app="$(mac_app_path "${loc}")"
  # 身份先于签名：包是谁签的对，包里是哪一档不对，一样是发错产品（M-04 的另一面）
  assert_mac_identity "${PROFILE_JSON}" "${loc}" "${mac_app}" || { echo "${mac_app##*/} 身份与配置档不一致，不发版" >&2; exit 2; }
  dr="$(codesign -dr - "${mac_app}" 2>/dev/null | sed -n 's/^designated => //p')"
  [[ -n "${dr}" && "${dr}" != *cdhash* ]] || { echo "${mac_app##*/} 不是证书签名（DR: ${dr:-无}），升级后授权会失效；检查钥匙串里的 Developer ID 证书" >&2; exit 2; }
  echo "# ${mac_app##*/} DR: ${dr}"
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
cp "${REPO}/android/app/build/outputs/apk/cn/release/app-cn-release.apk" "${OTA}/android-cn.apk"
cp "${REPO}/android/app/build/outputs/apk/global/release/app-global-release.apk" "${OTA}/android-global.apk"
# 装包校验（对要上传的那份拷贝）：aapt2 能解析出包名/versionCode=本次 build、包名属于本档声明的包名、apksigner 通过、
# 证书指纹在 proto/android_signing.json 里（apk_check.sh 里比对）、zip 完整；不过就不发（避免手机上「解析软件包时出现问题」）
apk_check "${OTA}/android-cn.apk" dev.yoli.pam "${PAM_BUILD}" "${RELEASE_PROFILE}" || { echo "android-cn.apk 装包校验失败，不发版" >&2; exit 2; }
apk_check "${OTA}/android-global.apk" dev.yoli.pam.global "${PAM_BUILD}" "${RELEASE_PROFILE}" || { echo "android-global.apk 装包校验失败，不发版" >&2; exit 2; }
fi
for loc in zh en; do
  ditto -c -k --sequesterRsrc --keepParent "$(mac_app_path "${loc}")" "${OTA}/macos-${loc}.zip"
done
[[ -n "${WIN_REMOTE}" ]] || for loc in zh en; do
  cp "${WIN_OUT}/windows-${loc}.exe" "${OTA}/windows-${loc}.exe"
  python3 -c 'import sys; f = open(sys.argv[1], "rb"); sys.exit(0 if f.read(2) == b"MZ" and f.seek(0, 2) > 20 << 20 else 1)' "${OTA}/windows-${loc}.exe" \
    || { echo "windows-${loc}.exe 不是 Windows 可执行文件或小于 20MB，不发版" >&2; exit 2; }
done
# 本轮在本机的包里有一个带服务器入口就不发（部署主机上打的包由 remote_check 核对 bootstrap 为空、那边也跑过 --check）
pkgs=(); for f in "${OTA}"/android-*.apk "${OTA}"/macos-*.zip "${OTA}"/windows-*.exe; do [[ -f "${f}" ]] && pkgs+=("${f}"); done
"${REPO}/ops/bootstrap_seed.sh" --check "${pkgs[@]}" || { echo "✗ 安装包里有服务器入口，不发版" >&2; exit 2; }
# 「装到自己的机器」的 Core 安装包：install_core.sh 从 /v1/app/manifest?platform=core&channel=src 取（不再 git clone 私有仓库）
"${REPO}/ops/package_core_src.sh" "${OTA}/core-src.zip" "${VERSION}+${PAM_BUILD}"
python3 -c 'import sys, zipfile; n = zipfile.ZipFile(sys.argv[1]).namelist(); sys.exit(0 if {"core/pyproject.toml", "core/uv.lock", "core/scripts/install_core.sh", "diary/pyproject.toml"} <= set(n) else 1)' "${OTA}/core-src.zip" \
  || { echo "core-src.zip 缺 core/pyproject.toml、uv.lock、install_core.sh 或 diary，不发版" >&2; exit 2; }

# manifest 主 url = Cloudflare R2 的内容寻址直链（https://dl.familiar.yoliyoli.uk/v1/app/i/<sha16>/<file>，地址真源见 ops/mirror_probe.py 的 r2_url）。
# 以前这里写的是国内下载口 mirror（HA_CN_DL_URL → 59.110.42.197:28811）：那台是隧道回源的冷缓存口，开源版切流后停掉，
# 轻量 OTA 包改由 ops/publish_dist.py 直接推到 R2，客户端只认 R2 主链。这里只写地址、不探测（新包这时还没推上去，404 是正常的），
# 部署后再用 mirror_probe.py sources 严格核一遍。
python3 - "${OTA}" "${VERSION}+${PAM_BUILD}" "${PAM_BUILD}" "${NOTES}" "${WIN_REMOTE}" "${APK_REMOTE}" "${REPO}/ops" "${PRIOR_MANIFEST}" <<'EOF'
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[7])
import mirror_probe
d, ver, build, notes = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4]
remote = {}
for p, keys in ((sys.argv[5], ("windows-zh", "windows-en")), (sys.argv[6], ("android-cn", "android-global"))):
    if p:
        files = json.load(open(p))["files"]
        remote.update((key, files[key]) for key in keys)
prior = {}
try:
    doc = json.loads(Path(sys.argv[8]).read_text())
    if isinstance(doc, dict):
        prior = doc
except (OSError, ValueError):
    prior = {}
m = {}
for key in ("android-cn", "android-global", "macos-zh", "macos-en", "windows-zh", "windows-en", "core-src"):
    if key in remote:
        e = remote[key]
        name, sha, size = e["file"], e["sha256"], e["size"]
    else:
        f = next(d.glob(key + ".*"))
        name, sha, size = f.name, hashlib.sha256(f.read_bytes()).hexdigest(), f.stat().st_size
    m[key] = {"version": ver, "build": build, "file": name, "sha256": sha, "size": size, "notes": notes,
              "url": mirror_probe.r2_url(name, sha)}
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
        m[key] = {"version": ver, "build": build, "file": name, "sha256": sha, "size": size, "notes": notes,
                  "url": mirror_probe.r2_url(name, sha)}
(d / "ota-manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=1))
EOF
rm -f "${PRIOR_MANIFEST}"
# 若已核验的 dl.json（或 PAM_DL_JSON）已就位且中文渠道 64 位 SHA-256 与本轮 ota-manifest.json 完全一致，挂接国内魔搭 OTA 镜像（SHA 不同或渠道缺失则自动剥离旧镜像）
DL_JSON="${PAM_DL_JSON:-${REPO}/site/public/_site/dl.json}"
if [[ -f "${DL_JSON}" ]]; then
  python3 "${REPO}/ops/attach_cn_mirrors.py" --manifest "${OTA}/ota-manifest.json" --dl-json "${DL_JSON}" --write
fi
echo "# 产物：${OTA}"
PAM_OTA_DIR="${OTA}" HOST="${HOST}" "${REPO}/ops/deploy_group.sh" "$@"
# 部署后严格核对一遍主链（R2 要 200 + immutable 缓存头 + Range 0-0 → 206）：包还没推上去就 FAIL。只告警不回滚，Core 已经上去了
if [[ " $* " == *" --apply "* ]]; then
  python3 "${REPO}/ops/mirror_probe.py" sources "${OTA}/ota-manifest.json" \
    || echo "警告：R2 / 魔搭 主链核对没过（看上面 FAIL 行）：先跑 python3 ops/publish_dist.py --ota-dir ${OTA} --seed-dir build/public --version ${VERSION} --apply 推包，下发的 /v1/app/manifest 会指向没推上去的地址" >&2
fi
# 部署成功后把下载页 / 口令页（Cloudflare Worker familiar-site）也发出去：dl.json 只写离线首装包，来源是
# ops/publish_dist.py 落的 build/dist/dist-manifest.json（**不是**本轮 ota-manifest.json，那是轻量 OTA 包，不许混进下载页）。
# 所以分发顺序是：ops/release_ota.sh --apply → ops/publish_dist.py --apply（R2 + 魔搭）→ 再跑本步或 publish_public.sh --site-only。
# 0.3.7 的教训：站点只有手跑 publish_public.sh 才部署，发版后线上还是旧 site.js + ready=false，下载页显示「即将开放」。失败只告警不回滚（Core 已部署且验证过）。
if [[ " $* " == *" --apply "* ]]; then
  PAM_DIST_MANIFEST="${PAM_DIST_MANIFEST:-${REPO}/build/dist/dist-manifest.json}" "${REPO}/ops/publish_public.sh" --site-only \
    || echo "警告：站点 familiar-site 没部署成功（Core 已部署，不回滚）；手动补：ops/publish_public.sh --site-only" >&2
  # 站点刷新 dl.json 后再核一次同 SHA 魔搭镜像；若清单内容有变化，按 deploy_group 同口径解析主机与 PAM_REMOTE_HOME 原子同步
  if [[ -f "${DL_JSON}" ]]; then
    _before="$(shasum -a 256 "${OTA}/ota-manifest.json" | awk '{print $1}')"
    python3 "${REPO}/ops/attach_cn_mirrors.py" --manifest "${OTA}/ota-manifest.json" --dl-json "${DL_JSON}" --write
    _after="$(shasum -a 256 "${OTA}/ota-manifest.json" | awk '{print $1}')"
    if [[ "${_before}" != "${_after}" ]]; then
      _sync_host="${HOST:-$(REPO="${REPO}" bash -c 'source "${REPO}/ops/ha_env.sh" >/dev/null; echo "${HA_FIRST_HOST}"' 2>/dev/null || true)}"
      _remote_home="${PAM_REMOTE_HOME:-~/.pam}"
      if [[ -n "${_sync_host}" ]]; then
        ssh -o BatchMode=yes -o ConnectTimeout=15 "${_sync_host}" \
          "cat > ${_remote_home}/dist/ota-manifest.json.tmp && mv ${_remote_home}/dist/ota-manifest.json.tmp ${_remote_home}/dist/ota-manifest.json" \
          < "${OTA}/ota-manifest.json" \
          || echo "警告：同步更新后的 ota-manifest.json（含魔搭镜像）到 ${_sync_host} 失败" >&2
      fi
    fi
  fi
fi
