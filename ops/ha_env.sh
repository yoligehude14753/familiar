# 部署公共参数与函数：被 core/scripts/deploy_*.sh 和 ops/ 下的部署脚本 source，不单独运行。文件名和 HA_ 前缀是主备时期留下的（主备层已删除，Core 单核），组配置字段沿用。
# 用法：source ops/ha_env.sh；所有参数都可用环境变量覆盖（见下方默认值）。
# 依赖：bash、ssh（服务器的 ssh 别名在 ~/.ssh/config）、tailscale（没给 HA_IP_<node> 时取 tailnet IP）
set -euo pipefail

REPO="${REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
PAM_PORT="${PAM_PORT:-18810}"
PAM_REMOTE_DIR="${PAM_REMOTE_DIR:-~/personal-ai-muse}"   # 远端代码目录（core/ 与 web/dist）
PAM_REMOTE_HOME="${PAM_REMOTE_HOME:-~/.pam}"             # 远端 PAM_HOME（数据，不随代码同步）
PAM_HA_TOKEN="${PAM_HA_TOKEN:-${REPO}/ops/secrets/ha.token}"  # 只用来定位密钥目录（worktree 里指向主工作区那份）；不入库、不打印
# 服务器组配置：ops/secrets/ha_group.env（不进 git），字段见 ops/ha_group.env.example。
PAM_HA_GROUP="${PAM_HA_GROUP:-$(dirname "${PAM_HA_TOKEN:-${REPO}/ops/secrets/ha.token}")/ha_group.env}"
# shellcheck disable=SC1090
[[ -f "${PAM_HA_GROUP}" ]] && source "${PAM_HA_GROUP}"
HA_SERVERS="${HA_SERVERS:-}"
PAM_MODEL_TOKEN="${PAM_MODEL_TOKEN:-$(dirname "${PAM_HA_GROUP}")/model-peer.token}"  # 组内模型反代共用 token（ops/model_peer_tunnels.sh 生成，0600，不入库）
HA_MODEL_PROBE_TIMEOUT_S="${HA_MODEL_PROBE_TIMEOUT_S:-}"   # 有 HA_MODEL_URL_* 时写进各台 [net] probe_timeout_s（见 ops/ha_group.env.example）
HA_WATCHDOG_CHECKS="${HA_WATCHDOG_CHECKS:-}"   # 公网巡检项「单元|地址」，空 = 不装巡检
HA_PUBLIC_URLS="${HA_PUBLIC_URLS:-}"           # 给客户端的公网入口（空格分隔，第一个是主入口）；空 = 只用中继
HA_RELAY_URL="${HA_RELAY_URL:-}"               # 中继地址（客户端最后才用；部署输入，运行时地址的来源是各台 familiar.env 的 PAM_RELAY_URL）
HA_SHARE_RELAY_URL="${HA_SHARE_RELAY_URL:-}"   # 共享算力中继（空格分隔，取第一个；deploy_core.sh 写进各台 familiar.env 的 PAM_SHARE_RELAY_URL；空 = 不改）
HA_CF_TUNNEL_ID="${HA_CF_TUNNEL_ID:-}"; HA_CF_HOSTNAME="${HA_CF_HOSTNAME:-}"   # Cloudflare Tunnel（ops/public_tunnel.sh）
HA_EDGE_HOST="${HA_EDGE_HOST:-}"; HA_EDGE_KEY="${HA_EDGE_KEY:-}"; HA_EDGE_SITE="${HA_EDGE_SITE:-}"   # 自有中转机反向隧道（ops/public_edge_path.sh）
HA_EDGE_BBR_NETS="${HA_EDGE_BBR_NETS:-}"   # 服务器出公网的网段（空格分隔）：中转机只对它们用 BBR（ops/edge_bbr.sh）
HA_HOME_SITE="${HA_HOME_SITE:-}"; HA_HOME_PORT="${HA_HOME_PORT:-28443}"; HA_HOME_NODE="${HA_HOME_NODE:-}"   # 家宽直连入口（ops/home_direct_path.sh）
HA_CN_HOST="${HA_CN_HOST:-}"; HA_CN_KEY="${HA_CN_KEY:-}"; HA_CN_USER="${HA_CN_USER:-root}"; HA_CN_PORT="${HA_CN_PORT:-28810}"; HA_CN_URL="${HA_CN_URL:-}"   # 国内入口（国内云主机反向隧道，ops/public_cn_path.sh）
HA_CF_DNS_TOKEN_FILE="${HA_CF_DNS_TOKEN_FILE:-}"; HA_CF_ZONE="${HA_CF_ZONE:-}"   # 同上：Cloudflare DNS 编辑 token 文件（默认 ops/secrets/cf_dns.token）、zone（默认从域名推）
HA_SYNC_DOMAIN="${HA_SYNC_DOMAIN:-}"           # Cloudflare 内部域名的上级域（ops/model_peer_tunnels.sh 建 model-<node>.<域>）
HA_LAN_URL="${HA_LAN_URL:-}"                   # 本机经局域网连 Core 的地址（ops/check_*.py 拿令牌用）
# HA_SERVERS 只部署第一台（Core 单核）；其余条目只用来给借模型的那台起 node_id、挂 HA_EXTRA_HOSTS_<node> 等按台配置
HA_FIRST_HOST="${HA_SERVERS%% *}"; HA_FIRST_HOST="${HA_FIRST_HOST#*:}"   # 没给 HOST 时默认部署的那台
HA_FIRST_NODE="${HA_SERVERS%% *}"; HA_FIRST_NODE="${HA_FIRST_NODE%%:*}"
RESERVED_NET="172.21."   # 全局规则：172.21.0.0/16 保留，任何地址落在里面就停

