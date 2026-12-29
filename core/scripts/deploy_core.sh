#!/usr/bin/env bash
# 用途：把 Agent Core 部署到一台服务器：rsync core/ 与 web/dist、uv sync、按节点写 config.toml 的模型 providers、写 systemd --user 单元 pam-core.service 并启动；
#       配了 HA_MODEL_TUNNEL_<node> 的那台另装 pam-qwen-tunnel.service（SSH 转发到那台的 127.0.0.1:18099）。
#       Core 是单核（主备层已删除）：远端留着的 ha.toml 挪成 ha.toml.disabled，清掉以前的公网单元硬锁（core/scripts/ha_units.sh unlock），公网单元开机自启。
# 用法：[PAM_LOCALE=zh|en] core/scripts/deploy_core.sh <ssh 别名> [--apply]；默认只打印将执行的命令，加 --apply 才执行。参数见 ops/ha_env.sh 和 ops/ha_group.env.example（环境变量覆盖）。
# PAM_LOCALE：本 Core 实例服务的语言版本（默认 zh = cn 渠道；en = global 渠道），写进远端 config.toml 的 [locale] language；一个实例只服务一种语言。
# PAM_EXTRA_HOSTS：额外监听地址（逗号分隔，如局域网 IP）；默认取组配置的 HA_EXTRA_HOSTS_<node>；同样拒绝空、0.0.0.0、172.21.x.x。
# 依赖：ssh 别名、rsync、远端 uv（~/.local/bin/uv 或 PATH）与 tailscale（没给 HA_IP_<node> 时）；只监听 127.0.0.1 + tailnet IP（+ PAM_EXTRA_HOSTS），不用 docker，不碰 172.21.0.0/16，nice 10，不占 GPU。
set -euo pipefail
HOST="${1:-}"
[[ -n "${HOST}" && "${HOST}" != --* ]] || { echo "用法：$0 <ssh 别名> [--apply]" >&2; exit 2; }
source "$(cd "$(dirname "$0")/../.." && pwd)/ops/ha_env.sh" "$@"
PAM_LOCALE="${PAM_LOCALE:-zh}"
[[ "${PAM_LOCALE}" == zh || "${PAM_LOCALE}" == en ]] || { echo "PAM_LOCALE 只能是 zh 或 en（收到 ${PAM_LOCALE}）" >&2; exit 2; }

NODE_ID="${PAM_NODE_ID:-$(node_of_host "${HOST}")}"   # 组配置里的 ssh 别名 → node_id；不在组配置里就用别名本身
MY_IP="${PAM_TAILNET_IP:-$(server_ip "${NODE_ID}")}"
[[ ${APPLY} -eq 1 ]] && guard_ip "${MY_IP}" "${NODE_ID}"
PAM_EXTRA_HOSTS="${PAM_EXTRA_HOSTS-$(node_var HA_EXTRA_HOSTS "${NODE_ID}")}"
_uv="PAM_UV_INDEX_${NODE_ID//-/_}"; PAM_UV_INDEX="${PAM_UV_INDEX:-${!_uv:-}}"  # 某台连不上 pypi：组配置里按 node_id 给镜像
EXTRA_ARGS=""
IFS=',' read -ra _EXTRA <<< "${PAM_EXTRA_HOSTS}"
for ip in "${_EXTRA[@]}"; do
  ip="${ip//[[:space:]]/}"; [[ -z "${ip}" ]] && continue
  guard_ip "${ip}" "PAM_EXTRA_HOSTS"
  EXTRA_ARGS+=" --host ${ip}"
done

