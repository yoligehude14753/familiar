#!/usr/bin/env bash
# 本地测试版构建：只在本机打包、只落 dist/，不部署、不推仓库、不打 tag。
#
# 用法：
#   bash ops/beta_build.sh                     # 全量：门禁 + 编译检查 + web(zh/en) + macOS(zh/en) + core-src + cli
#   bash ops/beta_build.sh --quick             # 只跑门禁与编译检查，不打包
#   bash ops/beta_build.sh --display 0.6.1-beta.2
#
# 产物：dist/beta-<display>/{BETA_MANIFEST.json, web-zh/, web-en/, Familiar-zh-<ver>.app.zip,
#       Familiar-en-<ver>.app.zip, core-src.zip, CLI 的 npm 包 tgz}
# 版本号：VERSION 保持纯数字（发版规范），display 版本只用于产物文件名与清单。
# build 号：OTA 只比 build 判新旧（Android versionCode、macOS CFBundleVersion、OTA manifest 里存的都是它），与显示版本无关。
# PAM_BUILD 可覆盖；没给就跟发版链路同一式（HEAD 提交时间推导，见 AGENTS.md 不变量 1）。
# 撞号（这个号已被既有产物或 manifest 记录用掉）时自动递增 1 重试；连撞 20 次说明记录本身乱了，直接停不覆盖。
# 撞号判定只看 ops/ci/check_manifest_version.py --check-unique 的退出码：3 = 撞号（递增重试）、1 = 硬错误（直接停）、
# 0 = 放行；不再从中文文案反推语义（文案只用于日志，改文案不会动到分流）。
#
# 退出码：0 = 全部步骤成功；1 = 有步骤失败（清单里会标）；2 = 环境不满足。
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO}" || exit 2

QUICK=0
DISPLAY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --quick) QUICK=1; shift ;;
    --display) DISPLAY="${2:-}"; shift 2 ;;
    --display=*) DISPLAY="${1#--display=}"; shift ;;
    -h|--help) sed -n '2,18p' "$0"; exit 0 ;;  # 2..18 = 上面整段注释（不再顺手把 set -u / REPO= 打出来）
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

VERSION="$(tr -d '[:space:]' < VERSION)"
case "${VERSION}" in
  ""|*[!0-9.]*) echo "VERSION 必须是纯数字点分（当前：${VERSION}）" >&2; exit 2 ;;
esac
[ -n "${DISPLAY}" ] || DISPLAY="${VERSION}-beta.1"
SHA="$(git rev-parse --short=8 HEAD 2>/dev/null || echo unknown)"
OUT="dist/beta-${DISPLAY}"
LOG="build/beta"

# build 号：跟 ops/release_ota.sh、ops/verify_build.sh 同式（HEAD 提交时间 → 2026-01-01 起的分钟数），
# 不用当前分钟数——同一 SHA 每次都得同一个号，缓存才命中（AGENTS.md 不变量 1）。
BUILD="${PAM_BUILD:-$(( ($(git log -1 --format=%ct) - 1767225600) / 60 ))}"
# 号必须是正整数：坏号别进到下面的算术里（set -u 下 [[ abc -gt 0 ]] 只会报一句看不懂的 unbound variable）
case "${BUILD}" in
  ""|*[!0-9]*) echo "PAM_BUILD 必须是正整数 build 号（当前：${BUILD}）" >&2; exit 2 ;;
