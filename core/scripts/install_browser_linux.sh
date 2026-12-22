#!/usr/bin/env bash
# 云端浏览器 Linux 部署依赖（幂等）：apt 装 xvfb / x11vnc / websockify，uv sync 后装 Playwright 1.64.1 的 Chromium 及其系统依赖。
# 用法：cd core && sudo -E scripts/install_browser_linux.sh   （需要 Debian/Ubuntu + apt + uv；不碰 docker 网络，不用 GPU）
# 装完 PAM_BROWSER_MODE=auto 会在 Linux 上自动用 Xvfb；端口：VNC 127.0.0.1:5990+N、websockify 127.0.0.1:6990+N（只监听本机，由 pam serve 鉴权转发）。
set -euo pipefail

#   PAM_BROWSER_STATUS=<文件>：每一阶段写一行 installing:<阶段>（install_core.sh 后台装时传，就绪页 selfcheck 显示）；PLAYWRIGHT_DOWNLOAD_HOST 换 Chromium 下载源。
CORE_DIR="${CORE_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
APT_PKGS=(xvfb x11vnc websockify fonts-noto-cjk)
SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"
stage() { echo "==> $1"; [ -z "${PAM_BROWSER_STATUS:-}" ] || printf 'installing:%s\n' "$1" > "$PAM_BROWSER_STATUS"; }

if ! command -v apt-get >/dev/null; then
  echo "只支持 apt 系发行版（Debian/Ubuntu）" >&2
  exit 1
fi

missing=()
for p in "${APT_PKGS[@]}"; do
  dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p")
done
if [ ${#missing[@]} -gt 0 ]; then
  stage "装系统组件（${missing[*]}）"
  $SUDO apt-get update -qq
  DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y -qq "${missing[@]}"
else
  echo "apt 包已就绪：${APT_PKGS[*]}"
fi

cd "$CORE_DIR"
PY="$CORE_DIR/.venv/bin/python"
export PYTHONDONTWRITEBYTECODE=1  # 以 root 跑时别往用户的 .venv 里留 root 名下的 __pycache__（用户之后删不掉、升级不了）
if [ ! -x "$PY" ]; then
  command -v uv >/dev/null || { echo "需要 uv：https://docs.astral.sh/uv/" >&2; exit 1; }
  uv sync --no-dev --quiet
fi
# Playwright 的系统依赖（libnss3 等）要 root；浏览器本体装到跑 Core 的那个用户的 ~/.cache/ms-playwright（已装则跳过）：
# 经 sudo 进来时降回原用户下载，免得 Chromium 落到 root 名下、Core 找不到
stage "装 Chromium 的系统依赖"
$SUDO "$PY" -m playwright install-deps chromium
stage "下载 Chromium（约 190 MB${PLAYWRIGHT_DOWNLOAD_HOST:+，${PLAYWRIGHT_DOWNLOAD_HOST#https://}}）"
if [ "$(id -u)" = 0 ] && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
  sudo -u "$SUDO_USER" env HOME="$HOME" PLAYWRIGHT_DOWNLOAD_HOST="${PLAYWRIGHT_DOWNLOAD_HOST:-}" "$PY" -m playwright install chromium
else
  "$PY" -m playwright install chromium
fi

for b in Xvfb x11vnc websockify; do
  command -v "$b" >/dev/null && echo "ok  $b -> $(command -v "$b")" || { echo "缺 $b" >&2; exit 1; }
done
"$PY" -c 'from pam.browser.runtime import resolve_mode, vnc_capable; print("browser mode:", resolve_mode(), vnc_capable())'