SYSD_DIR="%h/${PAM_REMOTE_DIR#\~/}"; SYSD_HOME="%h/${PAM_REMOTE_HOME#\~/}"
QWEN_UPSTREAM="${QWEN_UPSTREAM-$(node_var HA_MODEL_TUNNEL "${NODE_ID}")}"   # 这台的模型借另一台的 Strata：那台的 ssh 别名（空 = 不装模型隧道）
QWEN_TUNNEL_PORT=18792; QWEN_PORT=18099
# 海外模型服务商的出口代理（ops/egress_tunnel.sh 装的隧道，或别的 http/socks5 代理）：组配置 HA_EGRESS_PROXY_<node> 优先，其次 HA_EGRESS_PROXY。
# 组配置里写了（哪怕是空值）才传给 deploy_config：空 = 删掉、直连；都没写 = 不动远端 config.toml 里已有的 [llm] egress_proxy
_eg="HA_EGRESS_PROXY_${NODE_ID//-/_}"
EGRESS_ARG=""
if [[ -n "${!_eg+x}" ]]; then EGRESS="${!_eg}"; elif [[ -n "${HA_EGRESS_PROXY+x}" ]]; then EGRESS="${HA_EGRESS_PROXY}"; else EGRESS="-"; fi
if [[ "${EGRESS}" != "-" ]]; then
  [[ "${EGRESS}" =~ ^[A-Za-z0-9:/._@%+=-]*$ ]] || { echo "HA_EGRESS_PROXY 里有不允许的字符：只能是代理 URL（如 socks5h://127.0.0.1:18830）" >&2; exit 2; }
  EGRESS_ARG=" --egress-proxy=${EGRESS}"
fi
# 名册里的入口（[gateway] internet_url / cn_url / public_url）也由组配置渲染，不再靠手改线上 config.toml（public_url 错值只存在线上文件里的事故不再发生）：
# HA_PUBLIC_URLS（https 公网入口，按填写顺序）、HA_CN_URL（国内入口；没写但有 HA_CN_HOST 时取 http://<HA_CN_HOST>:<HA_CN_PORT>）、
# HA_PUBLIC_URL_<node> / HA_PUBLIC_URL_KIND_<node>（名册第一条，局域网地址）。哪项没写就不传 = 不动远端已有值。
GW_ARGS=""
_url_ok='^[A-Za-z0-9:/._,%+=@-]*$'
if [[ -n "${HA_PUBLIC_URLS// /}" ]]; then _v="${HA_PUBLIC_URLS//[[:space:]]/,}"; [[ "${_v}" =~ ${_url_ok} ]] || { echo "HA_PUBLIC_URLS 里有不允许的字符" >&2; exit 2; }; GW_ARGS+=" --internet-url=${_v}"; fi
_cn="${HA_CN_URL:-}"; [[ -n "${_cn}" || -z "${HA_CN_HOST:-}" ]] || _cn="http://${HA_CN_HOST}:${HA_CN_PORT:-28810}"
if [[ -n "${_cn}" ]]; then [[ "${_cn}" =~ ${_url_ok} ]] || { echo "HA_CN_URL 里有不允许的字符" >&2; exit 2; }; GW_ARGS+=" --cn-url=${_cn}"; fi
_pu="$(node_var HA_PUBLIC_URL "${NODE_ID}")"; _pk="$(node_var HA_PUBLIC_URL_KIND "${NODE_ID}")"
if [[ -n "${_pu}" ]]; then [[ "${_pu}" =~ ${_url_ok} ]] || { echo "HA_PUBLIC_URL_${NODE_ID} 里有不允许的字符" >&2; exit 2; }; GW_ARGS+=" --public-url=${_pu}"; fi
if [[ -n "${_pk}" ]]; then [[ "${_pk}" =~ ^[a-z]+$ ]] || { echo "HA_PUBLIC_URL_KIND_${NODE_ID} 只能是小写字母" >&2; exit 2; }; GW_ARGS+=" --public-url-kind=${_pk}"; fi
OUT="${PAM_OUT_DIR:-${REPO}/ops/secrets}"; UNIT="${OUT}/pam-core.${NODE_ID}.service"
mkdir -p "${OUT}"; chmod 700 "${OUT}"; [[ -f "${OUT}/.gitignore" ]] || echo '*' > "${OUT}/.gitignore"

cat > "${UNIT}" <<EOF
[Unit]
Description=personal-ai-muse Agent Core (${NODE_ID})
After=network-online.target

[Service]
WorkingDirectory=${SYSD_DIR}/core
Environment=PAM_HOME=${SYSD_HOME}
Environment=PAM_NODE_ID=${NODE_ID}
Environment=CUDA_VISIBLE_DEVICES=
ExecStart=${SYSD_DIR}/core/.venv/bin/pam serve --host 127.0.0.1 --host ${MY_IP}${EXTRA_ARGS} --port ${PAM_PORT}
Nice=10
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
TUNNEL_UNIT="${OUT}/pam-qwen-tunnel.${NODE_ID}.service"
cat > "${TUNNEL_UNIT}" <<EOF
[Unit]
Description=personal-ai-muse Qwen tunnel 127.0.0.1:${QWEN_TUNNEL_PORT} -> ${QWEN_UPSTREAM}:127.0.0.1:${QWEN_PORT}
After=network-online.target