esac
[ "${BUILD}" -ge 1 ] || BUILD=1
# 防撞号：同一个 build 被两次构建用掉，客户端就分不出新旧（web/src/lib/update.ts、UpdatePolicy.swift、Updater.kt 都比 build）。
# 撞号时 +1 重试并把「哪个号撞了、为什么变成哪个号」打进日志，便于回头审；连撞 20 次说明既有记录本身乱了，
# 直接 exit 1 挡住，不去覆盖别人已发布的产物。号只保在 BUILD 这一处，递增后 export 下去，不留第二套。
BUILD_BUMP_MAX=20
BUILD_BUMP=0
while true; do
  BUILD_GATE_OUT="$(python3 ops/ci/check_manifest_version.py --check-unique --build "${BUILD}" 2>&1)"
  BUILD_GATE_RC=$?
  if [ "${BUILD_GATE_RC}" = "0" ]; then
    [ -z "${BUILD_GATE_OUT}" ] || printf '%s\n' "${BUILD_GATE_OUT}"
    break
  fi
  case "${BUILD_GATE_RC}" in
    3) : ;;   # 撞号：可以递增，下面照旧 +1 重试
    1) # 硬错误：VERSION 段数不对 / 记录 JSON 坏 / 记录里 build 不是整数 / 用法错误——递增解决不了，直接停，
       # 别白转 20 次再报一个看不懂的超限。
       echo "✗ build 防撞号校验报硬错误（VERSION / 记录 / 用法，递增解决不了）：" >&2
       printf '%s\n' "${BUILD_GATE_OUT}" >&2
       exit 2 ;;
    *) # 契约之外的码（argparse 报参数错是 2，脚本自己也保留了）：别拿它当撞号盲递增 20 次
       echo "✗ build 防撞号校验退出码 ${BUILD_GATE_RC}（约定 0=放行 3=撞号 1=硬错误）：" >&2
       printf '%s\n' "${BUILD_GATE_OUT}" >&2
       exit 2 ;;
  esac
  if [ "${BUILD_BUMP}" -ge "${BUILD_BUMP_MAX}" ]; then
    echo "✗ build ${BUILD} 连撞 ${BUILD_BUMP_MAX} 次号：既有记录本身乱了，停止构建以免覆盖已发布产物" >&2
    printf '%s\n' "${BUILD_GATE_OUT}" >&2
    exit 1
  fi
  BUILD_BUMP=$((BUILD_BUMP + 1))
  echo "   ! build ${BUILD} 撞号，因撞号自动递增 ${BUILD} → $((BUILD + 1))（第 ${BUILD_BUMP} 次）；校验输出："
  printf '%s\n' "${BUILD_GATE_OUT}" | sed 's/^/     /'   # 冲突来源与建议号原样留在日志里，事后能对上是谁占了这个号
  BUILD=$((BUILD + 1))
done
export PAM_BUILD="${BUILD}"   # 递增后的号必须传下去：web 的 vite(__PAM_BUILD__) 与 macos/scripts/build_app.sh 都读它

mkdir -p "${OUT}" "${LOG}"

fail=0
declare_status=""
note() { declare_status="${declare_status}$1=$2\n"; }
step() {  # step <名字> <命令...>
  local name="$1"; shift
  echo "── ${name}"
  if "$@" >"${LOG}/${name}.log" 2>&1; then
    echo "   ✓ ${name}"; note "${name}" "ok"
  else
    echo "   ✗ ${name}（见 ${LOG}/${name}.log 末尾）" >&2
    tail -12 "${LOG}/${name}.log" >&2
    note "${name}" "failed"; fail=1
  fi
}

echo "测试版 ${DISPLAY}（VERSION=${VERSION}，build=${BUILD}，HEAD=${SHA}）→ ${OUT}"

# 测试版产物要能自己报出是测试版：不传的话 web 的 version.json 与 Mac App 的「关于」都退回 VERSION（0.6.1），
# 装上看不出这是 beta.6 还是正式版，验机时没法区分。两个脚本都认 PAM_DISPLAY_VERSION（见 web/vite.config.ts、macos/scripts/build_app.sh）。
export PAM_DISPLAY_VERSION="${DISPLAY}"

# ── 1. 门禁（快，先失败）──
if [ -f ops/ci/check_brand.py ]; then
  step brand python3 ops/ci/check_brand.py
else
  step brand bash ops/ci/check_brand.sh
fi
step ratchets bash ops/ci/check_ratchets.sh
# 手册写死的版本号 == VERSION（0.6.1 发版前手册还停在 0.5.1、dl.json 停在 0.3.7：这两处以前没人对）
step docs-version python3 ops/ci/check_docs_version.py
# cli / web 的 package.json 与 macos Info.plist 的版本号 == VERSION（此前三处从改名那轮起一直写着 0.1.0，没人读也没人改）
step manifest-version python3 ops/ci/check_manifest_version.py
# 同一版 VERSION + build 不能被两个产物用掉（发两次同号，OTA 会认不出新旧）：门禁里带上已确定的号再查一次
step manifest-unique python3 ops/ci/check_manifest_version.py --check-unique --build "${BUILD}"
step compileall python3 -m compileall -q core/src diary/src profiles ops scripts
step profiles-open python3 profiles/compile.py --check --profile open
# 其它档需要私有覆盖层补 @inject：缺层时只判结构（--allow-missing-inject），正式发版必须补层
step profiles-all python3 profiles/compile.py --check --all --allow-missing-inject

