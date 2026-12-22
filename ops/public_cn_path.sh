#!/bin/bash
# 干什么：给服务器上的 Familiar Core 开一条「国内入口」（不经 Cloudflare、不出境）：服务器反向 SSH → 国内云主机（有公网 IP）127.0.0.1:${TUN_PORT}，
#         云主机上 systemd-socket-proxyd 把 0.0.0.0:<HA_CN_PORT> 转给它，对外就是 http://<公网IP>:<HA_CN_PORT>。照 ops/public_edge_path.sh 搬的，差别：
#         不用域名、不用 Caddy / 证书（国内云主机上没备案的域名会被拦）——这条入口是明文 HTTP，只跑 Noise（/v1/noise）和不带令牌的 /v1/health，
#         客户端钉着 Core 公钥才连它（Android AuthApi.noiseOnly；Core 名册只下发给安卓端，auth.NOISE_ENTRY_PLATFORMS）。
#         云主机上只新增：familiartun 用户（只许反向转发这一个端口、没有 shell）、familiar-cn-front.socket / .service 两个单元；不碰别的服务。
#         sshd 只加一份 /etc/ssh/sshd_config.d/60-familiar-cn.conf（ClientAlive 15 秒 × 4）：断网后云主机这头 60 秒内认出死连接、放出转发口，
#         不然旧会话一直占着 TUN_PORT，服务器连回来时转发失败（ExitOnForwardFailure），要等 TCP keepalive 两小时。
#         另装限额（防异常流量跑出账单，按量计费的云主机出向流量要钱）：/usr/local/sbin/familiar-cn-limit + familiar-cn-limit.service（开机加 tc 限速：
#         对外端口出、入各 HA_CN_RATE_MBIT；iptables 只计数不拦）+ familiar-cn-meter.timer（每 5 分钟记一次，当月进出合计超过 HA_CN_MONTH_GB
#         就停掉 familiar-cn-front，下个月自动恢复；入向经隧道再发给服务器，也算出向流量，所以进出都计）。转发同时最多 HA_CN_CONN_MAX 条连接。
#         eth 上原来的根 qdisc 不是系统默认（mq / fq_codel / pfifo_fast）时不加限速，只计量。
#         服务器上新增：密钥 ~/.ssh/familiar_cn1、单元 familiar-cn1.service（systemd --user，开机自启）。
# 怎么跑：bash ops/public_cn_path.sh            只读检查：云主机能不能登、端口空不空、已有监听、systemd-socket-proxyd 在不在；打印将做的事
#         bash ops/public_cn_path.sh --apply    安装（可重复跑），装完从本机和服务器各探一次 http://<IP>:<端口>/v1/health
#         bash ops/public_cn_path.sh --remove   回滚：停并删两边的单元、删云主机的 familiartun 用户；不动别的
# 需要：ops/secrets/ha_group.env 的 HA_CN_HOST（云主机公网 IP）、HA_CN_KEY（本机登录云主机的私钥）、HA_CN_USER（默认 root；非 root 要能免密 sudo）、
#       HA_CN_PORT（对外端口，默认 28810；云厂商安全组要放行这个 TCP 端口入站，脚本管不到）。HOST 默认组里优先级最高的那台。
#       限额：HA_CN_RATE_MBIT（默认 20）、HA_CN_CONN_MAX（默认 64）、HA_CN_MONTH_GB（默认 30，0 = 不设预算）。
#       用量：ssh 云主机后 familiar-cn-limit status。
# 装完还要做（脚本会打印）：在组配置写 HA_CN_HOST / HA_CN_PORT 后重跑 core/scripts/deploy_core.sh（渲染 [gateway] cn_url，别手改线上文件）；手改的话是追加 http://<IP>:<端口>（放在 https 入口后面——分享链接取第一条；
#       客户端同档谁先探通用谁，国内这条自然最快），重启 pam-core 生效；HA_PUBLIC_URLS 不用加（安装包种子里的地址没有 Core 公钥时不会用明文入口）。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "${HERE}/ha_env.sh"

