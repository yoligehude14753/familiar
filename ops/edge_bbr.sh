#!/bin/bash
# 干什么：edge 入口（ops/public_edge_path.sh 那条反向隧道）跨洋丢包时，默认的 cubic 拥塞算法会把隧道压到每秒几十 KB、健康探测一成多超时。
#         这个脚本只对「隧道对端」启用 BBR：中转机上对服务器的出口网段、服务器上对中转机 IP 各加一条带 congctl bbr 的路由，
#         系统默认拥塞算法不改，两台机器上别的服务不受影响。两边各新增 /usr/local/sbin/familiar-edge-bbr 和 familiar-edge-bbr.service（开机自启）。
#         11-11 实测（daheng ↔ 加州中转机，重传 14%）：经 edge 传 512KB 从 25–38KB/s 到 200–230KB/s，健康探测失败率从 4–14% 到 0–1%。
# 怎么跑：bash ops/edge_bbr.sh             只读检查：两边的单元、路由、隧道连接现在用的算法和重传
#         bash ops/edge_bbr.sh --apply     安装（可重复跑）。已建立的隧道连接要重连才换算法：加 --restart 顺手重启 familiar-edge1（走 edge 的端会断线重连一次）
#         bash ops/edge_bbr.sh --remove    回滚：停并删两边的单元和脚本、删路由；同样要重启 familiar-edge1 才换回 cubic
# 需要：ops/secrets/ha_group.env 的 HA_EDGE_HOST、HA_EDGE_KEY（同 public_edge_path.sh）、HA_EDGE_BBR_NETS（服务器出公网的网段，空格分隔，
#       如 "180.165.0.0/16 116.231.0.0/16"；家宽出口 IP 会变，写运营商给的那一段）。HOST 默认组里优先级最高的那台；两边都要能免密 sudo。
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"

MODE=check; RESTART=0
for a in "$@"; do
  case "$a" in
    --apply) MODE=apply ;; --remove) MODE=remove ;; --restart) RESTART=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "未知参数 ${a}（支持 --apply / --remove / --restart）" >&2; exit 2 ;;
  esac
done

EDGE="${HA_EDGE_HOST:?组配置里没有 HA_EDGE_HOST}"
EDGE_KEY="${HA_EDGE_KEY:?组配置里没有 HA_EDGE_KEY}"; EDGE_KEY="${EDGE_KEY/#\~/$HOME}"
SRV="${HOST:-${HA_FIRST_HOST:?设置 HOST=<ssh 别名> 或在组配置里写 HA_SERVERS}}"
NETS="${HA_EDGE_BBR_NETS:?组配置里没有 HA_EDGE_BBR_NETS（服务器出公网的网段，如 \"180.165.0.0/16\"）}"
for n in ${NETS} "${EDGE}/32"; do
  [[ "$n" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$ ]] || { echo "网段 '${n}' 要写成 a.b.c.d/位数" >&2; exit 2; }
done
BIND="$(ipconfig getifaddr en0 2>/dev/null || true)"   # 本机走 Clash TUN 时 ssh 22 会被断，绑 en0（同 public_edge_path.sh）
e() { ssh -i "$EDGE_KEY" ${BIND:+-o BindAddress=$BIND} -o BatchMode=yes -o ConnectTimeout=10 -o ControlPath=none "ubuntu@$EDGE" "$@"; }
s() { ssh -o BatchMode=yes -o ConnectTimeout=10 -o ControlPath=none "$SRV" "$@"; }

