#!/bin/bash
# 干什么：在服务器上装公网巡检定时器，并清掉主备时期留下的公网单元硬锁。deploy_core.sh 部署时远程调用（随 core/ 同步过去）。
#   unlock ["<巡检项…>"]：删掉所有 ha-lock.conf（主备层已删除，以前的硬锁 drop-in），单元恢复 enable、单元文件里原来的 Restart=always；不主动 start。
#        给了巡检项就装巡检定时器。
#   watchdog "<巡检项>"：只装 / 更新巡检定时器。--remove-watchdog：删定时器。
# 怎么跑：bash core/scripts/ha_units.sh unlock "familiar-tunnel.service|cf"；可重复跑。
#         本地测试：SYSTEMD_USER_DIR=<临时目录> SYSTEMCTL=<假命令> bash core/scripts/ha_units.sh …
set -euo pipefail
D="${SYSTEMD_USER_DIR:-$HOME/.config/systemd/user}"; SYSTEMCTL="${SYSTEMCTL:-systemctl --user}"
HERE="$(cd "$(dirname "$0")" && pwd)"
PAM_HOME="${PAM_HOME:-$HOME/.pam}"; PAM_PORT="${PAM_PORT:-18810}"
WD=familiar-public-watchdog

watchdog() {  # watchdog <巡检项>
  mkdir -p "$D"
  cat > "$D/$WD.service" <<EOF
[Unit]
Description=Familiar 公网单元巡检（隧道不转发时重启；core/scripts/public_watchdog.sh）
[Service]
Type=oneshot
Environment=PAM_HOME=${PAM_HOME}
Environment=PAM_PORT=${PAM_PORT}
Environment="WD_CHECKS=$1"
ExecStart=/bin/bash ${HERE}/public_watchdog.sh
EOF
  cat > "$D/$WD.timer" <<EOF
[Unit]
Description=Familiar 公网单元巡检，每分钟一次
[Timer]
OnBootSec=1min
OnUnitActiveSec=60s
AccuracySec=5s
[Install]
WantedBy=timers.target
EOF
  rm -f "$HOME/.local/bin/familiar-public-watchdog"  # 旧版巡检脚本（ops/heyi_public_watchdog.sh 装的）
  $SYSTEMCTL daemon-reload
  $SYSTEMCTL enable --now "$WD.timer" >/dev/null 2>&1 || $SYSTEMCTL enable "$WD.timer"
}

case "${1:-}" in
  unlock)
    shopt -s nullglob
    for f in "$D"/*.d/ha-lock.conf; do
      u="$(basename "$(dirname "$f")" .d)"; rm -f "$f"; rmdir "$(dirname "$f")" 2>/dev/null || true
      $SYSTEMCTL enable "$u" 2>/dev/null || true; echo "已去硬锁：${u}（恢复开机自启）"
    done
    $SYSTEMCTL daemon-reload
    if [ -n "${2:-}" ]; then watchdog "$2"; fi
    ;;
  watchdog) watchdog "${2:-}" ;;
  --remove-watchdog)
    $SYSTEMCTL disable --now "$WD.timer" 2>/dev/null || true
    rm -f "$D/$WD.service" "$D/$WD.timer" "$HOME/.local/bin/familiar-public-watchdog"; $SYSTEMCTL daemon-reload
    ;;
  *) echo "用法：$0 unlock [\"<巡检项…>\"] | watchdog \"<巡检项>\" | --remove-watchdog" >&2; exit 2 ;;
esac
