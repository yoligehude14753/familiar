#!/bin/bash
# 干什么：给服务器上的 Familiar Core 开一条「家宽直连」公网入口（不经 Cloudflare、不经海外）：
#         路由器 / 光猫把高位端口映射到服务器 → 服务器上 Caddy（带 Cloudflare DNS 插件）以 https://<HA_HOME_SITE>:<HA_HOME_PORT> 对外，
#         证书走 DNS-01（家宽 80/443 入站多半被封）→ reverse_proxy 127.0.0.1:18811（Core 的 internet_port，不免登录）。
#         DDNS 定时器每 5 分钟把当前公网 IP 写到 Cloudflare 的 A 记录（proxied=false）。单元 familiar-home.service、familiar-home-ddns.timer，都是 systemd --user，不要 root。
# 怎么跑：bash ops/home_direct_path.sh                 只读检查：打印将做的事、服务器上 caddy 有没有、端口空不空、公网 IP、现有 DNS 记录
#         bash ops/home_direct_path.sh --apply         安装（可重复跑）；加 --restart 改了 config.toml 后重启 pam-core
#         bash ops/home_direct_path.sh --remove        回滚：只撤本脚本装的（两个单元、~/.config/familiar-home、config.toml 里自己加的那条）；不动 Caddy 二进制、证书缓存、DNS 记录
#         bash ops/home_direct_path.sh --check-inbound 从中转机（HA_EDGE_HOST / HA_EDGE_KEY）试连 https://<site>:<port>/v1/health，验证路由器端口映射通不通
# 需要：ops/secrets/ha_group.env 的 HA_HOME_SITE（必填）、HA_HOME_PORT（默认 28443）、HA_HOME_NODE（默认 HA_SERVERS 第一台）、
#       HA_CF_DNS_TOKEN_FILE（Cloudflare「编辑区域 DNS」API token 文件，默认 ops/secrets/cf_dns.token，只在 --apply 时要；经 ssh stdin 送到服务器，不进命令行、不打印）、
#       HA_CF_ZONE（可省，默认取域名最后两段）。字段说明见 ops/ha_group.env.example。
#       国内下载 caddyserver.com 慢时：HA_HOME_CADDY_BIN=<本机已下好的 caddy 文件> 改成 scp 过去。
# 端口映射本身在路由器 / 光猫上做（外网 <HA_HOME_PORT> → 服务器局域网 IP:<HA_HOME_PORT>），脚本管不到，装完用 --check-inbound 验。
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"

MODE=check; RESTART=0
for a in "$@"; do
  case "$a" in
    --apply) MODE=apply ;; --remove) MODE=remove ;; --check-inbound) MODE=inbound ;; --restart) RESTART=1 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "未知参数 ${a}（支持 --apply / --remove / --check-inbound / --restart）" >&2; exit 2 ;;
  esac
done

# ── 组配置 ──────────────────────────────────────────────────────────────────
SITE="${HA_HOME_SITE:-}"; PORT="${HA_HOME_PORT:-28443}"; NODE="${HA_HOME_NODE:-${HA_FIRST_NODE}}"
TOKEN_FILE="${HA_CF_DNS_TOKEN_FILE:-$(dirname "${PAM_HA_GROUP}")/cf_dns.token}"; TOKEN_FILE="${TOKEN_FILE/#\~/$HOME}"   # 默认和组配置同目录（ops/secrets/）
ZONE="${HA_CF_ZONE:-}"
CORE_PORT="${CORE_PORT:-18811}"       # Core 的 internet_port：落在这个口上的请求 Core 按公网处理（gateway.is_public），不需要额外请求头
CADDY_LOCAL="${HA_HOME_CADDY_BIN:-}"   # 本机已下好的 caddy（带 dns.providers.cloudflare），非空就 scp 而不是让服务器去下
REMOTE_PY="${PAM_REMOTE_PY:-${PAM_REMOTE_DIR}/core/.venv/bin/python}"   # 服务器上有 tomllib 的 Python（系统 python3 可能是 3.10）
CADDY_DL="https://caddyserver.com/api/download?os=linux&arch=ARCH&p=github.com/caddy-dns/cloudflare"
# 拿公网 IP 的来源（按顺序试，拿到合法 IPv4 为止）。附录 A 的实例实测 ifconfig.me / ipify 在国内服务器上常超时，国内源排前面
IP_SOURCES="${HA_HOME_IP_SOURCES:-http://members.3322.org/dyndns/getip https://myip.ipip.net https://ifconfig.me https://api.ipify.org}"