MODE=check
for a in "$@"; do
  case "$a" in
    --apply) MODE=apply ;; --remove) MODE=remove ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "未知参数 ${a}（支持 --apply / --remove）" >&2; exit 2 ;;
  esac
done

CN="${HA_CN_HOST:?组配置里没有 HA_CN_HOST（国内云主机公网 IP）}"
CN_KEY="${HA_CN_KEY:?组配置里没有 HA_CN_KEY（本机登录云主机的私钥）}"; CN_KEY="${CN_KEY/#\~/$HOME}"
CN_USER="${HA_CN_USER:-root}"
PORT="${HA_CN_PORT:-28810}"            # 对外端口
TUN_PORT="${TUN_PORT:-18821}"          # 云主机回环上的转发口
CORE_PORT="${CORE_PORT:-18811}"        # Core 的 internet_port（不免登录）
RATE="${HA_CN_RATE_MBIT:-20}"; CONN_MAX="${HA_CN_CONN_MAX:-64}"; MONTH_GB="${HA_CN_MONTH_GB:-30}"
for v in RATE CONN_MAX MONTH_GB; do [[ "${!v}" =~ ^[0-9]+$ ]] || { echo "${v}='${!v}' 要是整数" >&2; exit 2; }; done
SRV="${HOST:-${HA_FIRST_HOST:?设置 HOST=<ssh 别名> 或在组配置里写 HA_SERVERS}}"
[[ "${CN}" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || { echo "HA_CN_HOST='${CN}' 要写公网 IPv4（这条入口不用域名）" >&2; exit 2; }
[[ "${PORT}" =~ ^[0-9]+$ && ${PORT} -ge 1024 && ${PORT} -le 65535 ]] || { echo "HA_CN_PORT='${PORT}' 要是 1024–65535 的数字" >&2; exit 2; }
URL="http://${CN}:${PORT}"
SUDO=""; [[ "${CN_USER}" == root ]] || SUDO="sudo"
c() { ssh -i "$CN_KEY" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 "${CN_USER}@${CN}" "$@"; }

echo "国内入口：${URL} → 云主机 127.0.0.1:${TUN_PORT} → ${SRV} 127.0.0.1:${CORE_PORT}；模式 ${MODE}"

if [[ "${MODE}" == remove ]]; then
  ssh "$SRV" 'systemctl --user disable --now familiar-cn1-watchdog.timer familiar-cn1.service 2>/dev/null; rm -f ~/.config/systemd/user/familiar-cn1.service ~/.config/systemd/user/familiar-cn1-watchdog.service ~/.config/systemd/user/familiar-cn1-watchdog.timer ~/.local/bin/familiar-cn1-watchdog.sh; systemctl --user daemon-reload'
  c "${SUDO} systemctl disable --now familiar-cn-meter.timer familiar-cn-limit.service familiar-cn-front.socket familiar-cn-front.service 2>/dev/null; ${SUDO} rm -f /etc/systemd/system/familiar-cn-front.socket /etc/systemd/system/familiar-cn-front.service /etc/systemd/system/familiar-cn-limit.service /etc/systemd/system/familiar-cn-meter.service /etc/systemd/system/familiar-cn-meter.timer /usr/local/sbin/familiar-cn-limit /etc/default/familiar-cn-limit; ${SUDO} rm -rf /var/lib/familiar-cn; ${SUDO} systemctl daemon-reload; ${SUDO} rm -f /etc/ssh/sshd_config.d/60-familiar-cn.conf && { ${SUDO} systemctl reload ssh 2>/dev/null || ${SUDO} systemctl reload sshd; }"
  # 只删自己那把键（familiar-cn1）；familiartun 上没有别的键了才删用户，别的通道（如 sunny）还在用就留着
  c "${SUDO} bash -s -- --file /home/familiartun/.ssh/authorized_keys --tag familiar-cn1 --remove" < "${HERE}/authorized_key_merge.sh"
  c "if ${SUDO} awk '!/^[[:space:]]*(#|\$)/ {f=1} END {exit !f}' /home/familiartun/.ssh/authorized_keys 2>/dev/null; then echo '云主机 familiartun 上还有别的键，保留该用户'; else ${SUDO} userdel -r familiartun 2>/dev/null || true; fi"
  echo "已回滚：${URL}（服务器 config.toml 的 internet_url 里那条要自己删，再重启 pam-core）"; exit 0
fi

# ── 只读检查（check / apply 前都跑）──────────────────────────────────────────
c "PORT=${PORT} TUN_PORT=${TUN_PORT} bash -s" <<'EOF'
set -u
echo "  云主机：$(hostname)，$(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-?}")，$(uname -m)"
P=$(command -v systemd-socket-proxyd || ls /usr/lib/systemd/systemd-socket-proxyd /lib/systemd/systemd-socket-proxyd 2>/dev/null | head -1)
echo "  systemd-socket-proxyd：${P:-没有（要先装 systemd，或换一台）}"
for p in $PORT $TUN_PORT; do
  if ss -ltn 2>/dev/null | grep -qE "[:.]${p} "; then echo "  端口 ${p}：已被占用 ← $(ss -ltnp 2>/dev/null | grep -E "[:.]${p} " | grep -oE 'users:\(.*' | head -1)"; else echo "  端口 ${p}：空闲"; fi
done
echo "  已有监听（对外的）：$(ss -ltn 2>/dev/null | awk 'NR>1 && $4 !~ /^127\.|^\[::1\]/ {print $4}' | sort -u | tr '\n' ' ')"
echo "  familiartun 用户：$(id familiartun >/dev/null 2>&1 && echo 已有 || echo 没有)；familiar-cn-front.socket：$(systemctl is-active familiar-cn-front.socket 2>/dev/null || true)"
EOF
echo "  服务器 ${SRV} Core 公网口 127.0.0.1:${CORE_PORT}：$(ssh "$SRV" "curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:${CORE_PORT}/v1/health" || echo 不通)"
if [[ "${MODE}" == check ]]; then
  echo "只读检查完。安装：bash ops/public_cn_path.sh --apply（先在云厂商控制台的安全组放行 TCP ${PORT} 入站）"; exit 0
fi

# 1) 服务器：专用密钥
PUB="$(ssh "$SRV" '[ -f ~/.ssh/familiar_cn1 ] || ssh-keygen -q -t ed25519 -N "" -C familiar-cn1 -f ~/.ssh/familiar_cn1; cat ~/.ssh/familiar_cn1.pub')"

# 2) 云主机：familiartun 用户只许把 127.0.0.1:TUN_PORT 反向转发进来，不给 shell；前置转发两个单元（authorized_keys 用合并写，不覆盖别人的键）
c "PUB='${PUB}' PORT=${PORT} TUN_PORT=${TUN_PORT} SUDO='${SUDO}' RATE=${RATE} CONN_MAX=${CONN_MAX} MONTH_GB=${MONTH_GB} bash -s" <<'EOF'
set -euo pipefail
id familiartun >/dev/null 2>&1 || $SUDO useradd -m -s /usr/sbin/nologin familiartun
$SUDO install -d -m 700 -o familiartun -g familiartun /home/familiartun/.ssh
printf '# Familiar 国内入口（ops/public_cn_path.sh）：断网后 60 秒内认出死连接、放出反向转发口\nClientAliveInterval 15\nClientAliveCountMax 4\n' | $SUDO tee /etc/ssh/sshd_config.d/60-familiar-cn.conf >/dev/null
if $SUDO sshd -t; then $SUDO systemctl reload ssh 2>/dev/null || $SUDO systemctl reload sshd; else $SUDO rm -f /etc/ssh/sshd_config.d/60-familiar-cn.conf; echo "sshd 配置检查没过，没加 ClientAlive" >&2; fi
P=$(command -v systemd-socket-proxyd || ls /usr/lib/systemd/systemd-socket-proxyd /lib/systemd/systemd-socket-proxyd 2>/dev/null | head -1)
[ -n "$P" ] || { echo "云主机上没有 systemd-socket-proxyd" >&2; exit 1; }
$SUDO tee /etc/systemd/system/familiar-cn-front.socket >/dev/null <<UNIT
[Unit]
Description=Familiar 国内入口（0.0.0.0:${PORT} → 127.0.0.1:${TUN_PORT}；ops/public_cn_path.sh）

[Socket]
ListenStream=0.0.0.0:${PORT}
NoDelay=true

[Install]
WantedBy=sockets.target
UNIT
$SUDO tee /etc/systemd/system/familiar-cn-front.service >/dev/null <<UNIT
[Unit]
Description=Familiar 国内入口转发（→ 127.0.0.1:${TUN_PORT}；ops/public_cn_path.sh）
Requires=familiar-cn-front.socket
After=familiar-cn-front.socket

[Service]
ExecStart=${P} --connections-max=${CONN_MAX} 127.0.0.1:${TUN_PORT}
DynamicUser=yes
PrivateTmp=yes
Restart=on-failure
UNIT
printf 'PORT=%s\nRATE=%s\nMONTH_GB=%s\n' "$PORT" "$RATE" "$MONTH_GB" | $SUDO tee /etc/default/familiar-cn-limit >/dev/null
$SUDO tee /usr/local/sbin/familiar-cn-limit >/dev/null <<'LIMIT'
#!/bin/bash
# Familiar 国内入口限额（ops/public_cn_path.sh 装的）。up：tc 限速 + iptables 计数；down：撤掉；meter：记当月用量，超预算停入口、下月恢复；status：看用量
set -euo pipefail
. /etc/default/familiar-cn-limit
IF=$(ip -o route get 223.5.5.5 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p'); IF=${IF:-eth0}
ST=/var/lib/familiar-cn; mkdir -p "$ST"
rule()   { iptables -C "$1" -p tcp "$2" "$PORT" -m comment --comment "$3" 2>/dev/null || iptables -I "$1" 1 -p tcp "$2" "$PORT" -m comment --comment "$3"; }
unrule() { while iptables -D "$1" -p tcp "$2" "$PORT" -m comment --comment "$3" 2>/dev/null; do :; done; }
bytes()  { iptables -nvxL "$1" | awk -v c="/* $2 */" 'index($0, c) {print $2; exit}'; }
case "${1:-status}" in
  up)
    rule INPUT --dport familiar-cn-in; rule OUTPUT --sport familiar-cn-out
    [ "$RATE" -gt 0 ] || exit 0
    root=$(tc qdisc show dev "$IF" root | awk '{print $2; exit}')
    case "$root" in
      mq|fq_codel|pfifo_fast|noqueue|fq|"") touch "$ST/tc-owned" ;;
      htb) [ -f "$ST/tc-owned" ] || { echo "$IF 的根 qdisc 是别人装的 htb，不加限速，只计量" >&2; exit 0; } ;;
      *) echo "${IF} 的根 qdisc 是 ${root}，不加限速，只计量" >&2; exit 0 ;;
    esac
    tc qdisc del dev "$IF" root 2>/dev/null || true
    tc qdisc add dev "$IF" root handle 1: htb default 0
    tc class add dev "$IF" parent 1: classid 1:28 htb rate "${RATE}mbit" ceil "${RATE}mbit" burst 32k cburst 32k
    tc qdisc add dev "$IF" parent 1:28 fq_codel
    tc filter add dev "$IF" parent 1: protocol ip prio 1 u32 match ip sport "$PORT" 0xffff flowid 1:28
    tc qdisc del dev "$IF" ingress 2>/dev/null || true
    tc qdisc add dev "$IF" handle ffff: ingress
    tc filter add dev "$IF" parent ffff: protocol ip prio 1 u32 match ip protocol 6 0xff match ip dport "$PORT" 0xffff \
      police rate "${RATE}mbit" burst 512k drop flowid :1 ;;
  down)
    unrule INPUT --dport familiar-cn-in; unrule OUTPUT --sport familiar-cn-out
    if [ -f "$ST/tc-owned" ]; then tc qdisc del dev "$IF" root 2>/dev/null || true; tc qdisc del dev "$IF" ingress 2>/dev/null || true; rm -f "$ST/tc-owned"; fi ;;
  meter)
    in=$(bytes INPUT familiar-cn-in); out=$(bytes OUTPUT familiar-cn-out); [ -n "$in" ] && [ -n "$out" ] || exit 0
    read -r li lo 2>/dev/null < "$ST/last" || { li=0; lo=0; }
    di=$(( in >= li ? in - li : in )); do_=$(( out >= lo ? out - lo : out ))
    m=$(date +%Y-%m); used=$(( $(cat "$ST/usage-$m" 2>/dev/null || echo 0) + di + do_ ))
    echo "$used" > "$ST/usage-$m"; echo "$in $out" > "$ST/last"
    if [ "$MONTH_GB" -gt 0 ] && [ "$used" -ge $(( MONTH_GB * 1000000000 )) ]; then
      if systemctl is-active -q familiar-cn-front.socket; then
        systemctl stop familiar-cn-front.socket familiar-cn-front.service; echo "$m" > "$ST/stopped"
        logger -t familiar-cn "本月 $m 进出合计 ${used} 字节，超过预算 ${MONTH_GB}GB，已停 familiar-cn-front"
      fi
    elif [ -f "$ST/stopped" ]; then
      systemctl start familiar-cn-front.socket; rm -f "$ST/stopped"; logger -t familiar-cn "本月 $m 未超预算，恢复 familiar-cn-front"
    fi ;;
  status)
    m=$(date +%Y-%m)
    echo "本月 $m 进出合计 $(numfmt --to=si "$(cat "$ST/usage-$m" 2>/dev/null || echo 0)")B / 预算 ${MONTH_GB}GB（0 = 不设）；限速 ${RATE}Mbit（$IF$([ -f "$ST/tc-owned" ] || echo '，没加')）；入口 $(systemctl is-active familiar-cn-front.socket)$([ -f "$ST/stopped" ] && echo '（超预算停的）')" ;;
  *) echo "用法：familiar-cn-limit up|down|meter|status" >&2; exit 2 ;;
