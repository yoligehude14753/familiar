#!/bin/bash
# 干什么：在服务器上装 / 更新「公网单元巡检」定时器（每分钟跑一次 core/scripts/public_watchdog.sh）：隧道进程活着但不转发时重启（HA_WATCHDOG_CHECKS）。
#         deploy_core.sh 每次部署都会装，这个脚本用于只改巡检、不重新部署 Core 的时候。
# 怎么跑：[HOST=<ssh 别名>] bash ops/public_watchdog.sh；回滚：bash ops/public_watchdog.sh --remove
# 需要：ops/secrets/ha_group.env（HA_SERVERS、HA_WATCHDOG_CHECKS，见 ops/ha_group.env.example）；服务器上已部署 Core（脚本随 core/ 同步）
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"
UNITS_SH="PAM_HOME=${PAM_REMOTE_HOME} PAM_PORT=${PAM_PORT} bash ${PAM_REMOTE_DIR}/core/scripts/ha_units.sh"
h="${HOST:-${HA_FIRST_HOST:?设置 HOST=<ssh 别名>}}"
if [[ "${1:-}" == --remove ]]; then
  ssh "$h" "${UNITS_SH} --remove-watchdog"; echo "${h}：已删公网巡检"; exit 0
fi
ssh "$h" "${UNITS_SH} watchdog '${HA_WATCHDOG_CHECKS}' && systemctl --user list-timers familiar-public-watchdog.timer --no-pager | head -2; tail -n 3 ~/.pam/logs/public-watchdog.log 2>/dev/null; true"
echo "${h}：公网巡检已装（巡检项：${HA_WATCHDOG_CHECKS:-无}）"