missing=""
[[ -n "${SITE}" ]] || missing+=" HA_HOME_SITE（对外域名，如 home.example.com，要在你的 Cloudflare 账号里）"
[[ -n "${HA_SERVERS}" ]] || missing+=" HA_SERVERS（node_id:ssh 别名）"
if [[ -n "${missing}" ]]; then
  echo "缺组配置：${missing}" >&2
  echo "写进 ${PAM_HA_GROUP}（见 ops/ha_group.env.example「家宽直连」一节）或用同名环境变量临时给。" >&2
  exit 2
fi
[[ "${SITE}" =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$ ]] || { echo "HA_HOME_SITE='${SITE}' 不是合法域名" >&2; exit 2; }
[[ "${PORT}" =~ ^[0-9]+$ && ${PORT} -ge 1024 && ${PORT} -le 65535 ]] || { echo "HA_HOME_PORT='${PORT}' 要是 1024–65535 的数字（普通用户绑不了低位端口，家宽 80/443 也多半被封）" >&2; exit 2; }
[[ -n "${ZONE}" ]] || ZONE="$(awk -F. '{print $(NF-1)"."$NF}' <<<"${SITE}")"   # 两段式 TLD（如 .co.uk）要自己写 HA_CF_ZONE
[[ "${ZONE}" == "${SITE}" || "${SITE}" == *".${ZONE}" ]] || { echo "HA_CF_ZONE='${ZONE}' 不是 HA_HOME_SITE='${SITE}' 的上级域" >&2; exit 2; }
in_servers=0; for _e in ${HA_SERVERS}; do [[ "${_e%%:*}" == "${NODE}" ]] && in_servers=1; done
[[ ${in_servers} -eq 1 ]] || { echo "HA_HOME_NODE='${NODE}' 不在 HA_SERVERS（${HA_SERVERS}）里" >&2; exit 2; }
HOST="$(server_host "${NODE}")"
URL="https://${SITE}:${PORT}"
UNIT=familiar-home.service; DDNS_UNIT=familiar-home-ddns   # 服务器上的配置都在 ~/.config/familiar-home/

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=15)
r() { ssh "${SSH_OPTS[@]}" "${HOST}" "$@"; }   # r <远端命令>；或 r 'VAR=.. bash -s' <<'EOF' … EOF
START_UNIT="systemctl --user enable --now ${UNIT}; systemctl --user restart ${UNIT}"

echo "家宽直连入口：${URL} → ${NODE}（ssh ${HOST}）127.0.0.1:${CORE_PORT}；Cloudflare zone ${ZONE}；模式 ${MODE}"

# ── 远端只读检查（check / apply 前都跑）───────────────────────────────────────
remote_status() {
  r "SITE=${SITE} PORT=${PORT} CORE_PORT=${CORE_PORT} UNIT=${UNIT} DDNS=${DDNS_UNIT} IP_SOURCES='${IP_SOURCES}' bash -s" <<'EOF'
set -u
echo "  架构：$(uname -m)；系统 caddy：$(command -v caddy || echo 无)"
B="$HOME/.local/bin/caddy-familiar"
if [ -x "$B" ]; then
  v=$("$B" version 2>/dev/null | head -1); m=$("$B" list-modules 2>/dev/null | grep -c '^dns.providers.cloudflare' || true)
  echo "  caddy-familiar：已装 ${v:-?}，cloudflare DNS 插件：$([ "${m:-0}" -ge 1 ] && echo 有 || echo 无)"
else echo "  caddy-familiar：未装（${B}）"; fi
echo "  linger：$(loginctl show-user "$USER" -p Linger --value 2>/dev/null || echo ?)"
if ss -ltn 2>/dev/null | grep -qE "[:.]${PORT} "; then echo "  端口 ${PORT}：已被占用 ← $(ss -ltnp 2>/dev/null | grep -E "[:.]${PORT} " | grep -oE 'users:\(.*' | head -1)"; else echo "  端口 ${PORT}：空闲"; fi
echo "  Core 公网口 127.0.0.1:${CORE_PORT}：$(curl -s -m 5 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${CORE_PORT}/v1/health" || echo 不通)"
for u in $IP_SOURCES; do
  ip=$(curl -4 -s -m 8 "$u" 2>/dev/null | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -1)
  [ -n "$ip" ] && { echo "  公网 IP（${u}）：$ip"; break; }
