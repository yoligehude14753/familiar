#!/bin/bash
# 干什么：familiar-alert-notify.service（systemd --user oneshot，timer 每小时）调用：汇总上次检查以来的新告警，打到 journal（目前没有任何推送，见下）。
#   线上装在 ~/.pam/monitor/scripts/alert-notify.sh；这份是进仓库的正本（11-15 起），部署步骤见 ops/monitor/README.md。
# 11-15 改动：把「入口/服务告警」（alerts.log，需要人看）和「磁盘告警」（alerts-disk.log，health-check.sh 已降频）分开汇总：
#   - 入口/服务：完整列出新告警 + 按类型计数（和原来一致），并在有新告警时调 ALERT_PUSH_CMD（见下，默认不设 = 不推送）；
#   - 磁盘：只打一行「N 条新磁盘告警，最近一条是 …」，不展开、不推送（要清理 /home 看 ops 清理记录，不是靠通知）。
# 推送：设 ALERT_PUSH_CMD=<命令>（例如一个把 stdin 发到飞书/邮件的脚本），有「入口/服务」新告警时会把摘要从 stdin 喂给它；没设就只写 journal。
#   命令失败不影响本脚本退出码（记一行到 journal）。
# 环境变量：MONITOR_DIR（默认 ~/.pam/monitor）、ALERT_PUSH_CMD（默认空）。
set -uo pipefail

MONITOR_DIR="${MONITOR_DIR:-$HOME/.pam/monitor}"
ALERT_LOG="$MONITOR_DIR/logs/alerts.log"
DISK_LOG="$MONITOR_DIR/logs/alerts-disk.log"
LAST_CHECK_FILE="$MONITOR_DIR/.last_alert_check"

# 获取上次检查时间
if [ -f "$LAST_CHECK_FILE" ]; then
    LAST_CHECK=$(cat "$LAST_CHECK_FILE")
else
    LAST_CHECK=$(date -d "1 hour ago" '+%Y-%m-%d %H:%M:%S' 2>/dev/null || date -v-1H '+%Y-%m-%d %H:%M:%S')
fi

new_since() { [ -f "$1" ] && awk -v ts="$LAST_CHECK" '$0 > "["ts"]"' "$1" || true; }

# 历史遗留：拆分前磁盘告警也写在 alerts.log 里，这里把它们归到磁盘那一类，不当成入口/服务告警
ALL_NEW=$(new_since "$ALERT_LOG")
OLD_DISK=$(printf '%s\n' "$ALL_NEW" | grep -E 'Disk space' || true)
SVC_NEW=$(printf '%s\n' "$ALL_NEW" | grep -vE 'Disk space' | sed '/^$/d' || true)
DISK_NEW=$( { printf '%s\n' "$OLD_DISK"; new_since "$DISK_LOG"; } | sed '/^$/d' || true)

if [ -n "$SVC_NEW" ]; then
    SUMMARY=$(
        echo "========== NEW ALERTS DETECTED =========="
        echo "$SVC_NEW"
        echo "========================================="
        echo ""
        echo "Alert Summary:"
        echo "$SVC_NEW" | grep -o 'ALERT:.*' | sort | uniq -c | sort -rn
    )
    echo "$SUMMARY"
    if [ -n "${ALERT_PUSH_CMD:-}" ]; then
        printf '%s\n' "$SUMMARY" | bash -c "$ALERT_PUSH_CMD" || echo "ALERT_PUSH_CMD 失败（退出码 $?），告警只在 journal"
    fi
fi

if [ -n "$DISK_NEW" ]; then
    n=$(printf '%s\n' "$DISK_NEW" | wc -l | tr -d ' ')
    echo "Disk: ${n} 条新磁盘告警（已降频），最近一条：$(printf '%s\n' "$DISK_NEW" | tail -1)"
fi

# 更新最后检查时间
date '+%Y-%m-%d %H:%M:%S' > "$LAST_CHECK_FILE"
