#!/bin/bash
# 干什么：国内入口（ops/public_cn_path.sh 那条 服务器 → 国内云主机 的反向 ssh 隧道）走家宽跨网出口时，默认的 cubic 拥塞算法会把这一条 TCP 压垮：
#         2026-11-16 实测 daheng → 阿里云这条连接 cwnd 掉到 1、重传约 9%、发送队列压着 200KB，经国内入口下载 20MB 只有 0.3–0.4 MB/s、握手 p50 约 230ms 但尾部 1.5–4 秒。
#         办法同 ops/edge_bbr.sh：只对「隧道对端」（HA_CN_HOST/32）加一条带 congctl bbr 的路由，系统默认算法不改，服务器上别的连接不受影响。
#         只改服务器这一头：隧道里数据主要是 服务器 → 云主机（下载 / 控制通道回包），发送方在服务器；云主机 → 客户端那一段不动。
#         服务器上新增 /usr/local/sbin/familiar-cn-bbr 和 familiar-cn-bbr.service（开机自启，Type=oneshot）；不碰云主机。
# 怎么跑：bash ops/cn_bbr.sh             只读检查：单元、路由、隧道连接现在用的算法和重传
#         bash ops/cn_bbr.sh --apply     安装（可重复跑）；已建立的隧道连接要重连才换算法：加 --restart 顺手重启 familiar-cn1（国内入口断线重连一次，约 3 秒）
#         bash ops/cn_bbr.sh --remove    回滚：停并删单元和脚本、删路由；同样要重启 familiar-cn1 才换回 cubic
# 需要：ops/secrets/ha_group.env 的 HA_CN_HOST（同 public_cn_path.sh）；服务器能免密 sudo。HOST 默认组里优先级最高的那台。
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"

MODE=check; RESTART=0
for a in "$@"; do
  case "$a" in
    --apply) MODE=apply ;; --remove) MODE=remove ;; --restart) RESTART=1 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "未知参数 ${a}（支持 --apply / --remove / --restart）" >&2; exit 2 ;;
  esac
done

CN="${HA_CN_HOST:?组配置里没有 HA_CN_HOST（国内云主机公网 IP）}"
[[ "${CN}" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || { echo "HA_CN_HOST='${CN}' 要写公网 IPv4" >&2; exit 2; }
SRV="${HOST:-${HA_FIRST_HOST:?设置 HOST=<ssh 别名> 或在组配置里写 HA_SERVERS}}"
s() { ssh -o BatchMode=yes -o ConnectTimeout=10 -o ControlPath=none "$SRV" "$@"; }

REMOTE='set -uo pipefail
mode=$1; net=$2; peer=$3
show() {
  echo "    单元 familiar-cn-bbr：$(systemctl is-active familiar-cn-bbr.service 2>/dev/null || true) / $(systemctl is-enabled familiar-cn-bbr.service 2>/dev/null || true)；系统默认算法 $(sysctl -n net.ipv4.tcp_congestion_control)"
  echo "    路由 ${net}：$(ip -4 route show exact "$net" | head -1 | grep . || echo 没有)"
  sudo -n ss -tin dst $peer 2>/dev/null | awk "NR>1 && /^[A-Z]/ {c=\$4\" → \"\$5} /cwnd/ {a=\"?\"; for(i=1;i<=NF;i++){ if(\$i ~ /^(bbr|cubic|reno)\$/) a=\$i; if(\$i ~ /^(cwnd|bytes_sent|bytes_retrans):/) a=a\" \"\$i }; print \"    连接 \" c \"：\" a}" | head -6
}
case "$mode" in
check) show ;;
apply)
  sudo -n true || { echo "这台机器要能免密 sudo" >&2; exit 1; }
  sudo tee /usr/local/sbin/familiar-cn-bbr >/dev/null <<S
#!/bin/sh
# Familiar 国内入口：只对云主机（隧道对端）用 BBR 拥塞算法（ops/cn_bbr.sh 装的；系统默认算法不变）。撤销：ops/cn_bbr.sh --remove
NET="$net"
case "\$1" in
  start)
    modprobe tcp_bbr || exit 1
    set -- \$(ip -4 route show default | head -1)   # default via <网关> dev <网卡> …
    [ "\$2" = via ] && [ "\$4" = dev ] || { echo "默认路由不是 via … dev … 的形式" >&2; exit 1; }
    cur=\$(ip -4 route show exact "\$NET")
    case "\$cur" in ""|*"congctl bbr"*) ip route replace "\$NET" via "\$3" dev "\$5" congctl bbr || exit 1 ;;
      *) echo "已有到 \${NET} 的路由，不动：\${cur}" >&2; exit 1 ;; esac ;;
  stop) ip -4 route show exact "\$NET" | grep -q "congctl bbr" && ip route del "\$NET"; true ;;
esac
S
  sudo chmod 755 /usr/local/sbin/familiar-cn-bbr
  sudo tee /etc/systemd/system/familiar-cn-bbr.service >/dev/null <<U
[Unit]
Description=Familiar 国内入口：隧道对端用 BBR（ops/cn_bbr.sh）
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/familiar-cn-bbr start
ExecStop=/usr/local/sbin/familiar-cn-bbr stop

[Install]
WantedBy=multi-user.target
U
  sudo systemctl daemon-reload && sudo systemctl enable --quiet familiar-cn-bbr.service && sudo systemctl restart familiar-cn-bbr.service || exit 1
  show ;;
remove)
  sudo systemctl disable --now familiar-cn-bbr.service 2>/dev/null
  sudo rm -f /etc/systemd/system/familiar-cn-bbr.service /usr/local/sbin/familiar-cn-bbr; sudo systemctl daemon-reload
  ip -4 route show exact "$net" | grep -q "congctl bbr" && sudo ip route del "$net"
  show ;;
esac'

echo "国内入口 BBR：服务器 ${SRV} 对 ${CN}/32；模式 ${MODE}"
s "bash -s -- ${MODE} '${CN}/32' '${CN}'" <<<"$REMOTE"
if [[ "${MODE}" == check ]]; then echo "只读检查完。安装：bash ops/cn_bbr.sh --apply [--restart]"; exit 0; fi
if [[ ${RESTART} -eq 1 ]]; then
  s 'systemctl --user restart familiar-cn1.service; sleep 5; systemctl --user is-active familiar-cn1.service' | sed 's/^/  familiar-cn1 重启后：/'
else
  echo "  已建立的隧道连接还用原来的算法：要立刻生效就在 ${SRV} 上 systemctl --user restart familiar-cn1（或重跑本脚本加 --restart）"
fi