done
[ -n "${ip:-}" ] || echo "  公网 IP：所有来源都没拿到"
case "${ip:-}" in 10.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*|100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*) echo "  注意：$ip 不是公网地址（运营商 NAT？家宽直连要先向运营商要公网 IP）";; esac
dns=$(getent ahostsv4 "$SITE" 2>/dev/null | awk '{print $1}' | head -1)
echo "  DNS ${SITE} →（服务器解析）${dns:-无记录}"
for u in "$UNIT" "$DDNS.timer"; do echo "  单元 ${u}：$(systemctl --user is-active "$u" 2>/dev/null || true) / $(systemctl --user is-enabled "$u" 2>/dev/null || echo 未装)"; done
[ -d "$HOME/.config/familiar-home" ] && echo "  配置目录：~/.config/familiar-home（$(ls -m "$HOME/.config/familiar-home" 2>/dev/null)）" || echo "  配置目录：~/.config/familiar-home 不存在"
[ -f "$HOME/.pam/home_path.added" ] && echo "  已记账：$(cat "$HOME/.pam/home_path.added")"
echo "  config.toml internet_url：$(grep -E '^internet_url' "$HOME/.pam/config.toml" 2>/dev/null || echo 无)"
EOF
}

cf_record() {  # 本机用 token 查 Cloudflare 上现有的 A 记录（只读）；token 经 header 文件给 curl，不进命令行
  [[ -s "${TOKEN_FILE}" ]] || { echo "  Cloudflare 记录：没读（token 文件 ${TOKEN_FILE} 不存在，--apply 时必须有）"; return 0; }
  local hdr; hdr="$(mktemp)"; chmod 600 "${hdr}"
  printf 'Authorization: Bearer %s\n' "$(tr -d '[:space:]' <"${TOKEN_FILE}")" >"${hdr}"
  python3 - "${ZONE}" "${SITE}" "${hdr}" <<'PY' || true
import json, subprocess, sys
zone, site, hdr = sys.argv[1:4]
api = "https://api.cloudflare.com/client/v4"
def get(p):
    out = subprocess.run(["curl", "-sS", "-m", "20", "-H", f"@{hdr}", f"{api}{p}"], capture_output=True, text=True)
    try: return json.loads(out.stdout)
    except Exception: return {"success": False, "errors": [out.stdout[:200] or out.stderr[:200]]}
z = get(f"/zones?name={zone}")
if not z.get("success") or not z.get("result"):
    print(f"  Cloudflare 记录：查不到 zone {zone}（token 没权限或 zone 不在这个账号）：{z.get('errors')}"); sys.exit(0)
zid = z["result"][0]["id"]
rec = get(f"/zones/{zid}/dns_records?type=A&name={site}")
rs = rec.get("result") or []
print(f"  Cloudflare 记录：zone {zone} 可访问；A {site} = " + (", ".join(f"{r['content']}（proxied={r['proxied']}）" for r in rs) if rs else "无（首次 DDNS 会创建）"))
PY
  rm -f "${hdr}"
}

