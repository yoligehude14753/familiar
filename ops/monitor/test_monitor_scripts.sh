#!/bin/bash
# 干什么：ops/monitor/health-check.sh 与 alert-notify.sh 的磁盘告警拆分/降频自测（不碰线上：临时 MONITOR_DIR + DISK_USAGE_OVERRIDE + HEALTH_CHECKS=disk）。
# 怎么跑：bash ops/monitor/test_monitor_scripts.sh   结果：最后一行 ALL PASS，退出码 0；有断言失败则退出 1。
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
fail=0
check() { if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1：期望 [$2] 实际 [$3]"; fail=1; fi; }
run_hc() { MONITOR_DIR="$T/m" HEALTH_CHECKS=disk DISK_USAGE_OVERRIDE="$1" bash "$HERE/health-check.sh" >/dev/null 2>&1; echo $?; }
lines() { [ -f "$1" ] && wc -l < "$1" | tr -d ' ' || echo 0; }

check "92% 第一次：退出码 0（磁盘不再让 oneshot 失败）" 0 "$(run_hc 92)"
check "92% 第一次：alerts-disk.log 记 1 条" 1 "$(lines "$T/m/logs/alerts-disk.log")"
check "磁盘告警不进 alerts.log" 0 "$(lines "$T/m/logs/alerts.log")"
run_hc 92 >/dev/null; run_hc 93 >/dev/null
check "6 小时内重复 92/93%：仍只有 1 条" 1 "$(lines "$T/m/logs/alerts-disk.log")"
check "96% 升级 CRIT：立即再记 1 条（共 2）" 2 "$( run_hc 96 >/dev/null; lines "$T/m/logs/alerts-disk.log")"
check "窗口设 0：同级别再记（共 3）" 3 "$( MONITOR_DIR="$T/m" HEALTH_CHECKS=disk DISK_USAGE_OVERRIDE=96 DISK_ALERT_INTERVAL_S=0 bash "$HERE/health-check.sh" >/dev/null 2>&1; lines "$T/m/logs/alerts-disk.log")"
check "DISK_FAILS_UNIT=1：退出码 1" 1 "$( MONITOR_DIR="$T/m" HEALTH_CHECKS=disk DISK_USAGE_OVERRIDE=96 DISK_FAILS_UNIT=1 bash "$HERE/health-check.sh" >/dev/null 2>&1; echo $?)"
check "回到 70%：退出码 0 且清掉降频状态" 0 "$(run_hc 70)"
check "降频状态已清" "no" "$([ -f "$T/m/state/disk_alert_t" ] && echo yes || echo no)"
check "再超线立刻记（共 4）" 4 "$( run_hc 91 >/dev/null; lines "$T/m/logs/alerts-disk.log")"

# alert-notify：入口/服务告警完整列出，磁盘只一行摘要；历史遗留在 alerts.log 里的磁盘告警归磁盘类
M="$T/n"; mkdir -p "$M/logs"
echo "2000-01-01 00:00:00" > "$M/.last_alert_check"
cat > "$M/logs/alerts.log" <<EOF
[2030-01-01 00:00:01] ALERT: ✗ Disk space WARNING (/home 92% >= 90%)
[2030-01-01 00:00:02] ALERT: ✗ Public endpoint (familiar.yoliyoli.uk) FAILED
EOF
echo "[2030-01-01 00:00:03] ALERT[WARN]: ✗ Disk space (/home 92% >= 90%)" > "$M/logs/alerts-disk.log"
out="$(MONITOR_DIR="$M" bash "$HERE/alert-notify.sh" 2>&1)"
check "入口告警被列出（明细 + 计数各一行）" 2 "$(printf '%s\n' "$out" | grep -c 'Public endpoint')"
check "磁盘告警不在入口告警段里展开（只出现在 Disk: 摘要行）" 1 "$(printf '%s\n' "$out" | grep -c 'Disk space')"
check "Disk 摘要写明 2 条" 1 "$(printf '%s\n' "$out" | grep -c '^Disk: 2 条')"
echo "[2030-01-01 00:00:04] ALERT[WARN]: x Disk space" > "$M/logs/alerts-disk.log"; echo "2000-01-01 00:00:00" > "$M/.last_alert_check"; : > "$M/logs/alerts.log"
out="$(MONITOR_DIR="$M" bash "$HERE/alert-notify.sh" 2>&1)"
check "只有磁盘告警时不出现 NEW ALERTS 段" 0 "$(printf '%s\n' "$out" | grep -c 'NEW ALERTS')"
out="$(MONITOR_DIR="$M" ALERT_PUSH_CMD="cat > $T/pushed.txt" bash "$HERE/alert-notify.sh" 2>&1)"
echo "[2030-01-01 00:00:05] ALERT: ✗ pam-core.service NOT active" > "$M/logs/alerts.log"; echo "2000-01-01 00:00:00" > "$M/.last_alert_check"
MONITOR_DIR="$M" ALERT_PUSH_CMD="cat > $T/pushed.txt" bash "$HERE/alert-notify.sh" >/dev/null 2>&1
check "ALERT_PUSH_CMD 收到入口/服务摘要（明细 + 计数各一行）" 2 "$(grep -c 'pam-core.service' "$T/pushed.txt" 2>/dev/null || echo 0)"

[ $fail = 0 ] && { echo "ALL PASS"; exit 0; } || { echo "SOME FAILED"; exit 1; }
