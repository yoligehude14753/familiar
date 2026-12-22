#!/bin/bash
# 等手机连回来再继续（断联不是失败）。可复用：验收/安装/任务脚本在每次要用手机前调一下。
# 用法：ops/phone_wait.sh [-s 序列号] [-t 总等待秒数(默认900)] [-i 轮询间隔秒(默认5，最大90)] [--core] [-- 命令 参数…]
#   就绪条件：adb 设备在线（USB 或无线）且 （若设了 PAM_PHONE_PORTS，每个端口的 adb reverse 也要在；默认不设=只看设备在线）；加 --core 且设了端口，还要各端口 127.0.0.1:<端口>/v1/health 回 200。
#   不带命令：就绪退出 0，等超时退出 3。带命令：就绪后 exec 命令；命令返回非 0 且这时手机又掉线，会再等一轮重试一次（最多 --retries 次，默认 2）。
#   单次 sleep ≤ 90 秒。只读 adb，不触屏、不改状态；想要自动重连请先起 ops/phone_keepalive.sh。
set -u
SERIAL="${PAM_PHONE_SERIAL:-bb7df9f5}"; PORTS="${PAM_PHONE_PORTS:-}"; TOTAL=900; GAP=5; CORE=0; RETRIES=2
ADB="${ADB:-$(command -v adb || echo "$HOME/Library/Android/sdk/platform-tools/adb")}"; CURL="${CURL:-curl}"
while [ $# -gt 0 ]; do case "$1" in
  -s) SERIAL="$2"; shift 2 ;; -t) TOTAL="$2"; shift 2 ;; -i) GAP="$2"; shift 2 ;; --core) CORE=1; shift ;; --retries) RETRIES="$2"; shift 2 ;;
  --) shift; break ;; -h|--help) sed -n 2,8p "$0"; exit 0 ;; *) break ;; esac; done
[ "$GAP" -gt 90 ] && GAP=90; [ "$GAP" -lt 1 ] && GAP=1

tmo() { local s="$1"; shift; "$@" & local p=$!; ( sleep "$s" >/dev/null 2>&1; kill "$p" 2>/dev/null ) >/dev/null 2>&1 & local w=$!; wait "$p" 2>/dev/null; local rc=$?; kill "$w" 2>/dev/null; return $rc; }
MISS=""
ready() {
  local dev="$SERIAL"
  [ "$(tmo 8 "$ADB" -s "$dev" get-state 2>/dev/null | tr -d '\r\n')" = device ] || {
    # USB 不在时认无线调试（ip:port 形式的在线设备）
    dev="$(tmo 8 "$ADB" devices 2>/dev/null | awk '$2=="device" && $1 ~ /:[0-9]+$/ {print $1; exit}')"; [ -n "$dev" ] || return 1; }
  local rl; rl="$(tmo 8 "$ADB" -s "$dev" reverse --list 2>/dev/null)"
  for PORT in $PORTS; do echo "$rl" | grep -q "tcp:$PORT" || { MISS="$PORT"; return 2; }; done
  if [ "$CORE" = 1 ]; then for PORT in $PORTS; do [ "$("$CURL" -s -m3 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/v1/health" 2>/dev/null)" = 200 ] || { MISS="$PORT"; return 3; }; done; fi
  return 0
}
wait_ready() {
  local end=$(( $(date +%s) + TOTAL )) last=""
  while :; do
    ready; local rc=$?
    [ $rc -eq 0 ] && return 0
    local why; case $rc in 1) why="设备不在线" ;; 2) why="adb reverse $MISS 缺失" ;; *) why="Core $MISS 健康检查不通" ;; esac
    [ "$why" = "$last" ] || { echo "$(date +%T) 等待手机：${why}（最多再等 $(( end - $(date +%s) )) 秒）" >&2; last="$why"; }
    [ "$(date +%s)" -ge "$end" ] && return 3
    local left=$(( end - $(date +%s) )); local s=$GAP; [ "$s" -gt "$left" ] && s=$left; [ "$s" -lt 1 ] && s=1
    sleep "$s"
  done
}
wait_ready || { echo "等待超时：手机没回来（不是任务失败，请稍后重跑或检查 ops/phone_keepalive.sh status）" >&2; exit 3; }
[ $# -eq 0 ] && exit 0
n=0
while :; do
  "$@"; rc=$?
  [ $rc -eq 0 ] && exit 0
  n=$((n+1)); ready && { exit $rc; }          # 手机仍在线：是命令自己的失败，原样返回
  [ $n -gt "$RETRIES" ] && exit $rc
  echo "命令失败时手机掉线了，等回来重试（第 $n 次）" >&2; wait_ready || exit 3
done