esac
LIMIT
$SUDO chmod 755 /usr/local/sbin/familiar-cn-limit
$SUDO tee /etc/systemd/system/familiar-cn-limit.service >/dev/null <<UNIT
[Unit]
Description=Familiar 国内入口限额（${PORT} 进出各 ${RATE}Mbit + 计数；ops/public_cn_path.sh）
Wants=network-online.target
After=network-online.target
Before=familiar-cn-front.socket

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/familiar-cn-limit up
ExecStop=/usr/local/sbin/familiar-cn-limit down

[Install]
WantedBy=multi-user.target
UNIT
$SUDO tee /etc/systemd/system/familiar-cn-meter.service >/dev/null <<UNIT
[Unit]
Description=Familiar 国内入口当月用量（超 ${MONTH_GB}GB 停入口；ops/public_cn_path.sh）

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/familiar-cn-limit meter
UNIT
$SUDO tee /etc/systemd/system/familiar-cn-meter.timer >/dev/null <<UNIT
[Unit]
Description=Familiar 国内入口用量每 5 分钟记一次

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
UNIT
$SUDO systemctl daemon-reload
$SUDO systemctl enable familiar-cn-limit.service familiar-cn-meter.timer
$SUDO systemctl restart familiar-cn-limit.service
$SUDO systemctl start familiar-cn-meter.timer
$SUDO systemctl enable --now familiar-cn-front.socket
$SUDO systemctl try-restart familiar-cn-front.service
$SUDO /usr/local/sbin/familiar-cn-limit status
EOF
# familiartun 的 authorized_keys 只合并自己这一把（familiar-cn1），别的通道（如 sunny）的键保留；先备份、写后校验、不过就还原并非零退出（ops/authorized_key_merge.sh）
AK_LINE="restrict,port-forwarding,permitlisten=\"127.0.0.1:${TUN_PORT}\",command=\"/bin/false\" ${PUB}"
c "${SUDO} bash -s -- --file /home/familiartun/.ssh/authorized_keys --tag familiar-cn1 --owner familiartun:familiartun --line $(printf %q "${AK_LINE}")" < "${HERE}/authorized_key_merge.sh"

