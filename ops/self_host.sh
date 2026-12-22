#!/usr/bin/env bash
# 用途：自己的 Linux 机器装 Familiar Core 的外壳：默认一个问题都不问，地址、端口、数据目录、镜像全部自动判断，然后用这份仓库调 core/scripts/install_core.sh
#   （安装、续装、health 等待都在那里）。推荐的路径是 Mac App › 装到自己的机器（只填 SSH 主机和登录方式，App 代你跑安装脚本）；这个脚本给已经在那台机器上的人用。
# 用法：bash ops/self_host.sh [--join J-xxxxxxxx] [--local-only] [--dry-run] [--fresh] [--no-systemd]
#   --join：App 给的配对码，经中继连 App；不给 = 不接中继，网关在本机和自动探测到的局域网地址上听，结尾打印 App 里要连的地址。
#   --local-only：只听 127.0.0.1（同机或经 SSH 隧道用）。端口默认 auto（18820 起第一个空闲的，装过就沿用）；数据目录默认 ~/.pam-own（PAM_HOME 可改）。
#   sudo：只用来装云电脑依赖。免密 sudo / root 直接用；都不是且在终端里跑时问一次密码（静默，回车跳过），经 stdin 交给 install_core.sh，不进进程参数、不落盘。
# 依赖：bash、python3、curl；systemd（--no-systemd 可不要）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALLER="${PAM_SELF_HOST_INSTALLER:-$ROOT/core/scripts/install_core.sh}"
PASS=()
JOIN=""
LOCAL_ONLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run|--fresh|--no-systemd) PASS+=("$1"); shift ;;
    --join) JOIN="${2:-}"; shift 2 ;;
    --join=*) JOIN="${1#--join=}"; shift ;;
    --local-only) LOCAL_ONLY=1; shift ;;
    -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "self_host：未知参数 ${1}（--help 看用法）" >&2; exit 2 ;;
  esac
done

# 出处：nanoMuse scripts/self-host.sh（GPL-3.0-or-later，commit f86708a）lan_address
lan_address() {  # 别的机器访问这台用的 IPv4；探测不到为空
  local a="" ifc=""
  if command -v ip >/dev/null 2>&1; then
    a="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{ for (i = 1; i <= NF; i++) if ($i == "src") { print $(i + 1); exit } }' || true)"
  fi
  if [ -z "$a" ] && command -v ipconfig >/dev/null 2>&1 && command -v route >/dev/null 2>&1; then
    ifc="$(route -n get 1.1.1.1 2>/dev/null | awk '/interface:/ { print $2; exit }' || true)"
    [ -n "$ifc" ] && a="$(ipconfig getifaddr "$ifc" 2>/dev/null || true)"
  fi
  if [ -z "$a" ]; then a="$(hostname -I 2>/dev/null | awk '{ print $1 }' || true)"; fi
  printf '%s' "$a"
}

SUDO_PW=""
if [ "$(id -u)" != 0 ] && ! sudo -n true 2>/dev/null && [ -t 0 ]; then
  printf '装云电脑依赖要 sudo 密码（可选，回车跳过）: '
  IFS= read -rs SUDO_PW || SUDO_PW=""
  printf '\n'
fi

args=(--data-dir "${PAM_HOME:-$HOME/.pam-own}")
[ -n "${PAM_PORT:-}" ] && args+=(--port "$PAM_PORT")
if [ -n "$JOIN" ]; then args+=(--join "$JOIN"); else args+=(--no-relay); fi
if [ "$LOCAL_ONLY" = 0 ] && [ -z "$JOIN" ]; then
  LAN="$(lan_address)"
  case "$LAN" in ""|127.*) ;; *) args+=(--extra-host "$LAN") ;; esac
fi
echo "Familiar Core 安装（用 ${ROOT} 里的代码）"
printf '%s\n%s\n' "$SUDO_PW" "${PAM_CLAIM:-}" | PAM_CLAIM="" bash "$INSTALLER" --local-src "$ROOT" "${args[@]}" ${PASS[@]+"${PASS[@]}"} --secrets-stdin