if [[ "${MODE}" == inbound ]]; then
  EDGE="${HA_EDGE_HOST:?--check-inbound 要从外部机器试连：组配置里没有 HA_EDGE_HOST}"; EDGE_KEY="${HA_EDGE_KEY:?组配置里没有 HA_EDGE_KEY}"
  BIND="$(ipconfig getifaddr en0 2>/dev/null || true)"   # 本机走 Clash TUN 时 ssh 22 会被断，绑 en0（同 ops/public_edge_path.sh）
  echo "从中转机 ${EDGE} 试连 ${URL}/v1/health（验证光猫 / 路由器的端口映射 + DNS + 证书）"
  ssh -i "${EDGE_KEY/#\~/$HOME}" ${BIND:+-o BindAddress=$BIND} "${SSH_OPTS[@]}" "ubuntu@${EDGE}" "SITE=${SITE} URL=${URL} bash -s" <<'EOF'
echo "  中转机解析 ${SITE} → $(getent ahostsv4 "$SITE" | awk '{print $1}' | head -1 || echo 无)"
code=$(curl -sS -m 20 -o /tmp/familiar-home-health.$$ -w '%{http_code} %{time_connect}s/%{time_appconnect}s/%{time_total}s' "$URL/v1/health" 2>&1) || true
echo "  GET $URL/v1/health → $code"
head -c 300 /tmp/familiar-home-health.$$ 2>/dev/null; echo; rm -f /tmp/familiar-home-health.$$
case "$code" in 200*) echo "  通：端口映射、DNS、证书都对";; 000*|"") echo "  不通：多半是路由器 / 光猫没把 ${URL##*:} 映射到服务器，或运营商封了这个口，或 DNS 还没指到当前公网 IP";; *) echo "  有应答但不是 200：看上面返回体（可能 Caddy 起了但 Core 的 18811 没起）";; esac
EOF
  exit 0
fi

if [[ "${MODE}" == remove ]]; then
  echo "回滚：停删 ${UNIT}、${DDNS_UNIT}.{service,timer}、~/.config/familiar-home、config.toml 里本脚本加的那条；不动 ~/.local/bin/caddy-familiar、~/.local/share/caddy（证书缓存，重装可复用）、DNS 记录"
  r "UNIT=${UNIT} DDNS=${DDNS_UNIT} bash -s" <<'EOF'
set -u
D="$HOME/.config/systemd/user"
systemctl --user disable --now "$UNIT" "$DDNS.timer" 2>/dev/null || true
systemctl --user stop "$DDNS.service" 2>/dev/null || true
rm -rf "$D/$UNIT" "$D/$UNIT.d" "$D/$DDNS.service" "$D/$DDNS.timer" "$HOME/.config/familiar-home"
systemctl --user daemon-reload
echo "  已删单元和配置目录"
EOF
  r "${REMOTE_PY} - remove '${URL}' '${PAM_REMOTE_HOME}'" <<'PY' || echo "  config.toml 没改（上面有报错？）"
import json, re, sys, tomllib
from pathlib import Path
mode, url, data = sys.argv[1], sys.argv[2], Path(sys.argv[3]).expanduser()
cfg, book = data / "config.toml", data / "home_path.added"
if not book.is_file():
    print("  config.toml：没有记账文件，internet_url 不动"); sys.exit(0)
rec = json.loads(book.read_text())
text = cfg.read_text()
gw = tomllib.loads(text).get("gateway", {})
urls = [u.strip().rstrip("/") for u in str(gw.get("internet_url", "")).split(",") if u.strip()]
if rec.get("internet_url") in urls:
    urls.remove(rec["internet_url"])
    new = re.sub(r'(?m)^internet_url\s*=.*$', 'internet_url = "' + ",".join(urls) + '"', text, count=1)
    assert tomllib.loads(new)["gateway"]["internet_url"] == ",".join(urls)
    cfg.write_text(new); print(f"  config.toml：internet_url 去掉 {rec['internet_url']} → {','.join(urls) or '(空)'}（pam-core 重启后生效）")
else:
    print("  config.toml：记账的那条已不在 internet_url 里，不动")
