#!/bin/bash
# 干什么：合入后 10 分钟防抖发版。`release_kick.sh mark`：merge_gate 推 main 成功后调，记一个待发标记（已有标记就不动，10 分钟从第一次合入算）；
#         不带参数：由 LaunchAgent dev.yoli.familiar-release-kick 每分钟跑，标记满 DEBOUNCE 秒且发版锁空闲就清标记、kickstart dev.yoli.familiar-release。
# 怎么跑：安装 bash ~/Documents/pam-muse-ref/tools/install_agent.sh dev.yoli.familiar-release-kick；每小时 :17 的 dev.yoli.familiar-release 照旧兜底。
# 需要：dev.yoli.familiar-release 已装（install_release_agent.sh）。发版正在跑时不触发，标记留到下一分钟（那一轮拿的是旧 main，新合入要再发一次）。
set -uo pipefail

# ---- 参数 ----
PENDING="${PENDING:-$HOME/.pam/release-pending}"
DEBOUNCE="${DEBOUNCE:-600}"
LOCK="${LOCK:-/tmp/pam-release-auto.lock}"
RELEASE_LABEL="${RELEASE_LABEL:-dev.yoli.familiar-release}"
LOG="${LOG:-$HOME/.pam/logs/release.log}"

if [[ "${1:-}" == mark ]]; then
  [[ -f "$PENDING" ]] || date +%s > "$PENDING"
  left=$(( $(cat "$PENDING") + DEBOUNCE - $(date +%s) ))
  if [[ $left -gt 0 ]]; then msg="${left}s 后发版"; else msg="防抖已到期（并进之前的待发标记），等发版锁空闲就发"; fi
  echo "$(date '+%F %T') KICK_MARK 合入 ${2:-}，${msg}" >> "$LOG"
  exit 0
fi

[[ -f "$PENDING" ]] || exit 0
AGE=$(( $(date +%s) - $(cat "$PENDING" 2>/dev/null || echo 0) ))
[[ $AGE -ge $DEBOUNCE ]] || exit 0
lockf -s -t 0 "$LOCK" true || exit 0          # 发版在跑：下一分钟再看
rm -f "$PENDING"
echo "$(date '+%F %T') KICK 防抖 ${AGE}s 到，触发 $RELEASE_LABEL" >> "$LOG"
launchctl kickstart "gui/$(id -u)/$RELEASE_LABEL" || { date +%s > "$PENDING"; echo "$(date '+%F %T') KICK_FAILED launchctl kickstart 失败，下一分钟重试" >> "$LOG"; }
