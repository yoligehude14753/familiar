#!/usr/bin/env bash
# 用途：Mac→heyi 模型链路的第二条 SSH 隧道（127.0.0.1:18794 → heyi 127.0.0.1:18099），作为独立 launchd 单元 uk.yoliyoli.pam-model-tunnel；
#       带快速保活（5 s×3 = 15 s 判死，旧单元 30 s×3 = 90 s）、断开后 1 s 内重连。与现有 uk.yoliyoli.strata-heyi-tunnel（18792）并存，互不修改。
#       Core 侧把 18794 加成同一模型的第二个 provider，多路径探测会选通的那条（docs/archive/network-optimization.md §4）。
# 用法：ops/heyi_model_tunnel.sh [--apply|--uninstall]；默认只打印将执行的命令和 plist。需在终端面板运行（沙箱内 ssh 被拒）。
# 依赖：~/.ssh/config 里的 heyi-lan 别名（与现有隧道相同）、launchctl、plutil。参数可用环境变量覆盖：HOST、LPORT、RPORT、LABEL。
set -euo pipefail
HOST="${HOST:-heyi-lan}"; LPORT="${LPORT:-18794}"; RPORT="${RPORT:-18099}"  # 18793 已被本机另一条 SSH 隧道占用
LABEL="${LABEL:-uk.yoliyoli.pam-model-tunnel}"
MODE="${1:-}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${REPO}/ops/secrets"; RENDERED="${OUT}/${LABEL}.plist"
PLIST="${HOME}/Library/LaunchAgents/${LABEL}.plist"
LOG="${HOME}/Library/Logs/${LABEL}.log"
[[ "${LABEL}" != "uk.yoliyoli.strata-heyi-tunnel" ]] || { echo "不改现有单元 ${LABEL}" >&2; exit 2; }

if [[ "${MODE}" == "--uninstall" ]]; then
  echo "launchctl bootout gui/$(id -u)/${LABEL}; rm -f '${PLIST}'"
  launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
  rm -f "${PLIST}"
  exit 0
fi

mkdir -p "${OUT}"; chmod 700 "${OUT}"; [[ -f "${OUT}/.gitignore" ]] || echo '*' > "${OUT}/.gitignore"
# ssh 退出（Connection closed / 保活超时）后 1 s 重连；launchd 的 KeepAlive 兜底 wrapper 本身
cat > "${RENDERED}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string><string>-c</string>
    <string>while true; do /usr/bin/ssh -N -o BatchMode=yes -o ConnectTimeout=10 -o ExitOnForwardFailure=yes -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o TCPKeepAlive=yes -o ControlMaster=no -o ControlPath=none -o IPQoS=lowdelay -L 127.0.0.1:${LPORT}:127.0.0.1:${RPORT} ${HOST}; echo "\$(date '+%F %T') ssh 退出 \$?，1 s 后重连"; sleep 1; done</string>
  </array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>2</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>${LOG}</string>
  <key>StandardErrorPath</key><string>${LOG}</string>
</dict>
</plist>
EOF
plutil -lint "${RENDERED}" >/dev/null
echo "# ${LABEL}：127.0.0.1:${LPORT} → ${HOST} 127.0.0.1:${RPORT}；plist ${RENDERED}"
echo "# Core config.toml 里加第二条路（与 heyi-qwen-tunnel 同模型）："
echo "#   [[providers]]"
echo "#   name = \"heyi-qwen-tunnel2\""
echo "#   base_url = \"http://127.0.0.1:${LPORT}/v1\""
echo "#   token_file = \"\""
echo "#   models = [\"qwen3.8-flash-next-gyro-gyro-s\"]"
if [[ "${MODE}" != "--apply" ]]; then echo "# 预演模式：未安装（加 --apply 安装）"; exit 0; fi
install -m 644 "${RENDERED}" "${PLIST}"
launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${PLIST}"
sleep 3
curl -s -m 5 --noproxy '*' "http://127.0.0.1:${LPORT}/v1/models" | head -c 200; echo