book.unlink()
PY
  echo "DNS 记录 A ${SITE} 没删，不用了到 Cloudflare 面板手删；把 ${URL} 从 HA_PUBLIC_URLS / HA_WATCHDOG_CHECKS 里去掉。"
  exit 0
fi

# ── check / apply 共同：先看现状 ─────────────────────────────────────────────
echo "服务器现状（只读）："
remote_status || { echo "连不上 ${HOST}（ssh 别名要在 ~/.ssh/config 里、免密登录），停止" >&2; exit 1; }
cf_record

if [[ "${MODE}" == check ]]; then
  cat <<EOF
--apply 会在 ${HOST} 上（普通用户、systemd --user）：
  1. 下载带 cloudflare DNS 插件的 Caddy → ~/.local/bin/caddy-familiar（已装且能跑就跳过；${CADDY_LOCAL:+本次改为 scp 本机 ${CADDY_LOCAL}}${CADDY_LOCAL:-慢的话设 HA_HOME_CADDY_BIN=<本机已下好的文件>}）
  2. 把 ${TOKEN_FILE} 经 ssh stdin 写到 ~/.config/familiar-home/cf.token（0600）；写 Caddyfile：${URL} → 127.0.0.1:${CORE_PORT}，TLS DNS-01（cloudflare），日志 ${PAM_REMOTE_HOME}/logs/home-caddy.log
  3. 单元 ${UNIT}（Restart=always、RestartSec=3）：enable --now
  4. DDNS：~/.config/familiar-home/ddns.sh + ${DDNS_UNIT}.timer 每 5 分钟，A ${SITE} ← 公网 IP（proxied=false），日志 ${PAM_REMOTE_HOME}/logs/home-ddns.log
  5. config.toml [gateway] internet_url 追加 ${URL}（记到 ${PAM_REMOTE_HOME}/home_path.added）；$([[ ${RESTART} -eq 1 ]] && echo 重启 pam-core || echo "不重启 pam-core（要重启加 --restart）")
  6. 打印该补进 HA_PUBLIC_URLS / HA_WATCHDOG_CHECKS 的值
脚本不改路由器：外网 ${PORT} → 服务器局域网 IP:${PORT} 的端口映射要你在光猫和路由器上做，装完用 --check-inbound 验。
EOF
  exit 0
fi

# ── apply ───────────────────────────────────────────────────────────────────
[[ -s "${TOKEN_FILE}" ]] || { echo "缺 Cloudflare DNS token 文件 ${TOKEN_FILE}（在 Cloudflare 面板建 API token：权限 Zone › DNS › Edit，限定 zone ${ZONE}；一行写进这个文件，chmod 600，不进 git）" >&2; exit 2; }
ARCH="$(r 'uname -m')"
case "${ARCH}" in x86_64|amd64) ARCH=amd64 ;; aarch64|arm64) ARCH=arm64 ;; *) echo "不认识的架构 ${ARCH}" >&2; exit 2 ;; esac

# 1) token：stdin → 服务器 0600，不进命令行、不打印
echo "1) 写 token 到 ${HOST}:~/.config/familiar-home/cf.token"
tr -d '[:space:]' <"${TOKEN_FILE}" | r 'umask 077; mkdir -p ~/.config/familiar-home && cat > ~/.config/familiar-home/cf.token.tmp && [ -s ~/.config/familiar-home/cf.token.tmp ] && mv ~/.config/familiar-home/cf.token.tmp ~/.config/familiar-home/cf.token && printf "CF_API_TOKEN=%s\n" "$(cat ~/.config/familiar-home/cf.token)" > ~/.config/familiar-home/cf.env'