[ "${QUICK}" = "1" ] && { echo "--quick：跳过打包"; exit "${fail}"; }

# ── 2. web（zh / en）──
if [ ! -d web/node_modules ]; then
  step web-npm-ci bash -c 'cd web && npm ci'
fi
step web-zh bash -c 'cd web && npm run -s build:zh'
step web-en bash -c 'cd web && npm run -s build:en'
# vitest 的产物目录按 locale 分开：zh → web/dist，en → web/dist-en（见 .gitignore 与 package.json 的 build:<locale>）
for lang in zh en; do
  case "${lang}" in zh) src="web/dist" ;; *) src="web/dist-en" ;; esac
  if [ -d "${src}" ]; then
    rm -rf "${OUT}/web-${lang}"; cp -R "${src}" "${OUT}/web-${lang}"
    tar -C "${OUT}/web-${lang}" -czf "pam-web-${lang}-${DISPLAY}.tar.gz" .
    mv "pam-web-${lang}-${DISPLAY}.tar.gz" "${OUT}/"
  else
    echo "   ! ${src} 产物目录没找到，web-${lang} 记为未产出" >&2
    note "web-${lang}-dist" "missing"
  fi
done

# ── 3. macOS（open 档 zh / en；ad-hoc 签名即可）──
for lang in zh en; do
  step "mac-${lang}" bash macos/scripts/build_app.sh --profile open --locale "${lang}"
done
for lang in zh en; do
  case "${lang}" in zh) app="Familiar.app" ;; *) app="Familiar Global.app" ;; esac
  if [ -d "macos/build/open/${app}" ]; then
    ditto -c -k --sequesterRsrc --keepParent "macos/build/open/${app}" "${OUT}/Familiar-${lang}-${DISPLAY}.app.zip"
  else
    echo "   ! macos/build/open/${app} 不存在，跳过 zip" >&2
    note "mac-${lang}-zip" "missing"
  fi
done

# ── 4. Core 安装包 ──
# 测试版必须打工作区（新模块还没提交），发版才用默认的 git archive HEAD
step core-src bash ops/package_core_src.sh "${OUT}/core-src.zip" "${VERSION}+${SHA}" --worktree

# ── 5. CLI 包（不发布，只 pack）──
step cli-pack bash -c "cd cli && npm pack --pack-destination '../${OUT}' >/dev/null"

# ── 6. 清单 ──
{
  echo "{"
  echo "  \"display_version\": \"${DISPLAY}\","
  echo "  \"version\": \"${VERSION}\","
  echo "  \"build\": ${BUILD},"
  echo "  \"git_sha\": \"$(git rev-parse HEAD 2>/dev/null || echo unknown)\","
  echo "  \"branch\": \"$(git branch --show-current 2>/dev/null || echo unknown)\","
  echo "  \"built_at\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\","
  echo "  \"deployed\": false,"
  echo "  \"complete\": $([ \"${fail}\" = \"0\" ] && echo true || echo false),"
  printf '  "steps": {\n'
  printf "${declare_status}" | awk -F= 'NF==2{printf "%s    \"%s\": \"%s\"", (n++?",\n":""), $1, $2} END{printf "\n"}'
  printf '  },\n'
  printf '  "files": [\n'
  first=1
  for f in "${OUT}"/*; do
    [ -f "${f}" ] || continue
    case "$(basename "${f}")" in BETA_MANIFEST.json*) continue ;; esac
    h="$(shasum -a 256 "${f}" | awk '{print $1}')"
    if [ "${first}" = "1" ]; then first=0; else printf ',\n'; fi
    printf '    {"name": "%s", "sha256": "%s", "bytes": %s}' "$(basename "${f}")" "${h}" "$(wc -c < "${f}" | tr -d ' ')"
  done
  printf '\n  ]\n}\n'
} > "${OUT}/BETA_MANIFEST.json.tmp" && mv "${OUT}/BETA_MANIFEST.json.tmp" "${OUT}/BETA_MANIFEST.json"

echo
echo "产物：${OUT}"
ls -1 "${OUT}" | sed 's/^/  /'
[ "${fail}" = "0" ] || { echo "有步骤失败，见 ${LOG}/" >&2; exit 1; }
echo "全部步骤成功（未部署）"
