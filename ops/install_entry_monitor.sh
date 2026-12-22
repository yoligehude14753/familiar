#!/bin/bash
# 干什么：在这台 Mac 上装常驻入口监控 LaunchAgent：按 MONITOR_INTERVAL_S 跑一轮 ops/entry_monitor.sh（内部调 ops/smoke_entries.py）。策略见 docs/network-policy.md §6。
#   服务器组的事实（局域网地址、ssh 目标、入口）读组配置 ops/secrets/ha_group.env；监控自己的开关读 ${PAM_MONITOR_ENV}（默认 ~/.pam/entry-monitor.env，没有就拷样例）。
#   报警转发要另在 Claude 桌面 App 建一个每小时的定时任务（提示词在 docs/network-policy.md §6.2），本脚本不建。
# 怎么跑：bash ops/install_entry_monitor.sh（可重复跑，会覆盖并重载）；--now 装完立刻跑一轮；回滚：bash ops/install_entry_monitor.sh --remove
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ENV_FILE="${PAM_MONITOR_ENV:-$HOME/.pam/entry-monitor.env}"
[ -f "$ENV_FILE" ] && set -a && . "$ENV_FILE" && set +a
LABEL="${MONITOR_LABEL:-dev.yoli.familiar-entry-monitor}"
INTERVAL="${MONITOR_INTERVAL_S:-900}"
LOG="${MONITOR_LOG:-$HOME/.pam/logs/entry-monitor.log}"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
BIN="$HOME/.pam/bin/entry-monitor"
DOMAIN="gui/$(id -u)"

if [[ "${1:-}" == --remove ]]; then
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST" "$BIN" "$(dirname "$BIN")/entry_probe.py" "$(dirname "$BIN")/cn_path_check.sh" "$(dirname "$BIN")/mirror_probe.py" "$(dirname "$BIN")/core_tunnel.py"
  echo "已卸载 ${LABEL}（配置 ${ENV_FILE}、日志 ${LOG}、状态目录保留）。报警转发的定时任务要在 Claude App 里另外删。"
  exit 0
fi

if [ ! -f "$ENV_FILE" ]; then
  mkdir -p "$(dirname "$ENV_FILE")"; cp "$HERE/entry_monitor.example.env" "$ENV_FILE"
  echo "已生成 ${ENV_FILE}（监控自己的开关，都有默认值；要发会话消息就填 MONITOR_SESSION）。"
fi
REPO="${MONITOR_REPO:-$(dirname "$HERE")}"
# 服务器组的事实读组配置（ops/ha_group.env.example）：没有 HA_LAN_URL 监控每轮都会报「监控出错」
GROUP="${PAM_HA_GROUP:-$REPO/ops/secrets/ha_group.env}"
[ -f "$GROUP" ] || GROUP="$(dirname "$HERE")/ops/secrets/ha_group.env"
if [ -f "$GROUP" ]; then
  G_LAN=$(bash -c 'set -a; . "$1" >/dev/null 2>&1; printf %s "${HA_LAN_URL:-}"' _ "$GROUP")
  [ -n "${LAN:-$G_LAN}" ] || { echo "组配置 ${GROUP} 里没有 HA_LAN_URL（见 ops/ha_group.env.example）"; exit 1; }
else
  [ -n "${LAN:-}" ] || { echo "找不到组配置 ops/secrets/ha_group.env（设 PAM_HA_GROUP 或 MONITOR_REPO），也没设 LAN"; exit 1; }
  GROUP=""
fi
[ -n "${MONITOR_SESSION:-}" ] || echo "提醒：没填 MONITOR_SESSION，只弹通知、写日志，不发会话消息。"
[ -f "$REPO/core/src/pam/core_env.py" ] || echo "提醒：$REPO/core 不是 Familiar 的 core 项目，设 MONITOR_REPO，否则每轮报「监控自身出错」。"

mkdir -p "$(dirname "$BIN")" "$(dirname "$LOG")" "$(dirname "$PLIST")"
install -m 0755 "$HERE/entry_monitor.sh" "$BIN"
install -m 0644 "$HERE/entry_probe.py" "$(dirname "$BIN")/entry_probe.py"   # 不在家时的公网探测，entry_monitor.sh 在自己旁边找它
install -m 0755 "$HERE/cn_path_check.sh" "$(dirname "$BIN")/cn_path_check.sh"   # 国内路径探测（入口 / 下载口 / familiar-cn1 重启次数），同样在自己旁边找
install -m 0644 "$HERE/mirror_probe.py" "$(dirname "$BIN")/mirror_probe.py"
install -m 0644 "$HERE/core_tunnel.py" "$(dirname "$BIN")/core_tunnel.py"   # entry_probe.py 的 from core_tunnel import core_url（缺了每轮报「监控自身出错」）

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- 常驻入口监控：每 ${INTERVAL} s 跑 ${BIN}（ops/entry_monitor.sh 的拷贝），配置 ${ENV_FILE}。安装 / 回滚：ops/install_entry_monitor.sh [--remove] -->
<plist version="1.0"><dict>
  <key>Label</key><string>${LABEL}</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>${BIN}</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PAM_MONITOR_ENV</key><string>${ENV_FILE}</string>
    <key>MONITOR_REPO</key><string>${REPO}</string>
    <key>PAM_HA_GROUP</key><string>${GROUP}</string>
  </dict>
  <key>StartInterval</key><integer>${INTERVAL}</integer>
  <key>RunAtLoad</key><false/>
  <key>StandardOutPath</key><string>${LOG}</string>
  <key>StandardErrorPath</key><string>${LOG}</string>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
</dict></plist>
EOF
plutil -lint "$PLIST" >/dev/null
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "已装 ${LABEL}：每 ${INTERVAL} s 一轮，组配置 ${GROUP:-无}，开关 ${ENV_FILE}，日志 ${LOG}"
if [[ "${1:-}" == --now ]]; then
  launchctl kickstart "$DOMAIN/$LABEL"
  echo "已触发一轮，看：tail -f ${LOG}"
fi
