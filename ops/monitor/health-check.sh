#!/bin/bash
# 干什么：被测主机（当前是主机 profile 的 heyi；PAM_BUILD_PROFILE=daheng 时是那台）上 familiar-health-check.service（systemd --user，timer 每 5 分钟）调用的健康检查：服务单元、Core 本地健康、公网入口、Tailscale、磁盘、TTS 容器。
#   本脚本跑在**被监控主机自己身上**，一律查本机（127.0.0.1 / systemd --user / 本地磁盘），运行期不读、也不需要主机 profile：
#   source ../release/tools/release_env.sh 只会把发版机的 PATH / gh 凭证 / ERR trap 带进一个 systemd oneshot，所以这里刻意不 source。
#   线上装在 ~/.pam/monitor/scripts/health-check.sh；这份是进仓库的正本（11-15 起），改了要按 ops/monitor/README 部署（本脚本不会自己部署）。
# 11-15 改动（原因：/home 常年 >=90%，每 5 分钟写一条磁盘告警，alerts.log 累计 900+ 条几乎全是它，还让 oneshot 每次退出码 1，真正的入口/服务告警被淹没）：
#   1. 磁盘告警和「入口/服务」告警拆开：磁盘告警写 alerts-disk.log，入口/服务告警仍写 alerts.log（alert-notify.sh 只对后者给摘要）；
#   2. 磁盘告警降频：同一级别（WARN / CRIT）DISK_ALERT_INTERVAL_S（默认 6 小时）内只记一次；级别升到 CRIT（>= DISK_CRIT_PCT，默认 95）立即记；
#      健康日志里仍每轮写一行当前使用率（health-YYYYMMDD.log），不丢趋势；
#   3. 磁盘告警默认不再让 oneshot 退出码变 1（DISK_FAILS_UNIT=1 可改回）：退出码只反映入口/服务；
#   4. 可选接入国内路径探测 ops/cn_path_check.sh（含 familiar-cn1 重启次数阈值）：设 CN_PATH_CHECK=<cn_path_check.sh 路径> 才启用，见下「如何接」。不在这里重复实现。
# 如何接 cn_path_check.sh（familiar-cn1 重启次数）：
#   - 现状：Mac 上的常驻监控 ops/entry_monitor.sh 每轮已经调它（CN_TUNNEL_HOST 指那台国内机），那条链路已覆盖；
#   - 想让国内机本机的 health-check 也带上：在 familiar-health-check.service 里加
#       Environment=CN_PATH_CHECK=%h/personal-ai-muse/ops/cn_path_check.sh
#       Environment=CN_TUNNEL_HOST=<这台主机自己的 ssh 别名，需 ~/.ssh/authorized_keys 里有自己的公钥>
#       Environment=CN_ENTRY_URL=http://<HA_CN_HOST>:<HA_CN_PORT>   # 同 cn_path_check.sh 头部说明，值取组配置，别写进仓库
#     cn_path_check.sh 输出的 PROBLEM 行按「入口/服务告警」记进 alerts.log，UNKNOWN 只写健康日志不告警。
# 环境变量（都有默认值）：MONITOR_DIR（默认 ~/.pam/monitor）、DISK_WARN_PCT=90、DISK_CRIT_PCT=95、DISK_ALERT_INTERVAL_S=21600、DISK_FAILS_UNIT=0、
#   DISK_USAGE_OVERRIDE（只给自测：直接指定使用率整数）、HEALTH_CHECKS（空格分隔，只跑其中几项：services core public tailscale disk tts cn；默认全跑）。
# 2026-12：edge1（sslip.io 反查 Oracle 云主机 IP 的备用公网入口）已下线，对应探测项一并去掉，免得每 5 分钟报一条永不恢复的 FAILED。
set -uo pipefail

MONITOR_DIR="${MONITOR_DIR:-$HOME/.pam/monitor}"
LOG_DIR="$MONITOR_DIR/logs"
STATE_DIR="$MONITOR_DIR/state"
TIMESTAMP=$(date '+%Y-%m-%d %H:%M:%S')
LOG_FILE="$LOG_DIR/health-$(date '+%Y%m%d').log"
DISK_WARN_PCT="${DISK_WARN_PCT:-90}"
DISK_CRIT_PCT="${DISK_CRIT_PCT:-95}"
DISK_ALERT_INTERVAL_S="${DISK_ALERT_INTERVAL_S:-21600}"
DISK_FAILS_UNIT="${DISK_FAILS_UNIT:-0}"
HEALTH_CHECKS="${HEALTH_CHECKS:-services core public tailscale disk tts cn}"

mkdir -p "$LOG_DIR" "$STATE_DIR"

log() {
    echo "[$TIMESTAMP] $1" | tee -a "$LOG_FILE"
}

# 入口/服务告警：写 alerts.log（alert-notify.sh 读它）
alert() {
    local msg="[$TIMESTAMP] ALERT: $1"
    echo "$msg" | tee -a "$LOG_FILE" >&2
    echo "$msg" >> "$LOG_DIR/alerts.log"
}

