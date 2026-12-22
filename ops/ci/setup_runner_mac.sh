#!/usr/bin/env bash
# 用途：在本机 Mac 上装 GitHub Actions 自托管 runner（标签 pam），跑 macOS 构建；作为 launchd 用户服务常驻。
# 用法：ops/ci/setup_runner_mac.sh [--apply]   默认只打印命令。
# 依赖：gh 已登录（取一次性注册令牌，不落盘）、curl、tar；构建本身用本机 swiftc（macos/scripts/build_app.sh）。
set -euo pipefail
APPLY=0; [[ "${1:-}" == "--apply" ]] && APPLY=1
REPO="${REPO:-yoligehude14753/personal-ai-muse}"
RUNNER_VER="${RUNNER_VER:-2.338.0}"
NAME="${NAME:-pam-mac}"
DIR="${DIR:-${HOME}/actions-runner}"   # 再加一个并行 runner：NAME=pam-mac-2 DIR=~/actions-runner-2
ARCH="$(uname -m)"; [[ "${ARCH}" == arm64 ]] && PKG=osx-arm64 || PKG=osx-x64

run() { echo "+ $*"; [[ ${APPLY} -eq 1 ]] && bash -c "$*"; return 0; }

echo "# runner ${NAME} → 本机 ${DIR}（${REPO}，标签 self-hosted,macOS,pam）"
run "mkdir -p '${DIR}' && cd '${DIR}' && { [ -x ./config.sh ] || { curl -fsSLo r.tgz https://github.com/actions/runner/releases/download/v${RUNNER_VER}/actions-runner-${PKG}-${RUNNER_VER}.tar.gz && tar xzf r.tgz && rm r.tgz; }; }"
if [[ ${APPLY} -eq 1 ]]; then
  if [[ ! -f "${DIR}/.runner" ]]; then
    for i in 1 2 3 4 5; do TOKEN="$(gh api -X POST "repos/${REPO}/actions/runners/registration-token" --jq .token 2>/dev/null)" && [[ -n "${TOKEN}" ]] && break; sleep 3; done
    [[ -n "${TOKEN:-}" ]] || { echo "取注册令牌失败（gh api 连不上）" >&2; exit 5; }
    (cd "${DIR}" && ./config.sh --unattended --url "https://github.com/${REPO}" --token "${TOKEN}" --name "${NAME}" --labels pam --work _work --replace >/dev/null)
    unset TOKEN
  fi
  # CI 要的工具链：Android Studio 自带 JDK、本机 Android SDK、fnm 管的 node、uv
  ENVF="${DIR}/.env"; touch "${ENVF}"
  grep -q '^JAVA_HOME=' "${ENVF}" || echo "JAVA_HOME=/Applications/Android Studio.app/Contents/jbr/Contents/Home" >> "${ENVF}"
  grep -q '^ANDROID_HOME=' "${ENVF}" || echo "ANDROID_HOME=${HOME}/Library/Android/sdk" >> "${ENVF}"
  grep -q '^PATH=' "${ENVF}" || echo "PATH=${HOME}/.local/share/fnm/aliases/default/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" >> "${ENVF}"  # fnm 默认版本的稳定路径
  (cd "${DIR}" && ./svc.sh install >/dev/null 2>&1 || true; ./svc.sh stop >/dev/null 2>&1 || true; ./svc.sh start)
else
  echo "+ gh api -X POST repos/${REPO}/actions/runners/registration-token → ./config.sh --unattended --labels pam；./svc.sh install && ./svc.sh start"
fi
echo "# 卸载：cd ${DIR} && ./svc.sh stop && ./svc.sh uninstall && ./config.sh remove --token <gh api …/remove-token>"