# 2) Caddy 二进制
echo "2) Caddy（${ARCH}）"
if [[ -n "${CADDY_LOCAL}" ]]; then
  [[ -s "${CADDY_LOCAL}" ]] || { echo "HA_HOME_CADDY_BIN=${CADDY_LOCAL} 不存在" >&2; exit 2; }
  r 'mkdir -p ~/.local/bin'; scp -q "${CADDY_LOCAL}" "${HOST}:.local/bin/caddy-familiar.new"
  r 'chmod +x ~/.local/bin/caddy-familiar.new && ~/.local/bin/caddy-familiar.new list-modules | grep -q "^dns.providers.cloudflare" && mv ~/.local/bin/caddy-familiar.new ~/.local/bin/caddy-familiar || { echo "scp 过去的文件跑不起来或没有 cloudflare DNS 插件" >&2; rm -f ~/.local/bin/caddy-familiar.new; exit 1; }'
else
  r "DL='${CADDY_DL/ARCH/${ARCH}}' bash -s" <<'EOF'
set -eu
B="$HOME/.local/bin/caddy-familiar"; mkdir -p "$HOME/.local/bin"
if [ -x "$B" ] && "$B" list-modules 2>/dev/null | grep -q '^dns.providers.cloudflare'; then echo "  已有 $("$B" version | head -1)，不重下"; exit 0; fi
echo "  下载 ${DL}（国内可能要几分钟；太慢就 Ctrl-C，本机下好后 HA_HOME_CADDY_BIN=<文件> 重跑）"
curl -fL --retry 3 --connect-timeout 20 -m 1200 -o "$B.new" "$DL"
chmod +x "$B.new"
"$B.new" list-modules | grep -q '^dns.providers.cloudflare' || { echo "下载的文件没有 cloudflare DNS 插件" >&2; rm -f "$B.new"; exit 1; }
mv "$B.new" "$B"; echo "  装好 $("$B" version | head -1)"
EOF
fi

# 3) Caddyfile + 单元 + DDNS 脚本 + 定时器
echo "3) Caddyfile、${UNIT}、ddns.sh、${DDNS_UNIT}.timer"
r "SITE=${SITE} PORT=${PORT} ZONE=${ZONE} CORE_PORT=${CORE_PORT} URL=${URL} UNIT=${UNIT} DDNS=${DDNS_UNIT} PAM_HOME_R='${PAM_REMOTE_HOME}' IP_SOURCES='${IP_SOURCES}' bash -s" <<'EOF'
set -eu
C="$HOME/.config/familiar-home"; D="$HOME/.config/systemd/user"; PH="${PAM_HOME_R/#\~/$HOME}"
mkdir -p "$C" "$D" "$PH/logs"
cat > "$C/Caddyfile" <<CF
# 由 ops/home_direct_path.sh 生成：家宽直连入口 ${URL} → Core 公网口 127.0.0.1:${CORE_PORT}
{
	admin off
	auto_https disable_redirects
}
${URL} {
	tls {
		# DNS-01：家宽 80/443 入站多半被封，HTTP-01 / TLS-ALPN-01 走不通；token 由 systemd EnvironmentFile 注入
		dns cloudflare {env.CF_API_TOKEN}
	}
	reverse_proxy 127.0.0.1:${CORE_PORT} {
		flush_interval -1
		header_up X-Forwarded-For {remote_host}
	}
	log {
		output file ${PH}/logs/home-caddy.log {
			roll_size 10mb
			roll_keep 3
		}
	}
}
CF
cat > "$D/$UNIT" <<UN
[Unit]
Description=Familiar 家宽直连入口（${URL} → 127.0.0.1:${CORE_PORT}；ops/home_direct_path.sh）
After=network-online.target

[Service]
EnvironmentFile=%h/.config/familiar-home/cf.env
ExecStart=%h/.local/bin/caddy-familiar run --config %h/.config/familiar-home/Caddyfile --adapter caddyfile
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
UN
cat > "$C/ddns.sh" <<'DD'
#!/bin/bash
# 由 ops/home_direct_path.sh 生成：把当前公网 IPv4 写到 Cloudflare 的 A 记录（proxied=false），没变化不写。每 5 分钟由 familiar-home-ddns.timer 跑。
# 测试：CF_API=http://127.0.0.1:端口 IP_SOURCES=http://127.0.0.1:端口/ip STATE=/tmp/x LOG=/dev/stdout bash ddns.sh
set -uo pipefail
C="${C:-$HOME/.config/familiar-home}"; . "$C/ddns.env"
CF_API="${CF_API:-https://api.cloudflare.com/client/v4}"
TOKEN_FILE="${TOKEN_FILE:-$C/cf.token}"; STATE="${STATE:-$HOME/.cache/familiar-home}"; LOG="${LOG:-$LOG_FILE}"
mkdir -p "$STATE" "$(dirname "$LOG")"
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }
ip=""
for u in $IP_SOURCES; do
  ip=$(curl -4 -s -m 8 "$u" 2>/dev/null | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | head -1); [ -n "$ip" ] && break