# 磁盘告警：写 alerts-disk.log，同一级别 DISK_ALERT_INTERVAL_S 内只记一次；返回 0 表示这次真的记了
alert_disk() {
    local level="$1" msg="$2" now last_t last_l
    now=$(date +%s)
    last_t=$(cat "$STATE_DIR/disk_alert_t" 2>/dev/null || echo 0)
    last_l=$(cat "$STATE_DIR/disk_alert_level" 2>/dev/null || echo "")
    [[ "$last_t" =~ ^[0-9]+$ ]] || last_t=0
    # 级别没变且还在降频窗口内：只写健康日志，不记告警
    if [ "$level" = "$last_l" ] && [ $((now - last_t)) -lt "$DISK_ALERT_INTERVAL_S" ]; then
        log "（磁盘告警已在 $(( (now - last_t) / 60 )) 分钟前记过，${DISK_ALERT_INTERVAL_S}s 内不重复）$msg"
        return 1
    fi
    echo "[$TIMESTAMP] ALERT[$level]: $msg" | tee -a "$LOG_FILE" >&2
    echo "[$TIMESTAMP] ALERT[$level]: $msg" >> "$LOG_DIR/alerts-disk.log"
    echo "$now" > "$STATE_DIR/disk_alert_t"; echo "$level" > "$STATE_DIR/disk_alert_level"
    return 0
}

# 检查 pam-core 本地健康端点
check_core_health() {
    if curl -sf http://127.0.0.1:18810/v1/health > /dev/null 2>&1; then
        log "✓ pam-core local health OK"
        return 0
    else
        alert "✗ pam-core local health FAILED (127.0.0.1:18810/v1/health)"
        return 1
    fi
}

# 检查公网入口（familiar.yoliyoli.uk）
check_public_main() {
    if curl -sf -m 10 https://familiar.yoliyoli.uk/v1/health > /dev/null 2>&1; then
        log "✓ Public endpoint (familiar.yoliyoli.uk) OK"
        return 0
    else
        alert "✗ Public endpoint (familiar.yoliyoli.uk) FAILED"
        return 1
    fi
}

# 检查 Tailscale 连接
check_tailscale() {
    if tailscale status --json | jq -e '.Self.Online == true' > /dev/null 2>&1; then
        log "✓ Tailscale connection OK"
        return 0
    else
        alert "✗ Tailscale connection FAILED"
        return 1
    fi
}

# 检查磁盘空间（/home 分区）：>= DISK_WARN_PCT 告警（降频），>= DISK_CRIT_PCT 升级。返回值受 DISK_FAILS_UNIT 控制
check_disk_space() {
    local usage
    if [ -n "${DISK_USAGE_OVERRIDE:-}" ]; then usage="$DISK_USAGE_OVERRIDE"
    else usage=$(df -h /home | awk 'NR==2 {print $5}' | sed 's/%//'); fi
    if ! [[ "$usage" =~ ^[0-9]+$ ]]; then
        log "? Disk usage unreadable (${usage:-empty})，磁盘这项没测"
        return 0
    fi
    if [ "$usage" -lt "$DISK_WARN_PCT" ]; then
        log "✓ Disk space OK (/home ${usage}%)"
        rm -f "$STATE_DIR/disk_alert_t" "$STATE_DIR/disk_alert_level"   # 恢复正常：下次再超线立刻记一次
        return 0
    fi
    local level=WARN
    [ "$usage" -ge "$DISK_CRIT_PCT" ] && level=CRIT
    alert_disk "$level" "✗ Disk space (/home ${usage}% >= $([ $level = CRIT ] && echo "$DISK_CRIT_PCT" || echo "$DISK_WARN_PCT")%)" || true
    [ "$DISK_FAILS_UNIT" = 1 ] && return 1
    return 0
}

# 检查 Docker TTS 容器
check_tts_container() {
    if docker ps | grep -q fasterqwen3-tts; then
        log "✓ TTS container running"
        return 0
    else
        alert "✗ TTS container NOT running"
        return 1
    fi
}

# 检查 systemd 用户服务状态
check_systemd_services() {
    local failed=0
    for service in pam-core familiar-tunnel familiar-edge1; do
        if systemctl --user is-active --quiet "$service"; then
            log "✓ $service.service active"
        else
            alert "✗ $service.service NOT active"
            failed=1
        fi
    done
    return $failed
}

# 可选：国内路径探测（ops/cn_path_check.sh，含 familiar-cn1 重启次数阈值）。没设 CN_PATH_CHECK 就跳过；PROBLEM → 入口/服务告警，UNKNOWN → 只写健康日志
check_cn_path() {
    [ -n "${CN_PATH_CHECK:-}" ] || return 0
    if [ ! -f "$CN_PATH_CHECK" ]; then log "? 国内路径检查跳过：找不到 ${CN_PATH_CHECK}"; return 0; fi
    local out rc=0 failed=0 l
    out=$(bash "$CN_PATH_CHECK" 2>&1) || rc=$?
    while IFS= read -r l; do
        case "$l" in
            PROBLEM*) alert "✗ 国内路径 ${l#PROBLEM }"; failed=1 ;;
            UNKNOWN*) log "? 国内路径 ${l#UNKNOWN }" ;;
            OK*)      log "✓ 国内路径 ${l#OK }" ;;
        esac
    done <<< "$out"
    return $failed
}

want() { case " $HEALTH_CHECKS " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }

# 主检查流程
main() {
    log "========== Health Check Started =========="

    local exit_code=0

    want services  && { check_systemd_services || exit_code=1; }
    want core      && { check_core_health || exit_code=1; }
    want public    && { check_public_main || exit_code=1; }
    want tailscale && { check_tailscale || exit_code=1; }
    want disk      && { check_disk_space || exit_code=1; }
    want tts       && { check_tts_container || exit_code=1; }
    want cn        && { check_cn_path || exit_code=1; }

    if [ $exit_code -eq 0 ]; then
        log "========== All Checks PASSED =========="
    else
        log "========== Some Checks FAILED =========="
    fi

    return $exit_code
}

main "$@"
