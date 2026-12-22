#!/bin/bash
# 干什么：给一台服务器上的 Familiar Core 开 Cloudflare Tunnel 公网入口：<HA_CF_HOSTNAME> → 127.0.0.1:18811（Core 的 internet_port，不免登录），并在 Core 配置写 internet_url。
#         单元 familiar-tunnel.service（开机自启）。
# 怎么跑：bash ops/public_tunnel.sh（可重复跑；隧道和 DNS 先在本机 `cloudflared tunnel create <名字>` + `cloudflared tunnel route dns <名字> <域名>` 建好）
# 需要：ops/secrets/ha_group.env 的 HA_CF_TUNNEL_ID、HA_CF_HOSTNAME（HOST 默认组里优先级最高的那台）；本机 ~/.cloudflared/<TUNNEL_ID>.json 凭据；服务器上 /usr/local/bin/cloudflared。不改服务器上其他隧道
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"
START_TUNNEL="systemctl --user enable --now familiar-tunnel.service; systemctl --user restart familiar-tunnel.service"
HOST="${HOST:-${HA_FIRST_HOST:?设置 HOST=<ssh 别名> 或在组配置里写 HA_SERVERS}}"
TUNNEL_ID="${HA_CF_TUNNEL_ID:?组配置里没有 HA_CF_TUNNEL_ID}"
DOMAIN="${HA_CF_HOSTNAME:?组配置里没有 HA_CF_HOSTNAME}"
PORT="${PORT:-18811}"
EXTRA_URLS=""   # 其他公网入口（HA_PUBLIC_URLS 里除了 Cloudflare 这个以外的），逗号分隔，写进名册
for u in ${HA_PUBLIC_URLS}; do [[ "$u" == "https://${DOMAIN}" ]] || EXTRA_URLS+="${EXTRA_URLS:+,}$u"; done
YML="${HA_CF_CONFIG:-familiar-tunnel.yml}"   # 服务器上 ~/.cloudflared/ 下的配置文件名（组配置 HA_CF_CONFIG，已有部署用了别的名字就写它）
CRED="${HOME}/.cloudflared/${TUNNEL_ID}.json"

[[ -f "$CRED" ]] || { echo "缺隧道凭据 $CRED"; exit 1; }
scp -q "$CRED" "${HOST}:.cloudflared/${TUNNEL_ID}.json"
ssh "$HOST" "chmod 600 ~/.cloudflared/${TUNNEL_ID}.json
cat > ~/.cloudflared/${YML} <<EOF
tunnel: ${TUNNEL_ID}
credentials-file: \$HOME/.cloudflared/${TUNNEL_ID}.json
protocol: http2
ingress:
  - hostname: ${DOMAIN}
    service: http://127.0.0.1:${PORT}
  - service: http_status:404
EOF
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/familiar-tunnel.service <<EOF
[Unit]
Description=Familiar 公网入口（${DOMAIN} → 127.0.0.1:${PORT}）
After=network-online.target

[Service]
ExecStart=/usr/local/bin/cloudflared tunnel --config %h/.cloudflared/${YML} --no-autoupdate run
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
# Core 配置：[gateway] 写入 internet_url / internet_port（已有就替换）
python3 - <<'PY'
import re, pathlib
p = pathlib.Path.home() / '.pam/config.toml'
s = p.read_text()
s = re.sub(r'(?m)^internet_(url|port) = .*\n', '', s)
s = s.replace('[gateway]\n', '[gateway]\ninternet_url = \"https://${DOMAIN}${EXTRA_URLS:+,${EXTRA_URLS}}\"\ninternet_port = ${PORT}\n', 1)
p.write_text(s)
PY
systemctl --user daemon-reload
${START_TUNNEL}
systemctl --user is-active familiar-tunnel.service"
echo "隧道已起：https://${DOMAIN} → ${HOST} 127.0.0.1:${PORT}（Core 重新部署后生效）"