[Service]
ExecStart=/usr/bin/ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -L 127.0.0.1:${QWEN_TUNNEL_PORT}:127.0.0.1:${QWEN_PORT} ${QWEN_UPSTREAM}
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF

echo "# 节点 ${NODE_ID} @ ${HOST}，语言版本 ${PAM_LOCALE}，监听 127.0.0.1 与 ${MY_IP}${PAM_EXTRA_HOSTS:+,${PAM_EXTRA_HOSTS}}:${PAM_PORT}；单元文件 ${UNIT}"
[[ ${APPLY} -eq 1 ]] || echo "# 预演模式：以下命令未执行（加 --apply 执行）"

run "ssh ${HOST} 'mkdir -p ${PAM_REMOTE_DIR}/core ${PAM_REMOTE_DIR}/web ${PAM_REMOTE_HOME} ~/.config/systemd/user && chmod 700 ${PAM_REMOTE_HOME}'"
# 服务版本：随 core/ 一起传上去，/v1/health 的 core_version 读它（远端没有 .git）；版本号用发版算的 PAM_DISPLAY_VERSION，没有就用 VERSION
# PAM_PROFILE（配置档 id；官方档的 @inject 取自 FAMILIAR_OVERLAY_DIR / FAMILIAR_INJECT_*）：BUILD_INFO 带 profile_id 与新装默认值种子，不给就不带（Core 按包内默认 = open 档的值）。已有数据目录不受影响
PROFILE_ARGS=()
if [[ -n "${PAM_PROFILE:-}" ]]; then
  python3 "${REPO}/profiles/compile.py" --profile "${PAM_PROFILE}" --quiet --out "${REPO}/profiles/out" || exit 2
  PROFILE_ARGS=(--profile-json "${REPO}/profiles/out/${PAM_PROFILE}.json")
fi
python3 "${REPO}/scripts/lib/write_build_info.py" "${REPO}/core/BUILD_INFO.json" --version "${PAM_DISPLAY_VERSION:-$(tr -d '[:space:]' < "${REPO}/VERSION")}" --sha "$(git -C "${REPO}" rev-parse --short=8 HEAD 2>/dev/null || true)" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} || exit 2
run "rsync -az --delete --exclude .venv --exclude __pycache__ --exclude .pytest_cache '${REPO}/core/' ${HOST}:${PAM_REMOTE_DIR}/core/"
# core 以 path 依赖引用 ../diary（agent-diary），uv sync 需要它在远端同级目录
[[ -d "${REPO}/diary" ]] && run "ssh ${HOST} 'mkdir -p ${PAM_REMOTE_DIR}/diary' && rsync -az --delete --exclude .venv --exclude __pycache__ --exclude .pytest_cache '${REPO}/diary/' ${HOST}:${PAM_REMOTE_DIR}/diary/"
WEB_DIST="${REPO}/web/dist"; [[ "${PAM_LOCALE}" == "en" ]] && WEB_DIST="${REPO}/web/dist-en"  # global 版托管英文构建（npm run build:en）
if [[ -d "${WEB_DIST}" ]]; then
  run "rsync -az --delete '${WEB_DIST}/' ${HOST}:${PAM_REMOTE_DIR}/web/dist/"
