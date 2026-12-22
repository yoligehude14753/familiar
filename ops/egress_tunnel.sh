#!/bin/bash
# 干什么：给一台国内服务器上的 Familiar Core 开一个到境外出口机的模型出口：服务器上的 systemd --user 单元 familiar-egress.service 跑
#         `ssh -N -D 127.0.0.1:<端口> familiargress@<出口机>`（SOCKS5，只听本机回环），Core 的 [llm] egress_proxy = socks5h://127.0.0.1:<端口>，
#         海外模型服务商（OpenAI / Anthropic / Gemini …）的请求经它出去，国内服务商和本机模型照旧直连（core/src/pam/guard/egress.py）。
# 怎么跑：bash ops/egress_tunnel.sh            只读检查（服务器端口是否空着、能否 ssh 到出口机、出口机上有没有这个用户），什么都不改
#         bash ops/egress_tunnel.sh --apply    安装 / 更新（可重复跑）；装完从服务器经隧道 curl 三家服务商验证握手
#         bash ops/egress_tunnel.sh --remove   回滚：停掉并删除服务器上的单元和专用 key，删掉出口机上这台的那行 key（没有别的行了就删用户）
#         HOST=<ssh 别名> 换一台服务器（默认组里优先级最高的那台）；同一组的每台服务器各跑一次，各用自己的 key。
# 需要：ops/secrets/ha_group.env 的 HA_EGRESS_HOST（出口机 IP；不写 = HA_EDGE_HOST）、HA_EGRESS_KEY（本机登录出口机 ubuntu 用户的私钥；不写 = HA_EDGE_KEY），
#       可选 HA_EGRESS_PORT（服务器本机 SOCKS 端口，默认 18830）、HA_EGRESS_PORTS（出口机许连的目标端口，空格分隔，默认 443）。
#       装好后在组配置里写 HA_EGRESS_PROXY=socks5h://127.0.0.1:<端口>（或按台 HA_EGRESS_PROXY_<node>），下次部署 Core 时写进 config.toml。
# 影响面：服务器上只新增 ~/.ssh/familiar_egress{,.pub,_known} 和 familiar-egress.service，不动别的单元；出口机上只新增 familiargress 用户（nologin，
#         authorized_keys 里每行 restrict + port-forwarding + permitopen 只许连 *:443，没有 shell / pty / 反向转发 / agent 转发），不改 sshd 配置、不动别的服务。
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"
MODE=check
for a in "$@"; do case "$a" in --apply) MODE=apply ;; --remove) MODE=remove ;; esac; done
EDGE="${HA_EGRESS_HOST:-${HA_EDGE_HOST:?组配置里没有 HA_EGRESS_HOST（或 HA_EDGE_HOST）}}"
EDGE_KEY="${HA_EGRESS_KEY:-${HA_EDGE_KEY:?组配置里没有 HA_EGRESS_KEY（或 HA_EDGE_KEY）}}"
SRV="${HOST:-${HA_FIRST_HOST:?设置 HOST=<ssh 别名> 或在组配置里写 HA_SERVERS}}"
NODE="$(node_of_host "${SRV}")"
PORT="${HA_EGRESS_PORT:-18830}"
PORTS="${HA_EGRESS_PORTS:-443}"
EUSER=familiargress
TAG="familiar-egress-${NODE}"   # 出口机上这台服务器那行 key 的注释：按它替换 / 删除，不碰别的服务器的行
UNIT=familiar-egress.service
[[ "${PORT}" =~ ^[0-9]+$ && "${NODE}" =~ ^[A-Za-z0-9._-]+$ && "${EDGE}" =~ ^[A-Za-z0-9.:-]+$ && "${PORTS}" =~ ^[0-9\ ]+$ ]] || { echo "端口 / 节点名 / 出口机地址格式不对" >&2; exit 2; }
PERMIT="$(for p in ${PORTS}; do printf 'permitopen="*:%s",' "$p"; done)"
BIND="$(ipconfig getifaddr en0 2>/dev/null || true)"   # 本机走 Clash TUN 时 ssh 22 会被断，绑 en0
e() { ssh -i "${EDGE_KEY}" ${BIND:+-o BindAddress=${BIND}} -o BatchMode=yes -o ConnectTimeout=15 "ubuntu@${EDGE}" "$@"; }
s() { ssh -o BatchMode=yes -o ConnectTimeout=15 "${SRV}" "$@"; }
echo "# 出口：${NODE}（${SRV}）127.0.0.1:${PORT} → ${EUSER}@${EDGE}（只许连端口 ${PORTS}）"

if [[ "${MODE}" == check ]]; then
  s "systemctl --user is-active ${UNIT} 2>/dev/null | sed 's/^/单元 ${UNIT}：/'; ss -ltn | grep -q '127.0.0.1:${PORT} ' && echo '端口 ${PORT}：已在监听' || echo '端口 ${PORT}：空着'
     timeout 8 bash -c '</dev/tcp/${EDGE}/22' 2>/dev/null && echo '服务器 → 出口机 22：通' || echo '服务器 → 出口机 22：不通'
     ls ~/.ssh/familiar_egress 2>/dev/null | sed 's/^/专用 key：/' || true"
  e "id ${EUSER} >/dev/null 2>&1 && echo '出口机用户 ${EUSER}：已有，key 行数 '\$(sudo grep -c . /home/${EUSER}/.ssh/authorized_keys 2>/dev/null || echo 0) || echo '出口机用户 ${EUSER}：没有'"
  echo "# 只读检查完毕；--apply 安装，--remove 回滚"
  exit 0
