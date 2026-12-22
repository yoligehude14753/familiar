#!/bin/bash
# 干什么：把服务器组里各台的本机模型（OpenAI 兼容接口，默认 127.0.0.1:18099）经 Cloudflare 内部域名 <PREFIX>-<node>.<DOMAIN> 给组内其他服务器当备用：
#         每台装 model-peer-proxy.service（127.0.0.1:PROXY_PORT，Bearer token 鉴权，只放行 /v1/models 和 /v1/chat/completions）和 model-peer-tunnel.service（cloudflared）。
#         用的人把打印出的 HA_MODEL_URL_<node>=https://…/v1 写进组配置 ops/secrets/ha_group.env，发版时 deploy_core.sh 把它和 token 交给别的服务器的 Core。
# 怎么跑：[DOMAIN=…] [MODEL_SERVERS="node:ssh别名 …"] [PREFIX=model] bash ops/model_peer_tunnels.sh（可重复跑）；回滚：同样的变量加 --remove，再到 Cloudflare 面板删 CNAME。
# 需要：本机 cloudflared 已登录（~/.cloudflared/cert.pem）、ssh 到各台、各台 python3 + aiohttp。MODEL_SERVERS 默认取组配置的 HA_SERVERS，DOMAIN 默认 HA_SYNC_DOMAIN。不碰别的 cloudflared 单元和模型服务本身。
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"   # 组配置 ops/secrets/ha_group.env、PAM_MODEL_TOKEN；worktree 里跑设 PAM_HA_TOKEN=<主仓>/ops/secrets/ha.token
MODEL_SERVERS="${MODEL_SERVERS:-${HA_SERVERS:-}}"          # node_id:ssh 别名，空格分隔；只列要把模型借给别人的那几台
DOMAIN="${DOMAIN:-${HA_SYNC_DOMAIN:-}}"   # 内部域名后缀（Cloudflare 上你的域名）
PREFIX="${PREFIX:-model}"                  # 域名 = 隧道名 = <PREFIX>-<node>
MODEL_PORT="${MODEL_PORT:-18099}"; PROXY_PORT="${PROXY_PORT:-18097}"
TOKEN_FILE="${PAM_MODEL_TOKEN}"   # 组内共用；deploy_core.sh 同样从这里分发给 Core
[[ -n "${MODEL_SERVERS}" ]] || { echo "设 MODEL_SERVERS=\"node:ssh别名 …\"，或在 ${PAM_HA_GROUP} 写 HA_SERVERS" >&2; exit 2; }
[[ -n "${DOMAIN}" ]] || { echo "设 DOMAIN（Cloudflare 上你的域名），或在组配置写 HA_SYNC_DOMAIN" >&2; exit 2; }
tid() { cloudflared tunnel list -o json 2>/dev/null | python3 -c "import json,sys; print(next((t['id'] for t in json.load(sys.stdin) if t['name']=='$1'),''))"; }

if [[ "${1:-}" == --remove ]]; then
  for e in ${MODEL_SERVERS}; do
    node="${e%%:*}"; host="${e#*:}"; name="${PREFIX}-${node}"
    ssh "$host" "systemctl --user disable --now model-peer-tunnel.service model-peer-proxy.service 2>/dev/null || true
      rm -f ~/.config/systemd/user/model-peer-tunnel.service ~/.config/systemd/user/model-peer-proxy.service ~/.cloudflared/model-peer.yml
      rm -rf ~/.local/share/model-peer ~/.config/model-peer; systemctl --user daemon-reload"
    cloudflared tunnel cleanup "$name" >/dev/null 2>&1 || true
    cloudflared tunnel delete "$name" || true
    echo "${node}：已停并删 model-peer-* 单元、删隧道 ${name}；请到 Cloudflare 面板删 CNAME ${name}.${DOMAIN}，并从组配置删 HA_MODEL_URL_${node//-/_}"
  done
  exit 0
fi

