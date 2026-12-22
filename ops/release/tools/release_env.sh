#!/bin/bash
# 干什么：发版脚本共用环境——**主机 Profile 的唯一解析层**（PAM_BUILD_PROFILE，见下）、显式 PATH（tools/bin 的 rsync 包装自动加 --timeout=120、gh、fnm 的 node/npm、homebrew、Android SDK、JDK 17）、git 走 gh 凭证、失败时一行写清首个错误、预检。
# 怎么跑：其它脚本一律 source 本文件（相对脚本自身，任意 cwd 都成立）：
#           source "$(dirname "${BASH_SOURCE[0]}")/release_env.sh"          # 同目录
#           source "$(dirname "$0")/../release/tools/release_env.sh"        # 上一层（ops/monitor 之类）
#         auto/now source 后调 release_load_config；bash release_env.sh --check 查看配置，--apply 仅幂等写本机配置，不发版。
# 需要：gh 已登录（钥匙串）；cron 下钥匙串不可读，所以发版必须由 LaunchAgent（gui 会话）触发。

# ═════════ 主机 Profile（Phase 2 §3.2）：全仓唯一的主机构建 / 测试机解析点 ═════════
# 取值：heyi（默认，当前构建 / 测试主机）| daheng（已物理离线，留作回切）。非法值直接退出 2，不静默回落。
# 约定：远端路径一律写成**远端主机上的绝对路径**（从 PAM_REMOTE_HOME 起），本地不 ssh 探测、不本地展开；
#       需要前缀时由调用方拼，不再有 "~/$X" 这种半截路径（bash 双引号里 ~ 不展开，踩过一次）。
# 兼容：旧的覆盖变量仍然优先（先读环境变量，没设才落到 profile）：DAHENG、REMOTE_HOST、HEYI_HOST、REMOTE_REPO、
#       ANDROID_SDK、REMOTE_CHROME、REMOTE_BUILD。它们不是第二层壳，只是各脚本自己那行的 "${X:-…}" 默认值来源换成了 profile。
PAM_BUILD_PROFILE="${PAM_BUILD_PROFILE:-heyi}"
case "$PAM_BUILD_PROFILE" in
  heyi)
    # 实测 2026-12-14，ssh heyi-far 只读探测（which node npm java; ls ~/android-sdk; ls /usr/lib/jvm; ~/.cache/ms-playwright; nproc）
    PAM_BUILD_HOST="heyi-far"                             # ~/.ssh/config 别名
    PAM_REMOTE_HOME="/home/ai"                            # 远端家目录（heyi 上 echo HOME 实测得 /home/ai）
    PAM_REMOTE_REPO="$PAM_REMOTE_HOME/work/fg-wts/v2"     # 远端仓库（实测已检出 feat/dual-edition）
    PAM_REMOTE_BUILD_ROOT="$PAM_REMOTE_HOME/pam-build"    # 构建产物根（APK / Windows / notes-*.txt / 日志）；**目录待建**，集成时 mkdir -p
    PAM_NODE_BIN="/usr/bin"                               # 实测 node v22.22.2 / npm 10.9.7（heyi 没有 daheng 那份 tools/node）
    PAM_ANDROID_SDK="$PAM_REMOTE_HOME/android-sdk"        # 实测 platforms android-34 / android-36，build-tools 35.0.0 / 36.0.0
    PAM_REMOTE_JDK="$PAM_REMOTE_HOME/jdk17"               # 实测 Temurin 17.0.21+9（/usr/lib/jvm 只有 8 和 11，别用）
    PAM_REMOTE_CHROME="$PAM_REMOTE_HOME/.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell"   # 实测 Chrome for Testing 156.0.8078.4
    ;;
  daheng)
    # 主机已物理离线，无法实测：下面全部取自仓库里正在用的脚本（remote_test.sh 的 REMOTE_PATH、release_daheng_build.sh 的 B/tools、
    # daheng_android.sh 头注释），只在回切时用；家目录 /home/ai 按账号 ai 的默认值推定（当年远端一律写 ~/…，没有绝对路径可核）。
    PAM_BUILD_HOST="ai@192.168.199.118"                   # 局域网直连（不走 ssh config 的 ProxyJump）
    PAM_REMOTE_HOME="/home/ai"
    PAM_REMOTE_REPO="$PAM_REMOTE_HOME/pam-android-build/repo"   # 原 REMOTE_REPO 默认 pam-android-build/repo
    PAM_REMOTE_BUILD_ROOT="$PAM_REMOTE_HOME/pam-android-build"
    PAM_NODE_BIN="$PAM_REMOTE_HOME/pam-android-build/tools/node/bin"   # node v24（remote_test.sh 注释）
    PAM_ANDROID_SDK="$PAM_REMOTE_HOME/pam-android-build/tools/sdk"
    PAM_REMOTE_JDK="$PAM_REMOTE_HOME/pam-android-build/tools/jdk-17.0.21+9"
    PAM_REMOTE_CHROME="$PAM_REMOTE_HOME/.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell"
    ;;
  *)
    echo "PAM_BUILD_PROFILE=${PAM_BUILD_PROFILE}（只支持 heyi | daheng，默认 heyi）：不改用别的值继续跑，请显式改对" >&2
    exit 2
    ;;
