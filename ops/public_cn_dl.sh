#!/bin/bash
# 干什么：在「国内入口」那台国内云主机（ops/public_cn_path.sh）上加一个安装包下载口 <HA_CN_DL_URL>/v1/app/i/<sha16>/<file>：
#         ①先看云主机本地静态目录 /var/lib/familiar-dl/static（发版时由 --sync-static 放进去的包，不依赖隧道、不依赖服务器出口）；
#         ②没有的才由 nginx 按内容寻址地址经已有的反向隧道（127.0.0.1:${TUN_PORT} → 服务器 Core）回源一次、存进本地缓存。
#         地址和 Core 的 /v1/app/i/… 一一对应、内容不变（Core 只在文件 sha256 对得上时才回），缓存永不过期，按 max_size 淘汰最久没用的（约留最近两版）。
#         和入口分开：单独端口、单独进程；下载总连接数和每连接速度有上限（总带宽 ≈ 连接数 × 每连接速度，给 ${HA_CN_PORT} 入口留余量），
#         回源时每个请求的读取速度也限住（隧道和聊天共用，不挤占入口）。超出连接数回 503，客户端退回原地址。
#         每 10 分钟预热一次：读 Core 的中文渠道 manifest（windows-zh / macos-zh / android-cn），新版本的包本地没有就先拉进缓存（静态目录里有的跳过）。
#         HTTPS：配了域名（HA_CN_DL_DOMAIN，或 HA_CN_DL_URL 是 https://域名[:端口]）就在同一个端口上同时给 http（老客户端、IP 直连）和 https（域名 + 证书）：
#           nginx stream 按首包识别 TLS 或明文，分到本机两个内部端口，PROXY 协议带回真实客户端地址（限连、限速仍按真实 IP）。
#           为什么要 https：下载页是 https，页面里点 http://IP 的下载链接，Chrome / Edge 当「混合内容下载」直接取消（11-16 在 Chrome 157 / Edge 157 实测，不保存、不提示、下载列表里也没有）。
#           为什么同端口：云厂商安全组只放行了 22 / 28810 / 28811；新增端口要去控制台开。不用 80/443：没备案的域名在国内云主机的 80/443/8080 上会被拦，28811 这类端口不拦。
#           证书：Let's Encrypt，DNS-01（域名在 Cloudflare 上，机器的 80/443 本来就不通）；在本机用 certbot（~/.cache/familiar-acme 里的 venv，来自 PyPI 的 certbot + certbot-dns-cloudflare）申请，
#           Cloudflare token 只在本机用，不上云主机；签好的证书传到云主机 /etc/familiar-dl/tls/。到期前 30 天内再跑 --cert 才会续（发版后台核对步骤会顺带跑一次）。
#         云主机上只新增：nginx-core 包（原来没有才装，装后停用它自带的 nginx.service）、/etc/familiar-dl/、/var/lib/familiar-dl/static、/var/cache/familiar-dl、/var/log/familiar-dl、
#         /usr/local/sbin/familiar-dl-warm、familiar-dl.service、familiar-dl-warm.service / .timer。不碰 familiar-cn-front / familiar-cn-limit、sshd、防火墙。
# 怎么跑：bash ops/public_cn_dl.sh                       只读检查：云主机、端口、磁盘、nginx、隧道、静态目录、证书、现有服务；打印将做的事
#         bash ops/public_cn_dl.sh --cert                配了域名时：保证 Cloudflare 上有「只解析（灰云）」的 A 记录指向云主机；证书没有或 30 天内到期就申请 / 续期并装到云主机、reload（幂等）
#         bash ops/public_cn_dl.sh --apply               安装 / 更新配置（可重复跑；改前先备份 nginx.conf 为 nginx.conf.bak-<时间>，不丢静态目录配置），装完在云主机本机验一次
#         bash ops/public_cn_dl.sh --sync-static [manifest]   把 manifest（默认 build/ota/ota-manifest.json）里 zh+en 六个包放进静态目录（ops/cn_dl_sync.py：幂等、先传临时名再 mv、核对字节数和 sha256、只留最近 3 版）
#                                                    可带 --src DIR / --rsync-src HOST:DIR / --keep N / --dry-run / --no-fetch，原样交给 cn_dl_sync.py；--site 默认 PAM_SITE_URL
#         bash ops/public_cn_dl.sh --render-conf         只把 nginx 配置打印出来（不连云主机，自测用）
#         bash ops/public_cn_dl.sh --remove              回滚：停并删上面这些；nginx 是本脚本装的才卸（Cloudflare 上的 A 记录要自己删，见输出）
# 需要：组配置 HA_CN_HOST / HA_CN_KEY / HA_CN_USER（同 public_cn_path.sh）；可选 HA_CN_DL_PORT（默认 28811）、HA_CN_DL_CONNS（全站并发的保险阀，默认 500；原 3）、HA_CN_DL_IP_CONNS（同一出口 IP 并发的保险阀，默认 200；原 2。校园/公司 NAT 后面是同一个 IP，不能按「几路」拒人；这两个数只防刷爆 fd/内存，正常人数碰不到，公平靠每连接 limit_rate + TCP 均分带宽）、
#       HA_CN_DL_RATE_KB（每连接 KB/s，默认 4096；原 1024 把单客户端压在 1MB/s，国内下载偏慢）、HA_CN_DL_FILL_KB（回源每请求 KB/s，默认 160）、HA_CN_DL_CACHE_MB（缓存上限，默认 600）、
#       HA_CN_DL_DOMAIN（下载域名，要在你的 Cloudflare 账号里）、HA_CN_DL_LOCAL_HTTP / HA_CN_DL_LOCAL_TLS（内部端口，默认 18822 / 18823）、
#       HA_CF_DNS_TOKEN_FILE / HA_CF_ZONE（同 home_direct_path.sh；token 文件没配时依次找组配置同目录的 cf_dns.token、cf_api_token）、HA_CN_DL_ACME_EMAIL（可选，Let's Encrypt 联系邮箱）。
#       云厂商安全组要放行 TCP ${HA_CN_DL_PORT} 入站（脚本管不到）。
# 装完还要做：安全组放行后从外面验通；在组配置写 HA_CN_DL_URL=https://<域名>:<端口>（没域名就写 http://<公网IP>:<端口>），之后 ops/release_ota.sh 写的 manifest 才给中文渠道带 mirror。
# 回滚：--apply 前的 nginx.conf 备份在云主机 /etc/familiar-dl/nginx.conf.bak-<时间>，把它拷回 nginx.conf 再 systemctl reload familiar-dl.service 即可（回到纯 http）；
#       把 HA_CN_DL_URL 改回 http://<IP>:<端口> 就不再给 https 镜像地址；Cloudflare 的 A 记录用 --remove 输出里的命令删。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "${HERE}/ha_env.sh"