APPLY=0
for a in "$@"; do [[ "$a" == "--apply" ]] && APPLY=1; done

run() {  # 打印将执行的命令；--apply 时才执行
  printf '+ %s\n' "$*"
  if [[ ${APPLY} -eq 1 ]]; then eval "$@"; fi
}

guard_ip() {  # fail-closed：空、172.21.x.x、通配地址一律拒绝
  local ip="$1" what="$2"
  if [[ -z "$ip" || "$ip" == "${RESERVED_NET}"* || "$ip" == 0.0.0.0 ]]; then
    echo "停止：$what 的地址 '$ip' 为空或落在保留网段/通配地址" >&2; exit 3
  fi
}

remote_ip() {  # remote_ip <ssh-host>：tailnet IPv4
  ssh "$1" 'tailscale ip -4 2>/dev/null | head -1'
}

node_var() {  # node_var <前缀> <node_id>：取按台配置的变量，如 node_var HA_SYNC srv-a → $HA_SYNC_srv_a
  local v="${1}_${2//-/_}"; echo "${!v:-}"
}

node_of_host() {  # node_of_host <ssh 别名> → node_id：HA_SERVERS 里的别名或 HA_HOSTS_<node> 里的任一别名；都查不到就用别名本身
  local e n a; for e in ${HA_SERVERS}; do
    n="${e%%:*}"; [[ "${e#*:}" == "$1" ]] && { echo "$n"; return; }
    for a in $(node_var HA_HOSTS "$n"); do [[ "$a" == "$1" ]] && { echo "$n"; return; }; done
  done; echo "$1"
}

peer_model_args() {  # peer_model_args [本机 node_id]：组配置所有 HA_MODEL_URL_<node> → deploy_config 的 --peer-model 参数；
  # 先按 HA_SERVERS 顺序，再按变量名排其余（单机部署时借模型的那台不在 HA_SERVERS 里）；跳过本机
  local me="${1:-}" e k v order="" done=" " out=""
  for e in ${HA_SERVERS}; do k="${e%%:*}"; order+=" ${k//-/_}"; done
  for k in ${order} $(compgen -v HA_MODEL_URL_ | sed 's/^HA_MODEL_URL_//' | sort); do
    [[ "${done}" == *" ${k} "* || "${k}" == "${me//-/_}" ]] && continue
    done+="${k} "; v="HA_MODEL_URL_${k}"; [[ -n "${!v:-}" ]] && out+=" --peer-model ${k//_/-}=${!v}"
  done
  [[ -n "${out}" && -n "${HA_MODEL_PROBE_TIMEOUT_S}" ]] && out+=" --probe-timeout ${HA_MODEL_PROBE_TIMEOUT_S}"
  echo "${out# }"
}

server_host() {  # server_host <node_id> → ssh 别名
  local e; for e in ${HA_SERVERS}; do [[ "${e%%:*}" == "$1" ]] && { echo "${e#*:}"; return; }; done; echo "$1"
}

server_ip() {  # server_ip <node_id>：Core 监听的地址。HA_IP_<node>（旧名 IP_<node>）> ssh 那台取 tailnet IP
  local n="$1" ip
  ip="$(node_var HA_IP "$n")"; [[ -n "$ip" ]] || ip="$(node_var IP "$n")"
  [[ -n "$ip" ]] && { echo "$ip"; return; }
  if [[ ${APPLY} -eq 1 ]]; then remote_ip "$(server_host "$n")"; else echo "<${n}-tailnet-ip>"; fi
}