esac
export PAM_BUILD_PROFILE PAM_BUILD_HOST PAM_REMOTE_HOME PAM_REMOTE_REPO PAM_REMOTE_BUILD_ROOT \
  PAM_NODE_BIN PAM_ANDROID_SDK PAM_REMOTE_JDK PAM_REMOTE_CHROME

# ---- 参数 ----
FNM_NODE_BIN="${FNM_NODE_BIN:-$HOME/.local/share/fnm/aliases/default/bin}"
ANDROID_SDK="${ANDROID_SDK:-$HOME/Library/Android/sdk}"
JDK17_BIN="${JDK17_BIN:-/opt/homebrew/opt/openjdk@17/bin}"
GH_BIN="${GH_BIN:-/opt/homebrew/bin/gh}"
SIGN_ID_PATTERN="${SIGN_ID_PATTERN:-Developer ID Application}"

# 失败时日志里一行：RELEASE_FAILED <脚本>:<行> <命令> (exit N)
first_error() { echo "RELEASE_FAILED $(date '+%F %T') $*${STEP_ERR:+ ｜ 第一个错误：${STEP_ERR}}" >&2; exit 1; }
_release_on_err() {
  local rc=$? line="${BASH_LINENO[0]}" cmd="$BASH_COMMAND"
  if [[ ${BASH_SUBSHELL} -gt 0 ]]; then return 0; fi   # $(...) 里的失败由外层决定是否致命，不在这里报
  echo "RELEASE_FAILED $(date '+%F %T') $(basename "${BASH_SOURCE[1]:-$0}"):${line} ${cmd} (exit ${rc})" >&2
}