MODE=check
SYNC_ARGS=(); SYNC_MANIFEST=""
while [[ $# -gt 0 ]]; do
  a="$1"; shift
  case "$a" in
    --apply) MODE=apply ;; --remove) MODE=remove ;; --cert) MODE=cert ;; --render-conf) MODE=render ;;
    --sync-static) MODE=sync; [[ $# -gt 0 && "$1" != --* ]] && { SYNC_MANIFEST="$1"; shift; } ;;
    --src|--rsync-src|--site|--keep) [[ $# -gt 0 ]] || { echo "${a} 要带一个值" >&2; exit 2; }; SYNC_ARGS+=("$a" "$1"); shift ;;
    --dry-run|--no-fetch) SYNC_ARGS+=("$a") ;;
    -h|--help) sed -n '2,48p' "$0"; exit 0 ;;
    *) echo "未知参数 ${a}（支持 --apply / --cert / --sync-static / --render-conf / --remove，见 --help）" >&2; exit 2 ;;
  esac
done

CN="${HA_CN_HOST:-}"
if [[ "${MODE}" != render ]]; then
  : "${CN:?组配置里没有 HA_CN_HOST（国内云主机公网 IP）}"
  : "${HA_CN_KEY:?组配置里没有 HA_CN_KEY（本机登录云主机的私钥）}"