done
[ -n "$ip" ] || { log "拿不到公网 IP（${IP_SOURCES}）"; exit 1; }
# 和上次写成功的一样、且 6 小时内核对过 → 不碰 API
if [ -f "$STATE/last_ip" ] && [ "$(cat "$STATE/last_ip")" = "$ip" ] && [ -n "$(find "$STATE/last_ip" -mmin -360 2>/dev/null)" ]; then exit 0; fi
HDR=$(mktemp); chmod 600 "$HDR"; trap 'rm -f "$HDR"' EXIT
printf 'Authorization: Bearer %s\nContent-Type: application/json\n' "$(tr -d '[:space:]' < "$TOKEN_FILE")" > "$HDR"   # token 走 header 文件，不进命令行
api() { curl -sS -m 20 -H "@$HDR" "$@"; }
j() { python3 -c "import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1]))" "$1" 2>/dev/null; }
zid=$(api "$CF_API/zones?name=$ZONE" | j 'd["result"][0]["id"] if d.get("success") and d["result"] else ""')
[ -n "$zid" ] || { log "查不到 zone ${ZONE}（token 权限？）"; exit 1; }
rec=$(api "$CF_API/zones/$zid/dns_records?type=A&name=$SITE")
rid=$(printf '%s' "$rec" | j 'd["result"][0]["id"] if d.get("success") and d["result"] else ""')
cur=$(printf '%s' "$rec" | j 'd["result"][0]["content"] if d.get("success") and d["result"] else ""')
proxied=$(printf '%s' "$rec" | j 'd["result"][0].get("proxied") if d.get("success") and d["result"] else ""')
body=$(printf '{"type":"A","name":"%s","content":"%s","ttl":60,"proxied":false,"comment":"familiar home ddns"}' "$SITE" "$ip")
if [ -z "$rid" ]; then
  ok=$(api -X POST "$CF_API/zones/$zid/dns_records" --data "$body" | j 'd.get("success")'); act="创建"
elif [ "$cur" != "$ip" ] || [ "$proxied" != False ]; then
  ok=$(api -X PUT "$CF_API/zones/$zid/dns_records/$rid" --data "$body" | j 'd.get("success")'); act="更新（原 ${cur}）"
else
  ok=True; act=""
fi
if [ "$ok" = True ]; then
  echo "$ip" > "$STATE/last_ip"; [ -n "$act" ] && log "A $SITE ← $ip $act"; exit 0
