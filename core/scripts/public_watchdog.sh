#!/bin/bash
# 干什么：公网单元巡检（每分钟由 familiar-public-watchdog.timer 跑一次，ops/public_watchdog.sh 安装）：
#   隧道活着但不转发时重启：WD_CHECKS 里每项「单元|地址」，地址 cf = 看 cloudflared 本地 /ready，其他 = GET <地址>/v1/health；连续 WD_FAILS 次不通就 restart。
#   本机 Core 不通时跳过。中继由 Core 自己重连（relay_link.py），这里只记日志。
# 怎么跑：服务器上由 systemd 调；本地测试：SYSTEMCTL=<假命令> WD_CHECKS="a.service|cf" bash core/scripts/public_watchdog.sh
# 需要：bash、curl、python3；日志 ${WD_LOG:-~/.pam/logs/public-watchdog.log}（user journal 不一定落盘）
set -uo pipefail
PAM_HOME="${PAM_HOME:-$HOME/.pam}"; PAM_PORT="${PAM_PORT:-18810}"
SYSTEMCTL="${SYSTEMCTL:-systemctl --user}"
WD_CHECKS="${WD_CHECKS:-}"           # 例："familiar-tunnel.service|cf familiar-edge1.service|https://edge.example.com:8443"
WD_FAILS="${WD_FAILS:-3}"
LOG="${WD_LOG:-${PAM_HOME}/logs/public-watchdog.log}"; ST="${WD_STATE:-$HOME/.cache/familiar-watchdog}"
mkdir -p "$(dirname "$LOG")" "$ST"
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

curl -fsS -m 5 -o /dev/null "http://127.0.0.1:${PAM_PORT}/v1/health" || { log "本机 Core 不通，跳过隧道检查"; exit 0; }
HEALTH=$(curl -fsS -m 5 "http://127.0.0.1:${PAM_PORT}/v1/health")
RELAY=$(printf '%s' "$HEALTH" | python3 -c 'import json,sys; r=[x["url"] for x in json.load(sys.stdin).get("roster",[]) if "/h/" in x["url"]]; print(r[0] if r else "")' 2>/dev/null)
cf_ready() { # cloudflared 本地 metrics /ready：readyConnections>0 = 到 CF 边缘的连接还在
  local pid port; pid=$($SYSTEMCTL show -p MainPID --value "$1")
  port=$(ss -ltnp 2>/dev/null | grep "pid=$pid," | grep -oE '127\.0\.0\.1:[0-9]+' | head -1 | cut -d: -f2)
  [ -n "$port" ] && curl -fsS -m 5 "http://127.0.0.1:$port/ready" | grep -qE '"readyConnections":[1-9]'
}
check() { # 名字 地址 单元（空 = 只记日志）
  local n=$1 url=$2 unit=$3 f=$ST/$1 ok=1 c
  if [ "$url" = cf ]; then cf_ready "$unit" || ok=0; else curl -fsS -m 10 -o /dev/null "$url/v1/health" || curl -fsS -m 10 -o /dev/null "$url/v1/health" || ok=0; fi
  if [ $ok = 1 ]; then
    [ -s "$f" ] && log "$n 恢复（之前连续 $(cat "$f") 次不通）"; : > "$f"; return
  fi
  c=$(( $(cat "$f" 2>/dev/null || echo 0) + 1 )); echo $c > "$f"; log "$n 不通（连续 $c 次）$url"
  if [ -n "$unit" ] && [ "$c" -ge "$WD_FAILS" ]; then log "重启 $unit"; $SYSTEMCTL restart "$unit"; : > "$f"; fi
}
for e in $WD_CHECKS; do check "${e%%|*}" "${e#*|}" "${e%%|*}"; done
[ -n "$RELAY" ] && check relay "$RELAY" ""
tail -n 2000 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
exit 0