[[ -s "$TOKEN_FILE" ]] || { mkdir -p "$(dirname "$TOKEN_FILE")"; (umask 077; openssl rand -hex 32 > "$TOKEN_FILE"); }
for e in ${MODEL_SERVERS}; do
  node="${e%%:*}"; host="${e#*:}"; name="${PREFIX}-${node}"; fqdn="${name}.${DOMAIN}"
  ssh "$host" "/usr/bin/python3 -c 'import aiohttp'" || { echo "${host} 缺 python3 aiohttp（pip install --user aiohttp）" >&2; exit 2; }
  id="$(tid "$name")"
  [[ -n "$id" ]] || { cloudflared tunnel create "$name" >/dev/null; id="$(tid "$name")"; }
  [[ -n "$id" ]] || { echo "建隧道 ${name} 失败" >&2; exit 2; }
  cloudflared tunnel route dns --overwrite-dns "$name" "$fqdn" >/dev/null 2>&1 || cloudflared tunnel route dns "$name" "$fqdn" >/dev/null
  cred="${HOME}/.cloudflared/${id}.json"
  [[ -f "$cred" ]] || { echo "缺 ${cred}（隧道建在别的机器上？）" >&2; exit 2; }
  ssh "$host" "mkdir -p ~/.cloudflared ~/.config/systemd/user ~/.config/model-peer ~/.local/share/model-peer && umask 077 && cat > ~/.cloudflared/${id}.json" < "$cred"
  ssh "$host" "umask 077 && cat > ~/.config/model-peer/token" < "$TOKEN_FILE"
  ssh "$host" "cat > ~/.local/share/model-peer/model_peer_proxy.py" < "${REPO}/ops/model_peer_proxy.py"
  ssh "$host" "cat > ~/.cloudflared/model-peer.yml <<EOF
tunnel: ${id}
credentials-file: \$HOME/.cloudflared/${id}.json
protocol: http2
ingress:
  - hostname: ${fqdn}
    service: http://127.0.0.1:${PROXY_PORT}
  - service: http_status:404
EOF
CF=\$(command -v cloudflared || echo /usr/local/bin/cloudflared)
cat > ~/.config/systemd/user/model-peer-proxy.service <<EOF
[Unit]
Description=组内备用模型鉴权反代（127.0.0.1:${PROXY_PORT} Bearer → 127.0.0.1:${MODEL_PORT}；ops/model_peer_tunnels.sh）
[Service]
Environment=LISTEN_PORT=${PROXY_PORT} UPSTREAM=http://127.0.0.1:${MODEL_PORT} TOKEN_FILE=%h/.config/model-peer/token
ExecStart=/usr/bin/python3 %h/.local/share/model-peer/model_peer_proxy.py
Restart=always
RestartSec=3
[Install]
WantedBy=default.target
EOF
cat > ~/.config/systemd/user/model-peer-tunnel.service <<EOF
[Unit]
Description=组内备用模型内部域名（${fqdn} → 127.0.0.1:${PROXY_PORT}；ops/model_peer_tunnels.sh）
After=network-online.target model-peer-proxy.service
[Service]
ExecStart=\$CF tunnel --config %h/.cloudflared/model-peer.yml --no-autoupdate run
Restart=always
RestartSec=5
[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload && systemctl --user enable model-peer-proxy.service model-peer-tunnel.service >/dev/null 2>&1 \
  && systemctl --user restart model-peer-proxy.service model-peer-tunnel.service && sleep 3 \
  && systemctl --user is-active model-peer-proxy.service model-peer-tunnel.service >/dev/null"
  echo "${node}: https://${fqdn} → ${host} 127.0.0.1:${PROXY_PORT} → 模型 ${MODEL_PORT}（隧道 ${id}）"
  echo "  组配置 ${PAM_HA_GROUP} 加一行：HA_MODEL_URL_${node//-/_}=https://${fqdn}/v1"
done