fi
CN_KEY="${HA_CN_KEY:-}"; CN_KEY="${CN_KEY/#\~/$HOME}"
CN_USER="${HA_CN_USER:-root}"
PORT="${HA_CN_DL_PORT:-28811}"
TUN_PORT="${TUN_PORT:-18821}"
CONNS="${HA_CN_DL_CONNS:-500}"
IP_CONNS="${HA_CN_DL_IP_CONNS:-200}"
RATE_KB="${HA_CN_DL_RATE_KB:-4096}"
FILL_KB="${HA_CN_DL_FILL_KB:-160}"
CACHE_MB="${HA_CN_DL_CACHE_MB:-600}"
LOCAL_HTTP="${HA_CN_DL_LOCAL_HTTP:-18822}"
LOCAL_TLS="${HA_CN_DL_LOCAL_TLS:-18823}"
for v in PORT CONNS IP_CONNS RATE_KB FILL_KB CACHE_MB LOCAL_HTTP LOCAL_TLS; do [[ "${!v}" =~ ^[0-9]+$ && "${!v}" -gt 0 ]] || { echo "${v}='${!v}' 要是正整数" >&2; exit 2; }; done
[[ ${PORT} -ge 1024 && ${PORT} -le 65535 && ${PORT} -ne ${HA_CN_PORT} ]] || { echo "HA_CN_DL_PORT=${PORT} 要是 1024–65535、且不同于入口端口 ${HA_CN_PORT}" >&2; exit 2; }
[[ ${LOCAL_HTTP} -ne ${LOCAL_TLS} && ${LOCAL_HTTP} -ne ${PORT} && ${LOCAL_TLS} -ne ${PORT} && ${LOCAL_HTTP} -ne ${TUN_PORT} && ${LOCAL_TLS} -ne ${TUN_PORT} ]] || { echo "内部端口 ${LOCAL_HTTP} / ${LOCAL_TLS} 不能和 ${PORT}、${TUN_PORT} 或彼此相同" >&2; exit 2; }
# 下载域名：HA_CN_DL_DOMAIN 优先；没写就从 HA_CN_DL_URL（https://域名[:端口]）里取；都没有 = 只给 http://IP
DOMAIN="${HA_CN_DL_DOMAIN:-}"
if [[ -z "${DOMAIN}" && "${HA_CN_DL_URL:-}" =~ ^https://([A-Za-z0-9.-]+)(:[0-9]+)?/?$ ]]; then DOMAIN="${BASH_REMATCH[1]}"; fi
DOMAIN="$(printf %s "${DOMAIN}" | tr 'A-Z' 'a-z')"
if [[ -n "${DOMAIN}" && ! "${DOMAIN}" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]]; then echo "HA_CN_DL_DOMAIN='${DOMAIN}' 不像域名" >&2; exit 2; fi
TLS_DIR=/etc/familiar-dl/tls
STATIC_DIR=/var/lib/familiar-dl/static
if [[ -n "${DOMAIN}" ]]; then URL="https://${DOMAIN}:${PORT}"; else URL="http://${CN}:${PORT}"; fi
SUDO=""; [[ "${CN_USER}" == root ]] || SUDO="sudo"
c() { ssh -i "$CN_KEY" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 -o ControlPath=none "${CN_USER}@${CN}" "$@"; }

# nginx 配置（本机渲染，经 ssh 传到云主机）。没配域名：和从前一样 http 直接 listen ${PORT}；配了域名：stream 在 ${PORT} 上按首包分流到两个只听 127.0.0.1 的内部 server。
# 本地静态目录先于回源：location 里 try_files $uri @fill，没有的才走 @fill（回源参数不变）。
render_conf() {
  local load_stream="" stream_block="" listen_lines="" ssl_lines="" realip_lines=""
  if [[ -n "${DOMAIN}" ]]; then
    load_stream='load_module /usr/lib/nginx/modules/ngx_stream_module.so;'
    stream_block="stream {
  map \$ssl_preread_protocol \$dl_up { \"\" 127.0.0.1:${LOCAL_HTTP}; default 127.0.0.1:${LOCAL_TLS}; }
  server {
    listen ${PORT};
    ssl_preread on;
    proxy_pass \$dl_up;
    proxy_protocol on;
    proxy_connect_timeout 5s;
    proxy_timeout 1h;
  }
}"
    listen_lines="    listen 127.0.0.1:${LOCAL_HTTP} proxy_protocol;
    listen 127.0.0.1:${LOCAL_TLS} ssl proxy_protocol;"
    ssl_lines="    ssl_certificate ${TLS_DIR}/fullchain.pem;
    ssl_certificate_key ${TLS_DIR}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:dlssl:1m;
    ssl_session_timeout 1h;"
    realip_lines="  set_real_ip_from 127.0.0.1;
  real_ip_header proxy_protocol;"
  else
    listen_lines="    listen ${PORT};"
  fi
  cat <<CONF
# ops/public_cn_dl.sh 生成，改了重跑 --apply（旧版备份在 nginx.conf.bak-<时间>）
${load_stream}
user www-data;
worker_processes 2;
worker_rlimit_nofile 4096;
pid /run/familiar-dl.pid;
error_log /var/log/familiar-dl/error.log warn;
events { worker_connections 1024; }
${stream_block}
http {
  access_log /var/log/familiar-dl/access.log;
  server_tokens off;
  sendfile on;
  tcp_nopush on;
${realip_lines}
  proxy_cache_path /var/cache/familiar-dl levels=1:2 keys_zone=dl:10m max_size=${CACHE_MB}m inactive=365d use_temp_path=off;
  limit_conn_zone \$server_name zone=dl_all:1m;
  limit_conn_zone \$binary_remote_addr zone=dl_ip:1m;
  map \$remote_addr \$dl_rate { 127.0.0.1 0; default ${RATE_KB}k; }
  server {
${listen_lines}
${ssl_lines}
    # 超限仍回 503（现有客户端和 mirror_probe 都按 503 退回主链接重试），但带 Retry-After 和人话说明，而不是裸 503
    limit_conn_status 503;
    error_page 503 @busy;
    location @busy {
      default_type text/plain;
      add_header Retry-After 5 always;
      return 503 "下载人数较多，请 5 秒后重试，或使用官网主下载链接。\n";
    }
    # 本地存放的包（${STATIC_DIR}/<路径>，发版时 ops/cn_dl_sync.py 放进去）直接给，不依赖隧道；没有的才走 @fill 回源（原来的行为）
    # 响应头和 Core 吐文件时一致（Content-Type、attachment 文件名、不可变缓存）：没有 Content-Disposition 时 Chrome 点链接会把 .zip 当文本打开而不是下载
    location ~ "^/v1/app/i/[0-9a-f]{16}/(?<dl_name>[A-Za-z0-9._-]+\.(apk|zip|exe))\$" {
      root ${STATIC_DIR};
      types { application/zip zip; application/vnd.android.package-archive apk; application/vnd.microsoft.portable-executable exe; }
      default_type application/octet-stream;
      limit_conn dl_all ${CONNS};
      limit_conn dl_ip ${IP_CONNS};
      limit_rate \$dl_rate;
      add_header X-Familiar-Cache HIT always;
      add_header Content-Disposition 'attachment; filename="\$dl_name"' always;
      add_header Cache-Control "public, max-age=31536000, immutable" always;
      try_files \$uri @fill;
    }
    location @fill {
      limit_conn dl_all ${CONNS};
      limit_conn dl_ip ${IP_CONNS};
      limit_rate \$dl_rate;
      proxy_pass http://127.0.0.1:${TUN_PORT};
      proxy_http_version 1.1;
      proxy_set_header Connection "";
      proxy_cache dl;
      proxy_cache_key \$uri;
      proxy_cache_valid 200 365d;
      proxy_cache_lock on;
      proxy_cache_lock_timeout 30m;
      proxy_cache_lock_age 30m;
      proxy_limit_rate ${FILL_KB}k;
      proxy_ignore_client_abort on;
      proxy_force_ranges on;
      proxy_read_timeout 120s;
      proxy_ignore_headers Set-Cookie;
      add_header X-Familiar-Cache \$upstream_cache_status always;
    }
    location = /healthz { access_log off; return 200 "ok\n"; }
    location / { return 404; }
  }
}
CONF
}

if [[ "${MODE}" == render ]]; then render_conf; exit 0; fi

echo "国内下载口：${URL}/v1/app/i/<sha16>/<file> → 云主机本地静态目录 ${STATIC_DIR}，没有的回源 127.0.0.1:${TUN_PORT}；总连接 ${CONNS} × ${RATE_KB} KB/s，回源 ${FILL_KB} KB/s，缓存 ${CACHE_MB} MB；$([[ -n "${DOMAIN}" ]] && echo "https 域名 ${DOMAIN}（同端口 stream 分流，内部 ${LOCAL_HTTP}/${LOCAL_TLS}）" || echo "只有 http"); 模式 ${MODE}"

# ── Cloudflare token / 域名工具（--cert、--remove 用）──────────────────────────────────────
cf_token_file() {
  local f="${HA_CF_DNS_TOKEN_FILE:-}" d; d="$(dirname "${PAM_HA_GROUP}")"
  [[ -n "$f" ]] && { echo "${f/#\~/$HOME}"; return; }
  for n in cf_dns.token cf_api_token; do [[ -f "$d/$n" ]] && { echo "$d/$n"; return; }; done
  echo "$d/cf_dns.token"
}
cf_zone() { local z="${HA_CF_ZONE:-}"; [[ -n "$z" ]] && { echo "$z"; return; }; awk -F. '{print $(NF-1)"."$NF}' <<<"${DOMAIN}"; }
# cf_dns_ensure：A 记录 DOMAIN → CN（只解析，不开橙云）。幂等：已是目标就不动；打印做了什么（不打印 token）。
cf_dns_ensure() {
  local tf; tf="$(cf_token_file)"; [[ -f "$tf" ]] || { echo "没有 Cloudflare token 文件 ${tf}（HA_CF_DNS_TOKEN_FILE；权限 Zone › DNS › Edit）" >&2; return 2; }
  CF_TOKEN_FILE="$tf" CF_ZONE="$(cf_zone)" CF_NAME="${DOMAIN}" CF_IP="${CN}" python3 - <<'PY'
import json, os, urllib.request, urllib.error, sys
tok = open(os.environ["CF_TOKEN_FILE"]).read().strip()
if "=" in tok:  # 兼容 KEY=value 形式的文件
    tok = tok.split("=", 1)[1].strip().strip("\"'")
def api(method, path, body=None):
    req = urllib.request.Request("https://api.cloudflare.com/client/v4" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try: return json.load(e)
        except Exception: return {"success": False, "errors": [str(e)]}
z = api("GET", "/zones?name=" + os.environ["CF_ZONE"])
if not z.get("success") or not z.get("result"):
    sys.exit(f"读不到 zone {os.environ['CF_ZONE']}：{z.get('errors')}")
zid = z["result"][0]["id"]
name, ip = os.environ["CF_NAME"], os.environ["CF_IP"]
cur = api("GET", f"/zones/{zid}/dns_records?name={name}")
if not cur.get("success"):
    sys.exit(f"读 DNS 记录失败：{cur.get('errors')}")
body = {"type": "A", "name": name, "content": ip, "ttl": 300, "proxied": False, "comment": "Familiar 国内下载镜像（仅解析；ops/public_cn_dl.sh）"}
recs = cur["result"]
if len(recs) > 1 or (recs and recs[0]["type"] != "A"):
    sys.exit(f"{name} 已有 {[(r['type'], r['content']) for r in recs]}，不是单条 A 记录，不自动改；请先在 Cloudflare 里处理")
if not recs:
    r = api("POST", f"/zones/{zid}/dns_records", body)
    print(f"  DNS：已创建 {name} A {ip}（只解析，id={r['result']['id']}）" if r.get("success") else f"创建 DNS 失败：{r.get('errors')}")
    sys.exit(0 if r.get("success") else 1)
rec = recs[0]
if rec["content"] == ip and not rec["proxied"]:
    print(f"  DNS：{name} A {ip} 已是只解析，不动（id={rec['id']}）"); sys.exit(0)
r = api("PUT", f"/zones/{zid}/dns_records/{rec['id']}", body)
print(f"  DNS：已更新 {name}（原 {rec['content']} proxied={rec['proxied']}）→ {ip} 只解析（id={rec['id']}）" if r.get("success") else f"更新 DNS 失败：{r.get('errors')}")
sys.exit(0 if r.get("success") else 1)
PY
}

if [[ "${MODE}" == sync ]]; then
  [[ -n "${SYNC_MANIFEST}" ]] || SYNC_MANIFEST="${REPO}/build/ota/ota-manifest.json"
  [[ -f "${SYNC_MANIFEST}" ]] || { echo "没有 manifest：${SYNC_MANIFEST}" >&2; exit 2; }
  have_site=0; for x in "${SYNC_ARGS[@]+"${SYNC_ARGS[@]}"}"; do [[ "$x" == --site ]] && have_site=1; done
  if [[ ${have_site} == 0 ]]; then
    # shellcheck source=lib/build_env.sh
    source "${HERE}/lib/build_env.sh"
    _site="$(familiar_build_get PAM_SITE_URL 2>/dev/null || true)"; [[ -n "${_site}" ]] && SYNC_ARGS+=(--site "${_site%/}")
  fi
  HA_CN_HOST="${CN}" HA_CN_KEY="${CN_KEY}" HA_CN_USER="${CN_USER}" exec python3 "${HERE}/cn_dl_sync.py" "${SYNC_MANIFEST}" "${SYNC_ARGS[@]+"${SYNC_ARGS[@]}"}"
fi

if [[ "${MODE}" == cert ]]; then
  [[ -n "${DOMAIN}" ]] || { echo "没配下载域名（HA_CN_DL_DOMAIN，或 HA_CN_DL_URL=https://域名:端口），无需证书" >&2; exit 2; }
  cf_dns_ensure
  # 云主机上现有证书：域名对、30 天内不到期就不动
  if [[ "${FORCE_CERT:-0}" != 1 ]] && c "openssl x509 -noout -checkend $((30*86400)) -in ${TLS_DIR}/fullchain.pem >/dev/null 2>&1 && openssl x509 -noout -ext subjectAltName -in ${TLS_DIR}/fullchain.pem 2>/dev/null | grep -q 'DNS:${DOMAIN}\$'"; then
    echo "  证书：云主机上已有 ${DOMAIN} 的证书且 30 天内不到期（$(c "openssl x509 -noout -enddate -in ${TLS_DIR}/fullchain.pem")），不动（FORCE_CERT=1 强制重签）"
    exit 0
  fi
  ACME_HOME="${HA_CN_DL_ACME_HOME:-$HOME/.cache/familiar-acme}"
  if [[ ! -x "${ACME_HOME}/venv/bin/certbot" ]]; then
    echo "  装 certbot（${ACME_HOME}/venv，PyPI 的 certbot + certbot-dns-cloudflare）"
    mkdir -p "${ACME_HOME}" && python3 -m venv "${ACME_HOME}/venv" && "${ACME_HOME}/venv/bin/pip" install -q certbot certbot-dns-cloudflare
  fi
  tf="$(cf_token_file)"; ini="$(umask 077; mktemp "${TMPDIR:-/tmp}/familiar-cf-ini.XXXXXX")"; trap 'rm -f "$ini"' EXIT
  tok="$(tr -d '[:space:]' < "$tf")"; [[ "$tok" == *=* ]] && tok="${tok#*=}"
  printf 'dns_cloudflare_api_token = %s\n' "$tok" > "$ini"; unset tok
  email_args=(--register-unsafely-without-email); [[ -n "${HA_CN_DL_ACME_EMAIL:-}" ]] && email_args=(-m "${HA_CN_DL_ACME_EMAIL}")
  "${ACME_HOME}/venv/bin/certbot" certonly --non-interactive --agree-tos "${email_args[@]}" \
    --dns-cloudflare --dns-cloudflare-credentials "$ini" --dns-cloudflare-propagation-seconds 40 \
    --keep-until-expiring -d "${DOMAIN}" \
    --config-dir "${ACME_HOME}/config" --work-dir "${ACME_HOME}/work" --logs-dir "${ACME_HOME}/logs" 2>&1 | grep -v -i -E 'token|credential' || true
  live="${ACME_HOME}/config/live/${DOMAIN}"
  [[ -f "${live}/fullchain.pem" && -f "${live}/privkey.pem" ]] || { echo "没签出证书（日志 ${ACME_HOME}/logs/letsencrypt.log）" >&2; exit 1; }
  openssl x509 -noout -checkend $((7*86400)) -in "${live}/fullchain.pem" >/dev/null || { echo "本机证书已过期或 7 天内到期，不上传" >&2; exit 1; }
  # 传到云主机：先写临时名，核对证书和私钥配对再 mv；私钥 0600
  c "$SUDO mkdir -p ${TLS_DIR} && $SUDO chmod 700 ${TLS_DIR} && umask 077 && cat > ${TLS_DIR}/.privkey.new" < "${live}/privkey.pem"
  c "umask 022 && cat > ${TLS_DIR}/.fullchain.new" < "${live}/fullchain.pem"
  c "SUDO='${SUDO}' TLS_DIR='${TLS_DIR}' bash -s" <<'EOF'
set -euo pipefail
cd "$TLS_DIR"
[ "$(openssl x509 -noout -pubkey -in .fullchain.new | sha256sum)" = "$(openssl pkey -pubout -in .privkey.new | sha256sum)" ] || { echo "证书和私钥不配对，不安装" >&2; rm -f .fullchain.new .privkey.new; exit 1; }
$SUDO chmod 600 .privkey.new; $SUDO chmod 644 .fullchain.new
$SUDO mv -f .privkey.new privkey.pem; $SUDO mv -f .fullchain.new fullchain.pem
echo "  证书已装到 ${TLS_DIR}：$(openssl x509 -noout -enddate -in fullchain.pem)"
if systemctl is-active -q familiar-dl.service && grep -q "${TLS_DIR}/fullchain.pem" /etc/familiar-dl/nginx.conf 2>/dev/null; then
  /usr/sbin/nginx -t -q -c /etc/familiar-dl/nginx.conf && $SUDO systemctl reload familiar-dl.service && echo "  已 reload familiar-dl（新证书生效）"
fi
EOF
  echo "证书就绪。下一步：bash ops/public_cn_dl.sh --apply（把 nginx 切到 https + http 同端口）"
  exit 0
fi

if [[ "${MODE}" == remove ]]; then
  c "SUDO='${SUDO}' bash -s" <<'EOF'
set -u
$SUDO systemctl disable --now familiar-dl-warm.timer familiar-dl-warm.service familiar-dl.service 2>/dev/null
$SUDO rm -f /etc/systemd/system/familiar-dl.service /etc/systemd/system/familiar-dl-warm.service /etc/systemd/system/familiar-dl-warm.timer /usr/local/sbin/familiar-dl-warm
$SUDO systemctl daemon-reload
if [ -f /etc/familiar-dl/installed-nginx ]; then $SUDO apt-get -y -q purge nginx-light nginx-core nginx-common 'libnginx-mod-*' >/dev/null 2>&1; echo "  已卸 nginx（本脚本装的）"; fi
$SUDO rm -rf /etc/familiar-dl /var/cache/familiar-dl /var/log/familiar-dl /var/lib/familiar-dl
echo "  已删 familiar-dl 的服务、配置、证书、静态目录、缓存和日志"
EOF
  echo "已回滚：${URL}（组配置里的 HA_CN_DL_URL 要自己删，下次发版 manifest 就不再带 mirror；安全组里的 ${PORT} 可以关掉）"
  [[ -n "${DOMAIN}" ]] && echo "Cloudflare 上 ${DOMAIN} 的 A 记录要自己删：在 Cloudflare 控制台 DNS 里删，或用有 DNS 编辑权限的 token 对 /zones/<zone>/dns_records/<id> 发 DELETE（id 见上次 --cert 的输出）"
  exit 0
fi

# ── 只读检查（check / apply 前都跑）──────────────────────────────────────────
c "PORT=${PORT} TUN_PORT=${TUN_PORT} ENTRY=${HA_CN_PORT} TLS_DIR=${TLS_DIR} STATIC_DIR=${STATIC_DIR} DOMAIN='${DOMAIN}' bash -s" <<'EOF'
set -u
echo "  云主机：$(hostname)，$(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-?}")，$(nproc) 核，内存 $(free -m | awk '/^Mem/ {print $2}') MB"
echo "  磁盘：/var/cache 所在分区剩 $(df -BM --output=avail /var/cache | tail -1 | tr -d ' ')"
if ss -ltn 2>/dev/null | grep -qE "[:.]${PORT} "; then echo "  端口 ${PORT}：已被占用 ← $(ss -ltnp 2>/dev/null | grep -E "[:.]${PORT} " | grep -oE 'users:\(.*' | head -1)"; else echo "  端口 ${PORT}：空闲"; fi
echo "  nginx：$(dpkg-query -W -f='${Package} ${Version}\n' nginx-light nginx-core nginx-full nginx 2>/dev/null | head -1 || true)$(command -v nginx >/dev/null || echo '没装（--apply 时装 nginx-core）')"
echo "  stream 模块：$([ -f /usr/lib/nginx/modules/ngx_stream_module.so ] && echo 有 || echo '没有（--apply 时装 nginx-core 会带上；https 同端口分流要用）')"
echo "  隧道 127.0.0.1:${TUN_PORT}/v1/health：$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:${TUN_PORT}/v1/health || echo 不通)"
echo "  入口 ${ENTRY}：$(systemctl is-active familiar-cn-front.socket 2>/dev/null)；familiar-dl：$(systemctl is-active familiar-dl.service 2>/dev/null)；预热定时：$(systemctl is-active familiar-dl-warm.timer 2>/dev/null)"
echo "  静态目录 ${STATIC_DIR}：$(find ${STATIC_DIR} -type f ! -name '.*' 2>/dev/null | wc -l) 个包，$(du -sh ${STATIC_DIR} 2>/dev/null | cut -f1)"
if [ -n "${DOMAIN}" ]; then
  if [ -f "${TLS_DIR}/fullchain.pem" ]; then echo "  证书 ${DOMAIN}：$(openssl x509 -noout -enddate -in ${TLS_DIR}/fullchain.pem)，$(openssl x509 -noout -ext subjectAltName -in ${TLS_DIR}/fullchain.pem 2>/dev/null | grep -o 'DNS:[^ ,]*' | head -1)"; else echo "  证书 ${DOMAIN}：还没有（先 --cert）"; fi
fi
EOF
if [[ "${MODE}" == check ]]; then
  echo "只读检查完。$([[ -n "${DOMAIN}" ]] && echo "https：先 --cert（DNS + 证书），再 --apply；" )安装：bash ops/public_cn_dl.sh --apply；外面要能连，先在云厂商控制台的安全组放行 TCP ${PORT} 入站"; exit 0
fi

# ── apply ──────────────────────────────────────────────────────────────────────
if [[ -n "${DOMAIN}" ]] && ! c "test -s ${TLS_DIR}/fullchain.pem && test -s ${TLS_DIR}/privkey.pem"; then
  echo "配了域名 ${DOMAIN} 但云主机上还没有证书：先 bash ops/public_cn_dl.sh --cert，再 --apply" >&2; exit 2
fi
NEW_CONF="$(mktemp "${TMPDIR:-/tmp}/familiar-dl-conf.XXXXXX")"; render_conf > "${NEW_CONF}"
c "$SUDO mkdir -p /etc/familiar-dl && cat > /etc/familiar-dl/nginx.conf.new" < "${NEW_CONF}"; rm -f "${NEW_CONF}"

c "PORT=${PORT} TUN_PORT=${TUN_PORT} CONNS=${CONNS} RATE_KB=${RATE_KB} FILL_KB=${FILL_KB} CACHE_MB=${CACHE_MB} DOMAIN='${DOMAIN}' STATIC_DIR='${STATIC_DIR}' SUDO='${SUDO}' bash -s" <<'EOF'
set -euo pipefail
if ! command -v nginx >/dev/null || { [ -n "$DOMAIN" ] && [ ! -f /usr/lib/nginx/modules/ngx_stream_module.so ]; }; then
  was_installed=0; command -v nginx >/dev/null && was_installed=1
  $SUDO env DEBIAN_FRONTEND=noninteractive apt-get -y -q install nginx-core >/dev/null
  if [ "$was_installed" = 0 ]; then
    $SUDO mkdir -p /etc/familiar-dl && $SUDO touch /etc/familiar-dl/installed-nginx
    # 包自带的 nginx.service 在 80 端口起了默认站点：停掉、禁用，只跑我们自己的实例
    $SUDO systemctl disable --now nginx.service >/dev/null 2>&1 || true
  fi
fi
$SUDO mkdir -p /etc/familiar-dl /var/cache/familiar-dl /var/log/familiar-dl "$STATIC_DIR"
$SUDO chown www-data:www-data /var/cache/familiar-dl /var/log/familiar-dl
$SUDO chmod 755 /var/lib/familiar-dl "$STATIC_DIR"
# 新配置先用 nginx -t 验过才换；换之前把现有的备份（和上一份内容一样就不重复备份）
$SUDO /usr/sbin/nginx -t -q -c /etc/familiar-dl/nginx.conf.new
if [ -f /etc/familiar-dl/nginx.conf ] && ! cmp -s /etc/familiar-dl/nginx.conf /etc/familiar-dl/nginx.conf.new; then
  b=/etc/familiar-dl/nginx.conf.bak-$(date +%Y%m%d-%H%M%S); $SUDO cp -p /etc/familiar-dl/nginx.conf "$b"; echo "  已备份旧配置 → $b"
fi
$SUDO mv -f /etc/familiar-dl/nginx.conf.new /etc/familiar-dl/nginx.conf
$SUDO tee /etc/systemd/system/familiar-dl.service >/dev/null <<UNIT
[Unit]
Description=Familiar 国内下载口（0.0.0.0:${PORT}，本地静态目录 + 缓存回源 127.0.0.1:${TUN_PORT}；ops/public_cn_dl.sh）
After=network-online.target

[Service]
Type=forking
PIDFile=/run/familiar-dl.pid
ExecStartPre=/usr/sbin/nginx -t -q -c /etc/familiar-dl/nginx.conf
ExecStart=/usr/sbin/nginx -c /etc/familiar-dl/nginx.conf
ExecReload=/usr/sbin/nginx -c /etc/familiar-dl/nginx.conf -s reload
ExecStop=/usr/sbin/nginx -c /etc/familiar-dl/nginx.conf -s quit
Restart=on-failure

[Install]
WantedBy=multi-user.target
UNIT
$SUDO tee /usr/local/sbin/familiar-dl-warm >/dev/null <<WARM
#!/usr/bin/env python3
# ops/public_cn_dl.sh 装的：读 Core 中文渠道的 manifest，内容寻址的新包还没在本地（静态目录或缓存）就经本机下载口拉一遍（校验 sha256），发版后第一个下载的人不用等回源。
# 静态目录里已有的包 HEAD 就是 HIT，直接跳过；发版时 ops/cn_dl_sync.py 会先把包放进静态目录，这里只是兜底。
import hashlib, json, sys, urllib.request
TUN, DL = "http://127.0.0.1:${TUN_PORT}", "http://127.0.0.1:${PORT}"
for plat, ch in (("windows", "zh"), ("macos", "zh"), ("android", "cn")):
    try:
        m = json.load(urllib.request.urlopen(f"{TUN}/v1/app/manifest?platform={plat}&channel={ch}", timeout=20))
    except Exception as e:
        print(f"{plat}-{ch}: 读不到 manifest：{e}"); continue
    url = str(m.get("url", ""))
    if not url.startswith("/v1/app/i/"):
        continue
    try:
        h = urllib.request.urlopen(urllib.request.Request(DL + url, method="HEAD"), timeout=30)
        if h.headers.get("X-Familiar-Cache") == "HIT":
            continue
    except Exception:
        pass
    d = hashlib.sha256(); n = 0
    try:
        with urllib.request.urlopen(DL + url, timeout=180) as r:
            while chunk := r.read(1 << 20):
                d.update(chunk); n += len(chunk)
    except Exception as e:
        print(f"{plat}-{ch}: 预热没完成（下次接着来）：{e}"); continue
    ok = d.hexdigest() == m.get("sha256", "").lower() and n == int(m.get("size", 0))
    print(f"{plat}-{ch}: 预热 {url} {n} 字节，sha256 {'对上' if ok else '对不上'}")
    if not ok:
        sys.exit(1)
WARM
$SUDO chmod 755 /usr/local/sbin/familiar-dl-warm
$SUDO tee /etc/systemd/system/familiar-dl-warm.service >/dev/null <<UNIT
[Unit]
Description=Familiar 国内下载口预热（新版本安装包先拉进本地缓存；ops/public_cn_dl.sh）
After=familiar-dl.service
Requires=familiar-dl.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/familiar-dl-warm
DynamicUser=yes
TimeoutStartSec=1h
UNIT
$SUDO tee /etc/systemd/system/familiar-dl-warm.timer >/dev/null <<UNIT
[Unit]
Description=Familiar 国内下载口每 10 分钟预热一次

[Timer]
OnBootSec=3min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
UNIT
$SUDO /usr/sbin/nginx -t -q -c /etc/familiar-dl/nginx.conf
$SUDO systemctl daemon-reload
$SUDO systemctl enable -q familiar-dl.service familiar-dl-warm.timer
if systemctl is-active -q familiar-dl.service; then
  $SUDO systemctl reload familiar-dl.service
  # reload 之后监听 socket 的种类变了（http ↔ stream）时，旧 worker 可能还占着：给 2 秒，端口不答就 restart 一次
  sleep 2
  curl -s -m 5 -o /dev/null "http://127.0.0.1:${PORT}/healthz" || { echo "  reload 后 ${PORT} 没响应，restart 一次"; $SUDO systemctl restart familiar-dl.service; sleep 1; }
else $SUDO systemctl start familiar-dl.service; fi
$SUDO systemctl start familiar-dl-warm.timer
EOF

# 验：云主机本机 health（http 与 https）、入口没受影响、取一个当前包的前 1 MB（会触发回源和缓存，或直接命中静态目录）
c "PORT=${PORT} TUN_PORT=${TUN_PORT} ENTRY=${HA_CN_PORT} DOMAIN='${DOMAIN}' bash -s" <<'EOF'
set -u
echo "  下载口 http  /healthz：$(curl -s -m 5 http://127.0.0.1:${PORT}/healthz)"
[ -n "${DOMAIN}" ] && echo "  下载口 https /healthz：$(curl -s -m 5 --resolve ${DOMAIN}:${PORT}:127.0.0.1 https://${DOMAIN}:${PORT}/healthz)（用域名 ${DOMAIN} 验证书）"
echo "  入口 ${ENTRY}/v1/health：$(curl -s -m 8 -o /dev/null -w '%{http_code} %{time_total}s' http://127.0.0.1:${ENTRY}/v1/health)"
u=$(curl -s -m 15 "http://127.0.0.1:${TUN_PORT}/v1/app/manifest?platform=macos&channel=zh" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("url",""))' 2>/dev/null)
case "$u" in
  /v1/app/i/*) echo "  ${u} 前 1 MB：$(curl -s -m 60 -r 0-1048575 -o /dev/null -D - -w '%{http_code} %{size_download}B' "http://127.0.0.1:${PORT}${u}" | grep -iE '^x-familiar-cache|^[0-9]{3} ' | tr -d '\r' | tr '\n' ' ')" ;;
  *) echo "  Core 的 manifest 还没给内容寻址地址（Core 还没升到带 /v1/app/i/ 的版本），预热会等到那时再拉" ;;
esac
EOF
echo "国内下载口：${URL}/v1/app/i/<sha16>/<file>"
echo "下一步：①安全组放行 TCP ${PORT} 入站，从外面 curl -r 0-1048575 验一次；②组配置写 HA_CN_DL_URL=${URL}，之后发版的 manifest 给中文渠道带 mirror；③发版时 ops/release/tools/release_now.sh 会在后台跑 --sync-static 把新包放进静态目录。"