# 在目标机上跑（标准输入）：$1 = check|apply|remove，$2 = 网段（空格分隔），$3 = 看哪个对端的连接（ss 过滤）
REMOTE='set -uo pipefail
mode=$1; nets=$2; peer=$3
show() {
  echo "    单元 familiar-edge-bbr：$(systemctl is-active familiar-edge-bbr.service 2>/dev/null || true) / $(systemctl is-enabled familiar-edge-bbr.service 2>/dev/null || true)；系统默认算法 $(sysctl -n net.ipv4.tcp_congestion_control)"
  for n in $nets; do echo "    路由 ${n}：$(ip -4 route show exact "$n" | head -1 | grep . || echo 没有)"; done
  sudo -n ss -tin $peer 2>/dev/null | awk "NR>1 && /^[A-Z]/ {c=\$4\" → \"\$5} /cwnd/ {a=\"?\"; for(i=1;i<=NF;i++){ if(\$i ~ /^(bbr|cubic|reno)\$/) a=\$i; if(\$i ~ /^(cwnd|bytes_sent|bytes_retrans):/) a=a\" \"\$i }; print \"    连接 \" c \"：\" a}" | head -6
}
case "$mode" in
check) show ;;
apply)
  sudo -n true || { echo "这台机器要能免密 sudo" >&2; exit 1; }
  sudo tee /usr/local/sbin/familiar-edge-bbr >/dev/null <<S
#!/bin/sh
# Familiar edge 入口：只对下面这些目的网段用 BBR 拥塞算法（ops/edge_bbr.sh 装的；系统默认算法不变）。撤销：ops/edge_bbr.sh --remove
NETS="$nets"
case "\$1" in
  start)
    modprobe tcp_bbr || exit 1
    set -- \$(ip -4 route show default | head -1)   # default via <网关> dev <网卡> …
    [ "\$2" = via ] && [ "\$4" = dev ] || { echo "默认路由不是 via … dev … 的形式" >&2; exit 1; }
    for n in \$NETS; do
      cur=\$(ip -4 route show exact "\$n")
      case "\$cur" in ""|*"congctl bbr"*) ip route replace "\$n" via "\$3" dev "\$5" congctl bbr || exit 1 ;;
        *) echo "已有到 \${n} 的路由，不动：\${cur}" >&2; exit 1 ;; esac
    done ;;
  stop) for n in \$NETS; do ip -4 route show exact "\$n" | grep -q "congctl bbr" && ip route del "\$n"; done; true ;;
esac
S
  sudo chmod 755 /usr/local/sbin/familiar-edge-bbr
  sudo tee /etc/systemd/system/familiar-edge-bbr.service >/dev/null <<U
[Unit]
Description=Familiar edge 入口：隧道对端用 BBR（ops/edge_bbr.sh）
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/familiar-edge-bbr start
ExecStop=/usr/local/sbin/familiar-edge-bbr stop

[Install]
WantedBy=multi-user.target
U
  sudo systemctl daemon-reload && sudo systemctl enable --quiet familiar-edge-bbr.service && sudo systemctl restart familiar-edge-bbr.service || exit 1
  show ;;
remove)
  sudo systemctl disable --now familiar-edge-bbr.service 2>/dev/null
  sudo rm -f /etc/systemd/system/familiar-edge-bbr.service /usr/local/sbin/familiar-edge-bbr; sudo systemctl daemon-reload
  for n in $nets; do ip -4 route show exact "$n" | grep -q "congctl bbr" && sudo ip route del "$n"; done
  show ;;
esac'

echo "edge 入口 BBR：中转机 ${EDGE} 对 ${NETS}；服务器 ${SRV} 对 ${EDGE}/32；模式 ${MODE}"
echo "  中转机 ${EDGE}："; e "bash -s -- ${MODE} '${NETS}' \"( sport = :22 )\"" <<<"$REMOTE"
echo "  服务器 ${SRV}："; s "bash -s -- ${MODE} '${EDGE}/32' 'dst ${EDGE}'" <<<"$REMOTE"
if [[ "${MODE}" == check ]]; then echo "只读检查完。安装：bash ops/edge_bbr.sh --apply [--restart]"; exit 0; fi
if [[ ${RESTART} -eq 1 ]]; then
  s 'systemctl --user restart familiar-edge1.service; sleep 5; systemctl --user is-active familiar-edge1.service' | sed 's/^/  familiar-edge1 重启后：/'
else
  echo "  已建立的隧道连接还用原来的算法：要立刻生效就在 ${SRV} 上 systemctl --user restart familiar-edge1（或重跑本脚本加 --restart）"
fi
