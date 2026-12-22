#!/bin/bash
# familiar-cn1 看护（ops/public_cn_path.sh 装到服务器 ~/.local/bin/familiar-cn1-watchdog.sh，由 familiar-cn1-watchdog.timer 每分钟调；参数 = 国内入口的 health 地址）：每分钟经「国内入口」端到端探一次（daheng → 阿里云 :28810 → 反向隧道 → 本机 Core /v1/health）。
# 连续 2 次不通就只重启 familiar-cn1（冷却 5 分钟），并写日志；不发通知。
# 为什么要有：ssh 的 ServerAlive 在发送队列堆满时不会发探活包，卡死的隧道进程会一直挂着不退出（2026-11-16 实测），
#            Restart=always 管不到「进程没退但已不通」。回滚：systemctl --user disable --now familiar-cn1-watchdog.timer
LOG="$HOME/.local/state/familiar-cn1-watchdog.log"; ST="$HOME/.local/state/familiar-cn1-watchdog.state"
mkdir -p "$(dirname "$LOG")"
URL="${1:?用法：familiar-cn1-watchdog.sh http://<公网IP>:<端口>/v1/health}"
code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' "$URL" 2>/dev/null)
now=$(date +%s); fails=0; last=0
[ -f "$ST" ] && read -r fails last < "$ST"
if [ "$code" = 200 ]; then
  [ "${fails:-0}" -gt 0 ] && echo "$(date '+%F %T') 恢复（此前连续不通 ${fails} 次）" >> "$LOG"
  echo "0 ${last:-0}" > "$ST"; exit 0
fi
fails=$(( ${fails:-0} + 1 ))
echo "$(date '+%F %T') 国内入口 health 返回 ${code:-无响应}（连续第 ${fails} 次）" >> "$LOG"
if [ "$fails" -ge 2 ] && [ $(( now - ${last:-0} )) -ge 300 ]; then
  systemctl --user restart familiar-cn1.service && echo "$(date '+%F %T') 已重启 familiar-cn1.service" >> "$LOG"
  echo "0 $now" > "$ST"
else
  echo "$fails ${last:-0}" > "$ST"
fi
