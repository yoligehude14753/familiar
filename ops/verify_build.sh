#!/usr/bin/env bash
# 用途：发版/推 main 前的编译关卡：Android cn/global release 编译打包 + APK 四项校验（含包名属于 open 档声明的包名）、macOS build_app.sh、Core compileall + pytest、Web npm run build。任何一步失败即停，打印第一个真实错误，exit 1。
# 用法：ops/verify_build.sh [--quick] [android] [macos] [core] [web]（不带参数 = 全部，按此顺序）；可重复运行，日志在 build/verify/<步骤>.log。--quick：core 只跑 compileall，跳过 pytest（供发版前快速检查）。
# 全量（不带 --quick）时本机同时只跑一个（锁 /tmp/pam-verify-full.lock，后来的排队）。
# 需要：Android Studio 自带 jbr、Android SDK build-tools 36.0.0、Command Line Tools、uv、npm（web/node_modules 缺失时自动 npm ci）。注意：校验的是当前工作区（含未提交改动）。
set -uo pipefail

# ---- 参数 ----
REPO="$(cd "$(dirname "$0")/.." && pwd)"
# ---- 工具定位 ----
# uv 由 curl 安装脚本装在 ~/.local/bin（uv 的默认位置），非交互 SSH（heyi、CI）的 PATH 里没有它，
# 而本脚本与它调的子脚本链（ops/ci/check_ratchets.sh 里的 uv run 等）都靠 uv：入口解析一次并前置进 PATH，
# 后面每一层都沿用同一份 PATH，不依赖交互式 profile。
if ! UV_BIN="$(command -v uv)"; then UV_BIN="${HOME}/.local/bin/uv"; fi
if [[ ! -x "${UV_BIN}" ]]; then
  echo "✗ 找不到 uv：PATH 里没有，${HOME}/.local/bin/uv 也不存在。装法：curl -LsSf https://astral.sh/uv/install.sh | sh（默认装到 ~/.local/bin/uv）；已装在别处就把该目录加进 PATH。" >&2
  exit 1
fi
export PATH="$(dirname "${UV_BIN}"):${PATH}"
export JAVA_HOME="${VERIFY_JAVA_HOME:-/Applications/Android Studio.app/Contents/jbr/Contents/Home}"
export APK_BUILD_TOOLS="${APK_BUILD_TOOLS:-${HOME}/Library/Android/sdk/build-tools/36.0.0}"
ANDROID_TASKS=(assembleCnRelease assembleGlobalRelease)
APKS=("cn/release/app-cn-release.apk:dev.yoli.pam" "global/release/app-global-release.apk:dev.yoli.pam.global")
MACOS_ARGS=(--profile open --locale zh)   # build_app.sh 参数：产物在 macos/build/open/<app_name>.app；不带 --profile 会落到环境变量 FAMILIAR_PROFILE
WEB_SCRIPT="build"                  # web/package.json 里的脚本名（= build:zh）
# Core pytest：xdist 按文件分给 worker（同一文件的模块级夹具只起一份）；并行时同机负载高，时延断言按 CI 放宽 3 倍
PYTEST_ARGS=(-q -x -p no:cacheprovider -n auto --dist loadfile)
export PAM_TEST_LAT_SCALE="${PAM_TEST_LAT_SCALE:-3}"
LOG_DIR="${REPO}/build/verify"
QUICK=false

# 解析 --quick
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "--quick" ]]; then QUICK=true; shift; else break; fi
done

# 本机同时只跑一个全量（非 --quick）verify_build：Core pytest + Gradle 一起挤时 pytest 慢 6 倍。锁和 merge_gate 的 Core pytest 共用；没有 lockf（Linux CI）就不加锁
VERIFY_FULL_LOCK="${VERIFY_FULL_LOCK:-/tmp/pam-verify-full.lock}"
if ! ${QUICK} && [[ -z "${PAM_VERIFY_LOCKED:-}" ]] && command -v lockf >/dev/null 2>&1; then
  export PAM_VERIFY_LOCKED=1
  lockf -s -t 0 "${VERIFY_FULL_LOCK}" true || echo "· 另一个全量 verify_build 在跑，排队等锁 ${VERIFY_FULL_LOCK} …"
  exec lockf "${VERIFY_FULL_LOCK}" bash "$0" "$@"
fi

# shellcheck source=ops/apk_check.sh
source "${REPO}/ops/apk_check.sh"
mkdir -p "${LOG_DIR}"