fi
log "写 A ${SITE} ← ${ip} 失败（${act}）"; exit 1
DD
chmod +x "$C/ddns.sh"
cat > "$C/ddns.env" <<EV
SITE=${SITE}
ZONE=${ZONE}
IP_SOURCES="${IP_SOURCES}"
LOG_FILE=${PH}/logs/home-ddns.log
EV
cat > "$D/$DDNS.service" <<UN
[Unit]
Description=Familiar 家宽直连入口 DDNS（A ${SITE} ← 公网 IP；ops/home_direct_path.sh）
[Service]
Type=oneshot
ExecStart=/bin/bash %h/.config/familiar-home/ddns.sh
UN
cat > "$D/$DDNS.timer" <<UN
[Unit]
Description=Familiar 家宽直连入口 DDNS，每 5 分钟
[Timer]
OnBootSec=1min
OnUnitActiveSec=5min
AccuracySec=30s
[Install]
WantedBy=timers.target
UN
CF_API_TOKEN="$(cat "$C/cf.token")"; export CF_API_TOKEN
"$HOME/.local/bin/caddy-familiar" validate --config "$C/Caddyfile" --adapter caddyfile >/dev/null 2>&1 || { "$HOME/.local/bin/caddy-familiar" validate --config "$C/Caddyfile" --adapter caddyfile; exit 1; }
systemctl --user daemon-reload
systemctl --user enable --now "$DDNS.timer" >/dev/null
echo "  先跑一次 DDNS…"; bash "$C/ddns.sh" && echo "  DDNS：A ${SITE} = $(cat "$HOME/.cache/familiar-home/last_ip" 2>/dev/null)" || echo "  DDNS 失败，看 ${PH}/logs/home-ddns.log"
EOF
# 单元起停：enable --now（和 ops/public_tunnel.sh / public_edge_path.sh 一致）
echo "  ${UNIT} enable --now"
r "${START_UNIT}; sleep 4; systemctl --user is-active ${UNIT} || { journalctl --user -u ${UNIT} -n 20 --no-pager; exit 1; }"

# 4) config.toml：internet_url 追加（tomllib 读、改后校验、记账）
echo "4) config.toml [gateway] internet_url"
r "${REMOTE_PY} - add '${URL}' '${PAM_REMOTE_HOME}'" <<'PY'
import json, re, sys, tomllib
from pathlib import Path
mode, url, data = sys.argv[1], sys.argv[2], Path(sys.argv[3]).expanduser()
cfg, book = data / "config.toml", data / "home_path.added"
if not cfg.is_file():
    print(f"  缺 {cfg}：先部署 Core"); sys.exit(1)
text = cfg.read_text()
gw = tomllib.loads(text).get("gateway", {})
urls = [u.strip().rstrip("/") for u in str(gw.get("internet_url", "")).split(",") if u.strip()]
if url in urls:
    print(f"  已有 {url}，不动"); sys.exit(0)
urls.append(url)
line = 'internet_url = "' + ",".join(urls) + '"'
if re.search(r'(?m)^internet_url\s*=', text):
    new = re.sub(r'(?m)^internet_url\s*=.*$', line, text, count=1)
elif re.search(r'(?m)^\[gateway\]\s*$', text):
    new = re.sub(r'(?m)^\[gateway\]\s*$', "[gateway]\n" + line, text, count=1)
else:
    new = text.rstrip("\n") + "\n\n[gateway]\n" + line + "\n"
assert tomllib.loads(new)["gateway"]["internet_url"] == ",".join(urls), "改完校验不过"
cfg.write_text(new)
book.write_text(json.dumps({"internet_url": url}, ensure_ascii=False))
print(f"  internet_url = {','.join(urls)}（追加在末尾；pam-core 重启后进名册）")
PY
if [[ ${RESTART} -eq 1 ]]; then
  r 'systemctl --user is-active pam-core.service >/dev/null && systemctl --user restart pam-core.service && echo "  已重启 pam-core" || echo "  pam-core 没在跑，不启动"'
else
  echo "  没重启 pam-core（加 --restart，或下次部署时生效）"
fi

# 5) 收尾提示
cat <<EOF
装好：${URL} → ${HOST} 127.0.0.1:${CORE_PORT}。接下来：
  · 光猫和路由器：外网 TCP ${PORT} → 服务器局域网 IP 的 ${PORT}（两层 NAT 要各映射一次），然后 bash ops/home_direct_path.sh --check-inbound
  · 组配置 ${PAM_HA_GROUP}：
      HA_PUBLIC_URLS 把 ${URL} 放第一个（国内直连最快；下次 ops/public_tunnel.sh / 部署会按它重写 internet_url 顺序）
      HA_WATCHDOG_CHECKS 追加 "${UNIT}|${URL}"（巡检每分钟 GET /v1/health，连续 3 次不通重启单元）
  · 证书：Caddy 首次签发要 DNS-01 在 Cloudflare 上验证，通常 1–2 分钟；看 journalctl --user -u ${UNIT} -f
EOF