fi
# 不单独传 APK：GET /v1/app/android.apk 直接给下面 OTA 换上的 dist/android-cn.apk（没有才回落旧的 app-cn-debug.apk）
# OTA：ops/release_ota.sh 设 PAM_OTA_DIR；安装包先传临时文件名（.uploading 后缀），完成后 mv 原子替换；manifest 校验通过后才换
if [[ -n "${PAM_OTA_DIR:-}" ]]; then
  run "ssh ${HOST} 'mkdir -p ${PAM_REMOTE_HOME}/dist'"
  # 对每个安装包：查远端文件的 SHA256，一致就跳过
  for f in "${PAM_OTA_DIR}"/*.apk "${PAM_OTA_DIR}"/*.zip "${PAM_OTA_DIR}"/*.exe "${PAM_OTA_DIR}"/*.deb "${PAM_OTA_DIR}"/*.AppImage; do
    [[ -f "${f}" ]] || continue
    name="${f##*/}"
    local_sha="$(shasum -a 256 "${f}" | awk '{print $1}')"
    remote_sha="$(ssh "${HOST}" "shasum -a 256 ${PAM_REMOTE_HOME}/dist/${name} 2>/dev/null | awk '{print \$1}'" || true)"
    if [[ -n "${remote_sha}" && "${local_sha}" == "${remote_sha}" ]]; then
      echo "# ${name} SHA256 一致，跳过上传"
    else
      run "rsync -a '${f}' ${HOST}:${PAM_REMOTE_HOME}/dist/${name}.uploading"
      run "ssh ${HOST} 'mv ${PAM_REMOTE_HOME}/dist/${name}.uploading ${PAM_REMOTE_HOME}/dist/${name}'"
    fi
  done
  # manifest 最后传，且只在它列的每个包远端都在、字节数对得上时传：0.3.9.3 的 manifest 登记了 core-src.zip 而包不在，「装到自己的机器」下载必 404
  if [[ ${APPLY} -eq 1 ]]; then
    want="$(python3 -c 'import json, sys; [print(v["size"], v["file"]) for v in json.load(open(sys.argv[1])).values()]' "${PAM_OTA_DIR}/ota-manifest.json")"
    have="$(ssh "${HOST}" "cd ${PAM_REMOTE_HOME}/dist && wc -c $(printf '%s\n' "${want}" | awk '{print $2}' | tr '\n' ' ') 2>/dev/null" | awk '$2 != "total" {print $1, $2}' || true)"
    missing="$(comm -23 <(printf '%s\n' "${want}" | sort) <(printf '%s\n' "${have}" | sort))"
    [[ -z "${missing}" ]] || { echo "# ${HOST}:${PAM_REMOTE_HOME}/dist 缺包或大小不对（大小 文件名），不换 manifest：${missing//$'\n'/；}" >&2; exit 1; }
  fi
  run "rsync -a '${PAM_OTA_DIR}/ota-manifest.json' ${HOST}:${PAM_REMOTE_HOME}/dist/ota-manifest.json"
fi
# 按锁文件装依赖（core/scripts/uv_sync_mirrors.sh）：PyPI 不通按 policy deps.toml 换清华、阿里云，版本和哈希不变；组配置给了 PAM_UV_INDEX_<node>（这台连不上 pypi）就先试镜像
_prefer=0; [[ -z "${PAM_UV_INDEX:-}" ]] || _prefer=1
run "ssh ${HOST} 'cd ${PAM_REMOTE_DIR}/core && UV=\$(command -v uv || echo ~/.local/bin/uv) PAM_DEPS_PREFER_MIRROR=${_prefer} PAM_DEPS_POLICY_OVERRIDE=${PAM_REMOTE_HOME}/design/policies/deps.toml nice -n 10 bash scripts/uv_sync_mirrors.sh . --no-dev'"
# Playwright 浏览器本体（不要 root，装到远端 ~/.cache/ms-playwright，已装则跳过）：chromium 给云浏览器，chromium-headless-shell 给产物缩略图和导出 PDF。
# 换 Playwright 版本后两个都要重装；缺 headless-shell 时缩略图会 422（11-06 heyi 实例）
run "ssh ${HOST} 'cd ${PAM_REMOTE_DIR}/core && nice -n 10 .venv/bin/playwright install chromium chromium-headless-shell'" \
  || echo "警告：playwright install 失败（cdn.playwright.dev 不通？），云浏览器 / 缩略图可能不可用；部署后自检会再报"
TUNNEL=no
if [[ -n "${QWEN_UPSTREAM}" ]]; then  # 这台摸不到上游的 127.0.0.1:18099：先测能否 ssh 到上游
  TUNNEL=yes
  CHECK="ssh -o BatchMode=yes -o ConnectTimeout=10 ${HOST} 'ssh -o BatchMode=yes -o ConnectTimeout=8 ${QWEN_UPSTREAM} true'"
  printf '+ %s\n' "${CHECK}"
  if [[ ${APPLY} -eq 1 ]]; then eval "${CHECK}" >/dev/null 2>&1 || TUNNEL=no; else echo "# 预演按可达处理；--apply 时不可达则跳过隧道"; fi
  if [[ "${TUNNEL}" == yes ]]; then
    run "rsync -a '${TUNNEL_UNIT}' ${HOST}:.config/systemd/user/pam-qwen-tunnel.service"
    run "ssh ${HOST} 'systemctl --user daemon-reload && systemctl --user enable pam-qwen-tunnel.service && systemctl --user restart pam-qwen-tunnel.service'"
  else
    echo "# 跳过：${NODE_ID} 无法 ssh 到 ${QWEN_UPSTREAM}，不装 pam-qwen-tunnel.service" >&2
  fi