# 只要主机 profile（PAM_BUILD_* / PAM_REMOTE_*）的调用方设 PAM_ENV_PROFILE_ONLY=1：不改本进程 PATH、不碰 git 凭证、不装 ERR trap。
# 用在跑在被监控机上的 ops/monitor/*、自己管 PATH 的 ops/inspiration_site.sh，以及在副本上试流程的 release_daheng_build.sh——
# 后者本来的注释就说「不 source release_env.sh 到当前 shell（它的 ERR trap 会写假 RELEASE_FAILED）」，现在靠这个开关兼顾。
if [[ "${PAM_ENV_PROFILE_ONLY:-}" != 1 ]]; then
  export PATH="$HOME/Documents/pam-muse-ref/tools/bin:$FNM_NODE_BIN:/opt/homebrew/bin:/opt/homebrew/sbin:$JDK17_BIN:$ANDROID_SDK/platform-tools:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
  export VERIFY_JAVA_HOME="${VERIFY_JAVA_HOME:-${JDK17_BIN%/bin}}"   # verify_build 与 release_ota 用同一个 JDK，免得两个 Gradle daemon 重编
  export ANDROID_HOME="$ANDROID_SDK" ANDROID_SDK_ROOT="$ANDROID_SDK"
  export LANG="${LANG:-en_US.UTF-8}" LC_ALL="${LC_ALL:-en_US.UTF-8}"
  export GIT_TERMINAL_PROMPT=0
  # 后台任务的 GitHub 凭证：~/.pam/gh-token（fine-grained，只授权本仓库，600）。launchd 下钥匙串读不到，gh 和 git（经下面的 gh auth git-credential）都改读 GH_TOKEN。
  # 只放进环境变量：不写 remote URL、不写 git config、不打印
  GH_TOKEN_FILE="${GH_TOKEN_FILE:-$HOME/.pam/gh-token}"
  if [[ -z "${GH_TOKEN:-}" && -r "$GH_TOKEN_FILE" ]]; then GH_TOKEN="$(tr -d '[:space:]' < "$GH_TOKEN_FILE")"; export GH_TOKEN; fi
  # 只用 gh 做 github 凭证（清掉 osxkeychain 等其他 helper），不依赖 ~/.gitconfig
  export GIT_CONFIG_COUNT=2 \
    GIT_CONFIG_KEY_0="credential.https://github.com.helper" GIT_CONFIG_VALUE_0="" \
    GIT_CONFIG_KEY_1="credential.https://github.com.helper" GIT_CONFIG_VALUE_1="!$GH_BIN auth git-credential"
  trap _release_on_err ERR
  set -E
fi

release_load_config() {
  local keep kv explicit_host="${HEYI_HOST:-${HOST:-}}"
  keep="$(env | grep -E '^(PAM_[A-Z_0-9]*|HEYI_HOST|HOST|STAMP|RELEASE_[A-Z_0-9]*|FULL_PYTEST_[A-Z_0-9]*|REMOTE_[A-Z_0-9]*|SMOKE_[A-Z_0-9]*|WT|SRC_REPO|LOCK|LOG|NOTES_DIR|PASSED|DRY_RUN|FORCE[A-Z_0-9]*|SKIP_[A-Z_0-9]*|VERIFY_FULL_LOCK|EMU_WAIT)=' || true)"
  if [[ -f "${PAM_RELEASE_ENV:-$HOME/.pam/release.env}" ]]; then
    set -a
    source "${PAM_RELEASE_ENV:-$HOME/.pam/release.env}"
    set +a
  fi
  while IFS= read -r kv; do [[ -z "$kv" ]] || export "$kv"; done <<< "$keep"
  export PAM_RELEASE_TARGETS="${PAM_RELEASE_TARGETS:-daheng}"
  [[ -z "$explicit_host" ]] || HEYI_HOST="$explicit_host"
  # 部署目标的 SSH 主机：没显式给就落到主机 profile（PAM_BUILD_PROFILE）——原来这里写死 ai@192.168.199.118
  export HEYI_HOST="${HEYI_HOST:-${HOST:-$PAM_BUILD_HOST}}"
  export HOST="$HEYI_HOST"
  export PAM_DEPLOY_GROUP="${PAM_DEPLOY_GROUP:-0}" PAM_MVP_PROFILE="${PAM_MVP_PROFILE:-}"
  export PAM_RELEASE_STATE="${PAM_RELEASE_STATE:-$HOME/.pam/release/${PAM_RELEASE_TARGETS// /-}}"
  export STAMP="${STAMP:-$PAM_RELEASE_STATE/.last_release}"
  export RELEASE_MARKER="${RELEASE_MARKER:-$PAM_RELEASE_STATE/release-unverified}"
  export REMOTE_HOST="${REMOTE_HOST:-$HEYI_HOST}"
  export PAM_RELEASE_CORE_URL="${PAM_RELEASE_CORE_URL:-}"
  export SMOKE_ENTRIES="${SMOKE_ENTRIES:-cf=https://familiar.yoliyoli.uk}"
  export RELEASE_REF="${RELEASE_REF:-}"
  if [[ -n "$RELEASE_REF" && ! "$RELEASE_REF" =~ ^[0-9a-f]{40}$ ]]; then
    echo 'RELEASE_REF 必须是批次负责人确认的完整40位过闸SHA，不能使用移动分支或缩写' >&2
    return 2
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
  release_load_config
  case "${1:---check}" in
    --apply)
      mkdir -p "$(dirname "${PAM_RELEASE_ENV:-$HOME/.pam/release.env}")" "$PAM_RELEASE_STATE"
      python3 -I - "${PAM_RELEASE_ENV:-$HOME/.pam/release.env}" <<'PY'