# 失败时打印第一个真实错误（编译器/工具的 error 行），找不到就打印日志尾部
fail() {
  local step="$1" log="$2" first
  first="$(grep -m1 -nE '(^e: |error:|Error:|ERROR|FAILURE:|FAILED|Traceback|^E  )' "${log}" 2>/dev/null || true)"
  echo "✗ ${step} 失败（日志 ${log}）" >&2
  if [[ -n "${first}" ]]; then
    echo "第一个错误：${first}" >&2
    grep -A6 -m1 -E '(^e: |error:|Error:|ERROR|FAILURE:|FAILED|Traceback|^E  )' "${log}" | tail -n +2 | head -6 >&2
  else
    tail -20 "${log}" >&2
  fi
  exit 1
}

run_step() {  # run_step <名字> <命令...>：命令输出进日志，失败即 fail
  local step="$1"; shift
  local log="${LOG_DIR}/${step}.log" t0=${SECONDS}
  echo "▶ ${step}: $*"
  "$@" >"${log}" 2>&1 || fail "${step}" "${log}"
  echo "✓ ${step}（$((SECONDS - t0))s）"
}

step_android() {
  [[ -x "${JAVA_HOME}/bin/java" ]] || { echo "✗ 缺 JDK：${JAVA_HOME}" >&2; exit 1; }
  # APK 校验（apk_check）按配置档核对包名，读 profiles/out/open.json；干净工作树里还没有就编译一次（几毫秒，不联网）
  python3 "${REPO}/profiles/compile.py" --profile open --quiet || { echo "✗ 配置档 open 编译失败" >&2; exit 1; }
  # pamBuild 由 HEAD 提交时间推导（与 CI 同式），保证同一 SHA 恒得同一号，才能命中 build cache
  local pam_build; pam_build=$(( ($(cd "${REPO}" && git log -1 --format=%ct) - 1767225600) / 60 ))
  [[ "${pam_build}" -gt 0 ]] || pam_build=1
  (cd "${REPO}/android" && run_step android-assemble ./gradlew --console=plain -PpamBuild="${pam_build}" "${ANDROID_TASKS[@]}") || exit 1
  local item
  for item in "${APKS[@]}"; do
    # 第 4 个参数是档：包名必须属于该档声明的包名（APKS 里的期望包名是这里的手写值，档声明才是身份的唯一来源）
    apk_check "${REPO}/android/app/build/outputs/apk/${item%%:*}" "${item##*:}" "" open || { echo "✗ android-apk 校验失败" >&2; exit 1; }
  done
}

step_macos() { run_step macos-build "${REPO}/macos/scripts/build_app.sh" "${MACOS_ARGS[@]}"; }

step_core() {
  run_step core-lock-registry bash "${REPO}/ops/ci/check_lock_registry.sh" "${REPO}/core/uv.lock" "${REPO}/diary/uv.lock"
  (cd "${REPO}/core" && run_step core-compileall uv run python -m compileall -q src) || exit 1
  # 只减不增的检查（重复函数、死代码、吞错、契约对账等）：--quick 也跑，几秒内早失败
  run_step core-ratchets bash "${REPO}/ops/ci/check_ratchets.sh" || exit 1
  run_step docs-version python3 "${REPO}/ops/ci/check_docs_version.py" || exit 1
  run_step manifest-version python3 "${REPO}/ops/ci/check_manifest_version.py" || exit 1
  if ${QUICK}; then
    echo "· core-pytest 跳过：--quick 模式"
  elif (cd "${REPO}/core" && uv run python -c 'import pytest' >/dev/null 2>&1); then
    (cd "${REPO}/core" && run_step core-pytest uv run pytest "${PYTEST_ARGS[@]}") || exit 1
  else
    echo "· core-pytest 跳过：环境里没有 pytest"
  fi
}

step_web() {
  run_step web-lock-registry bash "${REPO}/ops/ci/check_lock_registry.sh" "${REPO}/web/package-lock.json"
  if [[ ! -d "${REPO}/web/node_modules" ]]; then
    (cd "${REPO}/web" && run_step web-npm-ci npm ci) || exit 1
  fi
  (cd "${REPO}/web" && run_step web-build npm run -s "${WEB_SCRIPT}") || exit 1
}

STEPS=("$@"); [[ ${#STEPS[@]} -gt 0 ]] || STEPS=(android macos core web)
for s in "${STEPS[@]}"; do
  case "${s}" in
    android|macos|core|web) "step_${s}" ;;
    *) echo "未知步骤：${s}（可选 android macos core web）" >&2; exit 2 ;;
  esac
done
echo "# verify_build 全部通过：${STEPS[*]}"