fi

if [[ "${MODE}" == remove ]]; then
  s "systemctl --user disable --now ${UNIT} 2>/dev/null; rm -f ~/.config/systemd/user/${UNIT} ~/.ssh/familiar_egress ~/.ssh/familiar_egress.pub ~/.ssh/familiar_egress_known; systemctl --user daemon-reload"
  e "sudo bash -s -- --file /home/${EUSER}/.ssh/authorized_keys --tag ${TAG} --remove" < "$(cd "$(dirname "$0")" && pwd)/authorized_key_merge.sh"
  e "sudo awk '!/^[[:space:]]*(#|\$)/ {f=1} END {exit !f}' /home/${EUSER}/.ssh/authorized_keys 2>/dev/null || sudo userdel -r ${EUSER} 2>/dev/null || true"
  echo "已回滚：${NODE} 的 ${UNIT} 和出口机上的 ${TAG}；组配置里的 HA_EGRESS_PROXY 记得删掉，下次部署 Core 时就直连"
  exit 0
fi

# 1) 服务器：端口要空着（别的程序占了就停，不抢）
s "ss -ltn | grep -q '127.0.0.1:${PORT} ' && ! systemctl --user is-active -q ${UNIT}" && { echo "服务器 127.0.0.1:${PORT} 已被别的程序占用，换 HA_EGRESS_PORT" >&2; exit 1; }
# 2) 服务器：专用 key（只用于这条隧道）
PUB="$(s "[ -f ~/.ssh/familiar_egress ] || ssh-keygen -q -t ed25519 -N '' -C ${TAG} -f ~/.ssh/familiar_egress; cat ~/.ssh/familiar_egress.pub")"
PUB="$(echo "${PUB}" | awk '{print $1, $2}') ${TAG}"
[[ "${PUB}" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+\ ${TAG}$ ]] || { echo "服务器上的公钥格式不对" >&2; exit 1; }
# 3) 出口机：familiargress 用户只能做本地端口转发（-D），只许连 PORTS；没有 shell
e "id ${EUSER} >/dev/null 2>&1 || sudo useradd -m -s /usr/sbin/nologin ${EUSER}
sudo install -d -m 700 -o ${EUSER} -g ${EUSER} /home/${EUSER}/.ssh"
# 只合并这台服务器那一行（注释 ${TAG}），别的服务器的行保留；先备份、写后校验、不过就还原并非零退出（ops/authorized_key_merge.sh）
AK_LINE="restrict,port-forwarding,${PERMIT}command=\"/bin/false\" ${PUB}"
e "sudo bash -s -- --file /home/${EUSER}/.ssh/authorized_keys --tag ${TAG} --owner ${EUSER}:${EUSER} --line $(printf %q "${AK_LINE}")" < "$(cd "$(dirname "$0")" && pwd)/authorized_key_merge.sh"
# 4) 服务器：常驻单元（断了 5 s 后重连，不放弃）
s "ssh-keyscan -T 5 ${EDGE} 2>/dev/null | grep -v '^#' > ~/.ssh/familiar_egress_known
test -s ~/.ssh/familiar_egress_known || { echo '拿不到出口机的主机公钥' >&2; exit 1; }
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/${UNIT} <<EOF
[Unit]
Description=Familiar 模型出口（127.0.0.1:${PORT} SOCKS5 → ${EUSER}@${EDGE}，海外模型服务商经它出去；ops/egress_tunnel.sh）
After=network-online.target
StartLimitIntervalSec=0

[Service]
ExecStart=/usr/bin/ssh -NT -D 127.0.0.1:${PORT} -i %h/.ssh/familiar_egress -o IdentitiesOnly=yes -o UserKnownHostsFile=%h/.ssh/familiar_egress_known -o StrictHostKeyChecking=yes -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o TCPKeepAlive=yes -o ControlMaster=no -o ControlPath=none ${EUSER}@${EDGE}
Restart=on-failure
RestartSec=5
Nice=10

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable ${UNIT} >/dev/null 2>&1
systemctl --user restart ${UNIT}
sleep 4; systemctl --user is-active ${UNIT}"
# 5) 验证：经隧道握手三家（401 / 404 / 400 也算通：说明 TLS 和 HTTP 都到了服务商）
s "for u in https://api.openai.com/v1/models https://api.anthropic.com/v1/models https://generativelanguage.googleapis.com/v1beta/models; do
  curl -s -o /dev/null -m 15 --socks5-hostname 127.0.0.1:${PORT} -w \"\$u %{http_code}\n\" \$u || echo \"\$u 失败\"; done"
echo "# 在组配置（ops/secrets/ha_group.env）里加：HA_EGRESS_PROXY=socks5h://127.0.0.1:${PORT}（只给这台：HA_EGRESS_PROXY_${NODE//-/_}=…），下次部署 Core 时写进 [llm] egress_proxy"
echo "# 回滚：HOST=${SRV} bash ops/egress_tunnel.sh --remove"