import os, pathlib, shlex, sys
p = pathlib.Path(sys.argv[1])
keys = ('PAM_RELEASE_TARGETS', 'HEYI_HOST', 'PAM_DEPLOY_GROUP', 'PAM_RELEASE_STATE', 'STAMP', 'RELEASE_MARKER', 'REMOTE_HOST', 'PAM_RELEASE_CORE_URL', 'SMOKE_ENTRIES', 'RELEASE_REF')
lines = p.read_text().splitlines() if p.exists() else []
lines = [line for line in lines if line.removeprefix('export ').split('=', 1)[0].strip() not in keys]
lines.extend(f'{key}={shlex.quote(os.environ[key])}' for key in keys)
content = '\n'.join(lines) + '\n'
if not p.exists() or p.read_text() != content:
    p.write_text(content)
p.chmod(0o600)
PY
      ;;
    --check) ;;
    *) echo '用法: release_env.sh --check|--apply' >&2; exit 2 ;;
  esac
  printf '%s\n' "PAM_BUILD_PROFILE=$PAM_BUILD_PROFILE" "PAM_BUILD_HOST=$PAM_BUILD_HOST" "PAM_REMOTE_REPO=$PAM_REMOTE_REPO" "PAM_NODE_BIN=$PAM_NODE_BIN" "PAM_ANDROID_SDK=$PAM_ANDROID_SDK" "PAM_REMOTE_JDK=$PAM_REMOTE_JDK" "PAM_REMOTE_CHROME=$PAM_REMOTE_CHROME" "PAM_RELEASE_TARGETS=$PAM_RELEASE_TARGETS" "HEYI_HOST=$HEYI_HOST" "PAM_DEPLOY_GROUP=$PAM_DEPLOY_GROUP" "STAMP=$STAMP" "RELEASE_MARKER=$RELEASE_MARKER" "REMOTE_HOST=$REMOTE_HOST" "PAM_RELEASE_CORE_URL=${PAM_RELEASE_CORE_URL:-（经 SSH 验证本机 health）}" "RELEASE_REF=${RELEASE_REF:-（待批次负责人确认最终过闸SHA）}"
fi

# 预检：工具齐全、gh 能取到 token、钥匙串里有 Developer ID 证书（cron 下这两项都会失败）
release_preflight() {
  local c missing=()
  for c in git "$GH_BIN" node npm uv java rsync ssh swift codesign ditto shasum lockf; do
    command -v "$c" >/dev/null 2>&1 || missing+=("$c")
  done
  [[ ${#missing[@]} -eq 0 ]] || first_error "缺命令: ${missing[*]}（PATH=${PATH}）"
  "$GH_BIN" auth token >/dev/null 2>&1 || first_error "gh auth token 失败：拿不到 GitHub 凭证（~/.pam/gh-token 缺失或失效）"
  security find-identity -v -p codesigning 2>/dev/null | grep -qF "$SIGN_ID_PATTERN" \
    || first_error "钥匙串里找不到 '$SIGN_ID_PATTERN' 证书（cron 下钥匙串不可读，改用 LaunchAgent 触发）"
  echo "preflight OK node $(node -v) npm $(npm -v) $(java -version 2>&1 | head -1)"
}