fi
SHARE_RELAY="${HA_SHARE_RELAY_URL%% *}"
[[ -z "${SHARE_RELAY}" || "${SHARE_RELAY}" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._/-]*)?$ ]] || { echo "HA_SHARE_RELAY_URL 必须是 https 地址（收到 ${SHARE_RELAY}）" >&2; exit 2; }
PEER_ARGS="$(peer_model_args "${NODE_ID}")"  # 组内其他服务器的模型（组配置 HA_MODEL_URL_<node_id>），带 token 访问
if [[ -n "${PEER_ARGS}" ]]; then
  if [[ -s "${PAM_MODEL_TOKEN}" ]]; then
    run "ssh ${HOST} 'mkdir -p ${PAM_REMOTE_HOME}/secrets && chmod 700 ${PAM_REMOTE_HOME}/secrets'"
    run "rsync -a '${PAM_MODEL_TOKEN}' ${HOST}:${PAM_REMOTE_HOME}/secrets/model-peer.token"
    run "ssh ${HOST} 'chmod 600 ${PAM_REMOTE_HOME}/secrets/model-peer.token'"
    PEER_ARGS+=" --peer-token-file ${PAM_REMOTE_HOME}/secrets/model-peer.token"
  else
    echo "警告：组配置有 HA_MODEL_URL_*，但缺 token ${PAM_MODEL_TOKEN}（先跑 ops/model_peer_tunnels.sh）；这次不加组内备用模型" >&2; PEER_ARGS=""
  fi
fi
run "ssh ${HOST} 'cd ${PAM_REMOTE_DIR}/core && .venv/bin/python -m pam.conf.deploy_config ${NODE_ID} --tunnel ${TUNNEL} --locale ${PAM_LOCALE}${SHARE_RELAY:+ --share-relay ${SHARE_RELAY}}${EGRESS_ARG}${GW_ARGS} ${PEER_ARGS} --config ${PAM_REMOTE_HOME}/config.toml'"
# 主备层已删除：远端留着的 ha.toml 挪开（回滚到旧版 Core 也不会重新进主备）；以前的公网单元硬锁删掉、恢复开机自启，装巡检（core/scripts/ha_units.sh）
run "ssh ${HOST} 'cd ${PAM_REMOTE_HOME} && { [ ! -f ha.toml ] || mv -f ha.toml ha.toml.disabled; }'"
UNITS_SH="PAM_HOME=${PAM_REMOTE_HOME} PAM_PORT=${PAM_PORT} bash ${PAM_REMOTE_DIR}/core/scripts/ha_units.sh"
run "ssh ${HOST} '${UNITS_SH} unlock \"${HA_WATCHDOG_CHECKS}\"'"
run "rsync -a '${UNIT}' ${HOST}:.config/systemd/user/pam-core.service"
run "ssh ${HOST} 'loginctl enable-linger \${USER} 2>/dev/null || true; systemctl --user daemon-reload && systemctl --user enable pam-core.service && systemctl --user restart pam-core.service'"
# 首次起（迁移、种子）在 2GB 级的库上实测约 30 s：默认最多等 PAM_HEALTH_WAIT_S=300 s，每 2 s 探一次 /v1/health。
# 等得太短的代价是外层 release_now 重试时 restart 把还在启动的进程杀掉、启动期迁移从头再来（0.4.1 daheng 宕机）
HEALTH_TRIES=$(( ${PAM_HEALTH_WAIT_S:-300} / 2 ))
run "ssh ${HOST} 'for i in \$(seq 1 ${HEALTH_TRIES}); do curl -fsS -m 3 --noproxy \"*\" http://127.0.0.1:${PAM_PORT}/v1/health && exit 0; sleep 2; done; systemctl --user is-active pam-core.service; echo \"${PAM_HEALTH_WAIT_S:-300} s 内 /v1/health 没通\" >&2; exit 1'"
# 部署后自检：照 pam-core 服务的 PATH / LD_LIBRARY_PATH 起一次云浏览器（Xvfb 有头 + 截图）和无头 Chromium（缩略图 / 导出 PDF）。
# 只报不拦：失败只影响云浏览器和缩略图，Core 已经起来了，不能因此让发版回滚
run "ssh ${HOST} 'cd ${PAM_REMOTE_DIR}/core && eval \$(systemctl --user show pam-core -p Environment --value | tr \" \" \"\\n\" | grep -E \"^(PATH|LD_LIBRARY_PATH)=\" | sed \"s/^/export /\") && timeout 120 .venv/bin/python scripts/browser_selfcheck.py'" \
  || echo "警告：云浏览器 / 缩略图自检没过（见上面 FAIL 行），Core 已部署；修法见 core/scripts/install_browser_linux.sh"
