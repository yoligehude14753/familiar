#!/bin/bash
# 干什么：给一台服务器上的 Familiar Core 开第二条公网路（不经 Cloudflare）：服务器反向 SSH → 自有中转机（有公网 IP、装了 Caddy）127.0.0.1:${EDGE_PORT}，
#         中转机 Caddy 以 https://<HA_EDGE_SITE>:8443 对外（Let's Encrypt），和 CF Tunnel 并联，App 谁快用谁。单元 familiar-edge1.service（开机自启）。
# 怎么跑：bash ops/public_edge_path.sh（可重复跑）；回滚：bash ops/public_edge_path.sh --remove（删 Caddy 站点块并 reload、停服务器上的隧道单元、只删自己那把键，familiartun 上没别的键了才删用户）
# 需要：ops/secrets/ha_group.env 的 HA_EDGE_HOST（中转机 IP）、HA_EDGE_KEY（本机登录中转机 ubuntu 用户的私钥）、HA_EDGE_SITE（对外域名；没有自己的域名可用 <ip 用横线连>.sslip.io 这类通配 DNS）；
#       HOST 默认组里优先级最高的那台。中转机上新建只能做端口转发的 familiartun 用户，不碰中转机上其他服务
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"
START_EDGE1="systemctl --user enable --now familiar-edge1.service; systemctl --user restart familiar-edge1.service"
EDGE="${HA_EDGE_HOST:?组配置里没有 HA_EDGE_HOST}"
EDGE_KEY="${HA_EDGE_KEY:?组配置里没有 HA_EDGE_KEY}"
SRV="${HOST:-${HA_FIRST_HOST:?设置 HOST=<ssh 别名> 或在组配置里写 HA_SERVERS}}"
EDGE_PORT="${EDGE_PORT:-18821}"        # 中转机回环上的转发口
CORE_PORT="${CORE_PORT:-18811}"        # Core 的 internet_port（不免登录）
SITE="${HA_EDGE_SITE:?组配置里没有 HA_EDGE_SITE}"
BIND="$(ipconfig getifaddr en0 2>/dev/null || true)"   # 本机走 Clash TUN 时 ssh 22 会被断，绑 en0
e() { ssh -i "$EDGE_KEY" ${BIND:+-o BindAddress=$BIND} -o ConnectTimeout=10 "ubuntu@$EDGE" "$@"; }

if [[ "${1:-}" == --remove ]]; then
  ssh "$SRV" 'systemctl --user disable --now familiar-edge1.service 2>/dev/null; rm -f ~/.config/systemd/user/familiar-edge1.service; systemctl --user daemon-reload'
  e "sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak-familiar-\$(date +%s) && sudo python3 -c \"import re,pathlib;p=pathlib.Path('/etc/caddy/Caddyfile');p.write_text(re.sub(r'\n# familiar-begin.*?# familiar-end\n','\n',p.read_text(),flags=re.S))\" && sudo caddy validate --config /etc/caddy/Caddyfile >/dev/null && sudo systemctl reload caddy; true"
  # 只删自己那把键（familiar-edge1）；familiartun 上没有别的键了才删用户
  e "sudo bash -s -- --file /home/familiartun/.ssh/authorized_keys --tag familiar-edge1 --remove" < "$(cd "$(dirname "$0")" && pwd)/authorized_key_merge.sh"
  e "if sudo awk '!/^[[:space:]]*(#|\$)/ {f=1} END {exit !f}' /home/familiartun/.ssh/authorized_keys 2>/dev/null; then echo '中转机 familiartun 上还有别的键，保留该用户'; else sudo userdel -r familiartun 2>/dev/null || true; fi"
  echo "已回滚：${SITE}"; exit 0
fi

# 1) 服务器：专用密钥
PUB="$(ssh "$SRV" '[ -f ~/.ssh/familiar_edge1 ] || ssh-keygen -q -t ed25519 -N "" -C familiar-edge1 -f ~/.ssh/familiar_edge1; cat ~/.ssh/familiar_edge1.pub')"

# 2) 中转机：familiartun 用户只许把 127.0.0.1:EDGE_PORT 反向转发进来，不给 shell
e "id familiartun >/dev/null 2>&1 || sudo useradd -m -s /usr/sbin/nologin familiartun
sudo install -d -m 700 -o familiartun -g familiartun /home/familiartun/.ssh"
# 只合并自己这一把（familiar-edge1），familiartun 上别的通道的键保留；先备份、写后校验、不过就还原并非零退出（ops/authorized_key_merge.sh）
AK_LINE="restrict,port-forwarding,permitlisten=\"127.0.0.1:${EDGE_PORT}\",command=\"/bin/false\" ${PUB}"
e "sudo bash -s -- --file /home/familiartun/.ssh/authorized_keys --tag familiar-edge1 --owner familiartun:familiartun --line $(printf %q "${AK_LINE}")" < "$(cd "$(dirname "$0")" && pwd)/authorized_key_merge.sh"

# 3) 中转机：Caddy 加站点块（已有就替换），先备份、validate 通过才 reload
e "sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak-familiar-\$(date +%s)
sudo python3 - <<'PY'
import re, pathlib
p = pathlib.Path('/etc/caddy/Caddyfile')
s = re.sub(r'\n# familiar-begin.*?# familiar-end\n', '\n', p.read_text(), flags=re.S)
s = s.rstrip('\n') + '''

# familiar-begin（ops/public_edge_path.sh 管理）
${SITE}:8443 {
  reverse_proxy 127.0.0.1:${EDGE_PORT} {
    flush_interval -1
  }
}
# familiar-end
'''
p.write_text(s)
PY
sudo caddy validate --config /etc/caddy/Caddyfile >/dev/null && sudo systemctl reload caddy"

# 4) 服务器：常驻反向隧道
ssh "$SRV" "ssh-keyscan -T 5 ${EDGE} 2>/dev/null | grep -v '^#' > ~/.ssh/familiar_edge1_known
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/familiar-edge1.service <<EOF
[Unit]
Description=Familiar 第二条公网路（中转机 127.0.0.1:${EDGE_PORT} → 本机 127.0.0.1:${CORE_PORT}，https://${SITE}:8443）
After=network-online.target

[Service]
ExecStart=/usr/bin/ssh -NT -i %h/.ssh/familiar_edge1 -o UserKnownHostsFile=%h/.ssh/familiar_edge1_known -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o TCPKeepAlive=yes -R 127.0.0.1:${EDGE_PORT}:127.0.0.1:${CORE_PORT} familiartun@${EDGE}
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
${START_EDGE1}
sleep 3; systemctl --user is-active familiar-edge1.service"
echo "第二条公网路：https://${SITE}:8443 → 中转机 127.0.0.1:${EDGE_PORT} → ${SRV} 127.0.0.1:${CORE_PORT}"
