#!/bin/bash
# 干什么：把 Core 部署到 HOST（默认组配置 ops/secrets/ha_group.env 里 HA_SERVERS 的第一台）。Core 单核（主备层已删除），只部署这一台。发版脚本调它代替直接调 deploy_core.sh。
# 怎么跑：[HOST=<ssh 别名>] [PAM_OTA_DIR=...] ops/deploy_group.sh [--apply]；失败重试 3 次，最终失败退出 1
# 需要：同 core/scripts/deploy_core.sh；PAM_HA_TOKEN 指向主工作区 ops/secrets/ha.token 时，组配置读它旁边的 ha_group.env
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOST="${HOST:-$(REPO="${REPO}" bash -c 'source "${REPO}/ops/ha_env.sh" >/dev/null; echo "${HA_FIRST_HOST}"' 2>/dev/null)}"
[[ -n "${HOST}" ]] || { echo "设置 HOST=<ssh 别名>，或在 ops/secrets/ha_group.env 写 HA_SERVERS" >&2; exit 2; }
echo "# 部署 ${HOST}"
for i in 1 2 3; do
  "${REPO}/core/scripts/deploy_core.sh" "${HOST}" "$@" && exit 0
  [[ $i == 3 ]] && { echo "# ${HOST} 部署连续 3 次失败" >&2; exit 1; }
  echo "# ${HOST} 部署失败，重试 $i"; sleep 15
done