if [[ "${TUNNEL}" == yes ]]; then QURL="http://127.0.0.1:${QWEN_TUNNEL_PORT}/v1/models"; else QURL="http://127.0.0.1:${QWEN_PORT}/v1/models"; fi
# 只探测不拦：本机 Qwen 可能被外部队列停掉（Familiar 按 providers 自动切备用），这时 curl 返回 000/非零，不能让整次部署失败、发版回滚
run "ssh ${HOST} 'curl -s -m 10 -o /dev/null -w \"模型 ${QURL} HTTP %{http_code}\\n\" --noproxy \"*\" ${QURL}'" || echo "警告：模型 ${QURL} 探测失败（模型被停或在重启），Core 已部署；会按 providers 自动切备用"
# 端到端连通冒烟（ops/smoke_entries.py；PAM_SMOKE=0 跳过）：登录经 ssh 到这台的回环，入口取 /v1/health 的名册；只查这台。
# exit 2 = 一条入口都不通 / 双主 / 登录不了 → 判部署失败；exit 3 = 至少一条通、部分入口或模型不通 → 红字告警不判失败（国内到 CF 偶发超时不挡发版）；其他非零判失败
if [[ "${PAM_SMOKE:-1}" == 1 ]]; then
  printf '+ %s\n' "(cd ${REPO}/core && HA_SERVERS='' uv run python ../ops/smoke_entries.py --host ${HOST})"
  if [[ ${APPLY} -eq 1 ]]; then
    SMOKE_RC=0; (cd "${REPO}/core" && HA_SERVERS="" PAM_PORT="${PAM_PORT}" PAM_REMOTE_HOME="${PAM_REMOTE_HOME}" uv run python ../ops/smoke_entries.py --host "${HOST}") || SMOKE_RC=$?
    if [[ ${SMOKE_RC} -eq 3 ]]; then
      printf '\033[31;1m警告：连通冒烟部分失败（exit 3）：见上方红字，至少一条入口通，Core 已部署\033[0m\n' >&2
    elif [[ ${SMOKE_RC} -ne 0 ]]; then
      printf '\033[31;1m连通冒烟失败（exit %s）：入口全不通 / 双主 / 登录不了，部署判失败\033[0m\n' "${SMOKE_RC}" >&2
      exit "${SMOKE_RC}"
    fi
  fi
fi
echo "# 模型 providers（${NODE_ID}）："
(cd "${REPO}/core" && PYTHONPATH=src python3 -u -m pam.conf.deploy_config "${NODE_ID}" --tunnel "${TUNNEL}" ${PEER_ARGS} 2>&1 | sed 's/^/#   /')
echo "# 默认免登录（[auth] auto_login = true）；要口令就把远端 config.toml 改成 auto_login = false，再设一次口令：ssh ${HOST} 'cd ${PAM_REMOTE_DIR}/core && PAM_HOME=${PAM_REMOTE_HOME} .venv/bin/pam owner set-passphrase'"
if [[ -n "${PAM_EXTRA_HOSTS}" ]]; then echo "# 手机局域网：http://${PAM_EXTRA_HOSTS%%,*}:${PAM_PORT}/  APK：http://${PAM_EXTRA_HOSTS%%,*}:${PAM_PORT}/v1/app/android.apk"; fi