# 3) 服务器：常驻反向隧道
ssh "$SRV" "ssh-keyscan -T 5 ${CN} 2>/dev/null | grep -v '^#' > ~/.ssh/familiar_cn1_known
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/familiar-cn1.service <<EOF
[Unit]
Description=Familiar 国内入口（云主机 127.0.0.1:${TUN_PORT} → 本机 127.0.0.1:${CORE_PORT}，${URL}；ops/public_cn_path.sh）
After=network-online.target
StartLimitIntervalSec=0

[Service]
ExecStart=/usr/bin/ssh -NT -i %h/.ssh/familiar_cn1 -o IdentitiesOnly=yes -o BatchMode=yes -o UserKnownHostsFile=%h/.ssh/familiar_cn1_known -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o TCPKeepAlive=yes -o ControlMaster=no -o ControlPath=none -R 127.0.0.1:${TUN_PORT}:127.0.0.1:${CORE_PORT} familiartun@${CN}
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now familiar-cn1.service; systemctl --user restart familiar-cn1.service
sleep 3; systemctl --user is-active familiar-cn1.service"

# 3b) 服务器：看护（隧道进程没退但已不通时重启它；ssh 发送队列堆满时不发探活包，Restart=always 管不到这种）
scp -q "${HERE}/cn_watchdog.sh" "${SRV}:.familiar-cn1-watchdog.sh.new"
ssh "$SRV" "mkdir -p ~/.local/bin ~/.config/systemd/user && install -m 755 ~/.familiar-cn1-watchdog.sh.new ~/.local/bin/familiar-cn1-watchdog.sh && rm -f ~/.familiar-cn1-watchdog.sh.new
cat > ~/.config/systemd/user/familiar-cn1-watchdog.service <<EOF
[Unit]
Description=Familiar familiar-cn1 隧道看护（国内入口 health 连续不通就重启 familiar-cn1；ops/cn_watchdog.sh）
[Service]
Type=oneshot
ExecStart=%h/.local/bin/familiar-cn1-watchdog.sh ${URL}/v1/health
EOF
cat > ~/.config/systemd/user/familiar-cn1-watchdog.timer <<EOF
[Unit]
Description=Familiar familiar-cn1 看护（每分钟）
[Timer]
OnBootSec=2min
OnUnitActiveSec=1min
AccuracySec=10s
[Install]
WantedBy=timers.target
EOF
systemctl --user daemon-reload && systemctl --user enable --now familiar-cn1-watchdog.timer && systemctl --user is-active familiar-cn1-watchdog.timer"

# 4) 验：云主机本机、服务器、这台电脑各探一次
echo "  云主机本机：$(c "curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:${PORT}/v1/health" || echo 不通)"
echo "  服务器 → ${URL}：$(ssh "$SRV" "curl -s -m 8 -o /dev/null -w '%{http_code} %{time_starttransfer}s' ${URL}/v1/health" || echo 不通)"
echo "  本机 → ${URL}：$(curl -s -m 8 -o /dev/null -w '%{http_code} %{time_starttransfer}s' "${URL}/v1/health" || echo "不通（安全组放行 TCP ${PORT} 了吗？）")"
echo "国内入口：${URL} → 云主机 127.0.0.1:${TUN_PORT} → ${SRV} 127.0.0.1:${CORE_PORT}"
echo "下一步：组配置里写 HA_CN_HOST（和 HA_CN_PORT），重跑 core/scripts/deploy_core.sh ${SRV} --apply 把 [gateway] cn_url=${URL} 渲染进 ${SRV} 的 config.toml 后重启 pam-core（Core 随常规发版重启，别单独为这个重启）；已登录的手机在下次续期令牌（最长 12 小时）或重新登录后拿到新名册。"
