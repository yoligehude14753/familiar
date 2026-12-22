#!/usr/bin/env bash
# 用途：只升 Core、不推客户端——把工作树里的 core/ + diary/ + web/dist 部署到一台服务器，uv sync 之后重启 pam-core。
#       不构建、不上传任何安装包；不写 ota-manifest.json；不调 ops/publish_public.sh（官网 / 下载页 dl.json 不动）；不打 tag、不 push。
# 为什么这样就是「不推客户端」：core/scripts/deploy_core.sh 里 OTA 那一段（安装包上传 + ota-manifest.json）整段包在
#       `if [[ -n "${PAM_OTA_DIR:-}" ]]` 里面，本脚本把 PAM_OTA_DIR 等 OTA 变量清空并断言「未设置」，那一段一次都不会进；
#       剩下的只有 rsync core/、diary/（web/dist 可关）、uv sync、写单/配置、restart pam-core、health。
#       客户端是否自动升级只看 manifest 里各包的 build 号（web/src/lib/update.ts、macOS UpdatePolicy.swift、Android Updater.kt 都读它）：
#       manifest 没被重写、安装包没被替换 → 线上客户端不会升级；换 web/dist 只让已打开的页面下次重连 reload 前端缓存，不是客户端升级。
#       协议兼容由自检兜底：两边 proto / min_proto 不一致就拦下（旧客户端不会被锁在外面）。
# 用法：ops/deploy_core_only.sh [--core-only] [--no-web] [--force] [--apply] [<ssh 别名>]
#       --core-only  本脚本本身就是这个语义；这个开关只为命令里能直白写出来（等价于不带）
#       --no-web     只换 Core，不动 web/dist（更保守；--apply 时先把 web/dist 挪成 web/dist.hold，跑完自动挪回）
#       --force      远端 proto / min_proto 和本地不一致时仍然部署（默认拦下）
#       --apply      真的部署；不带就是预演，只打印将执行的命令（同 core/scripts/deploy_core.sh）
#       <ssh 别名>   不给就用环境变量 HOST，再没有就取组配置 HA_SERVERS 的第一台（同 ops/deploy_group.sh）
# 前置自检（任何一项不过就退出，一条远端命令都不发）：工作树干净 / deploy_core.sh 的 OTA 段仍受 PAM_OTA_DIR 门控 /
#       本进程没有残留 OTA 变量 / web/dist 存在且 version.json 的 sha == 当前 HEAD / 远端 proto·min_proto == 本地。
# 它和正式发版（ops/release_ota.sh）的区别、什么时候用、怎么回滚：ops/RELEASE_HOWTO.md「只升 Core（不推客户端）」。
set -euo pipefail
# REPO 默认是本脚本所在的树；回滚时用 REPO=<旧提交的干净工作树> 指过去，部署的就是那棵树的内容（连同它自己的 deploy_core.sh）
REPO="${REPO:-$(cd "$(dirname "$0")/.." && pwd)}"
export REPO

usage() { sed -n '/^# 用法：/,/^# 前置自检/p' "$0" | sed 's/^# \{0,1\}//'; }

HOST_ARG=""; NO_WEB=0; FORCE=0; APPLY=0; MOVED_DIST=0
for a in "$@"; do
  case "$a" in
    --core-only) ;;   # 本脚本的默认语义，接受这个开关只是为了让调用处能直白写出「只升 Core」
    --no-web) NO_WEB=1 ;;
    --force) FORCE=1 ;;
    --apply) APPLY=1 ;;
    -h|--help) usage; exit 0 ;;
    --*) echo "不认识的参数：${a}（用法见 $0 --help）" >&2; exit 2 ;;
    [A-Z_]*=*)   # 顺手支持 `ops/deploy_core_only.sh HOST=daheng` 这种写法（等价于写在命令前面）
      export "$a"; echo "# 环境：$a" ;;
    *)
      [[ -z "${HOST_ARG}" ]] || { echo "只接受一个 ssh 别名（已经给了 ${HOST_ARG}，又收到 ${a}）" >&2; exit 2; }
      HOST_ARG="$a" ;;
  esac
done

# ── 第一件事：把 OTA 变量从环境里清掉。发版机上这些变量常年 export 着（上一次 release_ota.sh 的残留），
#    不清就等于「顺手把安装包推上去」——这正是本脚本要排除的那件事。
OTA_VARS=(PAM_OTA_DIR PAM_OTA_MANIFEST PAM_WIN_REMOTE PAM_ANDROID_REMOTE PAM_OTA_NOTES)
unset -v "${OTA_VARS[@]}" 2>/dev/null || true

APPLY_ARGS=(); [[ ${APPLY} -eq 1 ]] && APPLY_ARGS=(--apply)
# shellcheck disable=SC1091
source "${REPO}/ops/ha_env.sh" ${APPLY_ARGS[@]+"${APPLY_ARGS[@]}"}

ok()  { printf '#   ✓ %s\n' "$*"; }
warn(){ printf '#   ! %s\n' "$*" >&2; }
die() { printf '#   ✗ %s\n' "$*" >&2; printf '# 自检没过，什么都没动（远端一条命令都没发）。\n' >&2; exit 1; }

HOST="${HOST_ARG:-${HOST:-${HA_FIRST_HOST:-}}}"
[[ -n "${HOST}" ]] || { echo "没有目标机：ops/deploy_core_only.sh <ssh 别名>，或在 ops/secrets/ha_group.env 写 HA_SERVERS" >&2; exit 2; }
NODE_ID="${PAM_NODE_ID:-$(node_of_host "${HOST}")}"
FULL_SHA="$(git -C "${REPO}" rev-parse HEAD)"
HEAD_SHA="$(git -C "${REPO}" rev-parse --short=8 HEAD)"
DEPLOY="core/scripts/deploy_core.sh"
MODE_DESC="预演（只打印，不执行）"; [[ ${APPLY} -eq 1 ]] && MODE_DESC="执行（--apply）"

cat <<EOF
# 只升 Core（不推客户端）→ ${HOST}（node ${NODE_ID}）· ${MODE_DESC}
# HEAD ${HEAD_SHA} · 代码树 ${REPO}
# 部署目录 ${PAM_REMOTE_DIR} · 数据目录 ${PAM_REMOTE_HOME} · 端口 ${PAM_PORT}
# 写进 core/BUILD_INFO.json 的版本号：${PAM_DISPLAY_VERSION:-$(tr -d '[:space:]' < "${REPO}/VERSION")}（不设 PAM_DISPLAY_VERSION 就取仓库 VERSION）
# 前端产物：$([[ ${NO_WEB} -eq 1 ]] && echo '不换（--no-web）' || echo "${REPO}/web/dist → ${PAM_REMOTE_DIR}/web/dist")
EOF

echo "# ── 前置自检 ──"

# 1) 工作树必须干净：线上跑的必须是某个提交的内容，脏树会让「线上是什么」变成没人能复现的东西。
DIRTY="$(git -C "${REPO}" status --porcelain)"
if [[ -n "${DIRTY}" ]]; then
  printf '%s\n' "${DIRTY}" | sed 's/^/#     /' >&2
  die "工作树不干净（上面这些改动没提交）。先提交或 stash，再只升 Core"
fi
ok "工作树干净（git status --porcelain 为空，${FULL_SHA:0:8}）"

# 2) 结构性不变量：deploy_core.sh 的 OTA 段必须仍然受 PAM_OTA_DIR 门控。
#    本脚本「不推 OTA」全部建立在这一点上；哪天 deploy_core.sh 去掉这个 if，这里必须先炸，而不是静静地把包推上去。
grep -qF 'if [[ -n "${PAM_OTA_DIR:-}" ]]' "${REPO}/${DEPLOY}" \
  || die "${DEPLOY} 里找不到 \`if [[ -n \"\${PAM_OTA_DIR:-}\" ]]\` 这个 OTA 门控：OTA 段可能已改成无条件执行，本脚本「不推 OTA」的前提没了，先查清再部署"
ok "${DEPLOY} 的 OTA 段仍受 PAM_OTA_DIR 门控（安装包 + ota-manifest.json 都在里面）"

# 3) 环境里不许有残留的 OTA 变量（清完之后再断言一次，防止 ha_env / 组配置又把它们带回来）。
LEFTOVER=""
for v in "${OTA_VARS[@]}"; do [[ -z "${!v+x}" ]] || LEFTOVER+="${v}=${!v} "; done
[[ -z "${LEFTOVER}" ]] || die "环境里还有 OTA 变量（${LEFTOVER}）：只升 Core 不碰 OTA，这些必须为空"
ok "PAM_OTA_DIR / PAM_OTA_MANIFEST / PAM_WIN_REMOTE / PAM_ANDROID_REMOTE / PAM_OTA_NOTES 全部未设置"

# 4) web/dist 必须是当前 HEAD 构建出来的产物：拿旧 dist 部署 = 前端回退到上一版代码，而且没人看得出来。
if [[ ${NO_WEB} -eq 1 ]]; then
  ok "web/dist 不参与本次部署（--no-web），不查产物"
else
  DIST="${REPO}/web/dist"
  [[ -f "${DIST}/index.html" ]] || die "web/dist/index.html 不存在：先 cd web && npm run build:zh（别拿旧/空 dist 上线；只想换 Core 就加 --no-web）"
  [[ -f "${DIST}/version.json" ]] || die "web/dist/version.json 不存在（vite 的 pam-version 插件没跑？重新 cd web && npm run build:zh）"
  DIST_SHA="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("sha", ""))' "${DIST}/version.json" 2>/dev/null || true)"
  DIST_VER="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("version", ""))' "${DIST}/version.json" 2>/dev/null || true)"
  # vite 里写的是 git rev-parse --short=8 HEAD；短 sha 遇到碰撞会更长，所以按「是 HEAD 的前缀且至少 7 位」判
  [[ -n "${DIST_SHA}" && ${#DIST_SHA} -ge 7 && "${FULL_SHA}" == "${DIST_SHA}"* ]] \
    || die "web/dist 是 sha=${DIST_SHA:-读不出} 的产物，当前 HEAD 是 ${HEAD_SHA}：cd web && npm run build:zh 重新构建（或 --no-web 只换 Core）"
  ok "web/dist 存在且是当前 HEAD 的产物（version.json sha=${DIST_SHA} version=${DIST_VER}）"
fi

# 5) 远端 proto / min_proto 与本地一致：换 Core 不换客户端，旧客户端必须还能连得上。
LOCAL_PROTO=""; LOCAL_MIN_PROTO=""
read -r LOCAL_PROTO LOCAL_MIN_PROTO < <(python3 - "${REPO}/core/src/pam/entry/gateway_conn.py" <<'PY'
import re, sys
src = open(sys.argv[1], encoding="utf-8").read()
def val(name):
    m = re.search(rf"^{name} = (\d+)", src, re.M)
    return m.group(1) if m else ""
print(val("PROTO"), val("MIN_CLIENT_PROTO"))
PY
)
[[ -n "${LOCAL_PROTO}" && -n "${LOCAL_MIN_PROTO}" ]] \
  || die "读不出本地 proto / min_proto（core/src/pam/entry/gateway_conn.py 的 PROTO / MIN_CLIENT_PROTO 行改了写法？）"
HEALTH_URL="http://127.0.0.1:${PAM_PORT}/v1/health"
PROBE="$(ssh -o BatchMode=yes -o ConnectTimeout=8 "${HOST}" "curl -fsS -m 8 --noproxy '*' ${HEALTH_URL}" 2>/dev/null || true)"
REMOTE_PROTO=""; REMOTE_MIN_PROTO=""
if [[ -n "${PROBE}" ]]; then
  read -r REMOTE_PROTO REMOTE_MIN_PROTO < <(printf '%s' "${PROBE}" | python3 -c 'import json, sys
d = json.load(sys.stdin); print(d.get("proto", ""), d.get("min_proto", ""))' 2>/dev/null || true)
fi
if [[ -z "${REMOTE_PROTO}" || -z "${REMOTE_MIN_PROTO}" ]]; then
  if [[ ${APPLY} -eq 1 ]]; then
    die "读不出 ${HOST} 的 ${HEALTH_URL}（ssh 不通 / pam-core 没起 / 端口不对）：换 Core 前必须核对协议版本，先查清（只想看命令就先去 --apply 再跑）"
  fi
  warn "读不出 ${HOST} 的 ${HEALTH_URL}：预演按「未核对」继续；--apply 时会在这里拦下"
elif [[ "${REMOTE_PROTO}" != "${LOCAL_PROTO}" || "${REMOTE_MIN_PROTO}" != "${LOCAL_MIN_PROTO}" ]]; then
  printf '#     %-14s %-10s %s\n#     %-14s %-10s %s\n' \
    '本地' "proto ${LOCAL_PROTO}" "min_proto ${LOCAL_MIN_PROTO}" \
    "${HOST}" "proto ${REMOTE_PROTO}" "min_proto ${REMOTE_MIN_PROTO}" >&2
  if [[ ${APPLY} -eq 1 && ${FORCE} -eq 0 ]]; then
    die "协议不兼容：本地 proto/min_proto = ${LOCAL_PROTO}/${LOCAL_MIN_PROTO}，${HOST} 是 ${REMOTE_PROTO}/${REMOTE_MIN_PROTO}。确认过旧客户端不会被锁在外面，再加 --force"
  fi
  warn "协议不一致（本地 ${LOCAL_PROTO}/${LOCAL_MIN_PROTO} vs ${HOST} ${REMOTE_PROTO}/${REMOTE_MIN_PROTO}）：$([[ ${FORCE} -eq 1 ]] && echo '已给 --force，继续' || echo '--apply 时必须 --force 才放行')"
else
  ok "协议一致：本地与 ${HOST} 都是 proto ${LOCAL_PROTO} / min_proto ${LOCAL_MIN_PROTO}（旧客户端连得上）"
fi

cat <<EOF
# ── 本次不会做的事（下面打印的命令里一条都不该出现）──
#   ✗ 不上传安装包：不往 ${PAM_REMOTE_HOME}/dist 传 *.apk / *.zip / *.exe，也不会有 *.uploading 临时文件
#   ✗ 不写 ${PAM_REMOTE_HOME}/dist/ota-manifest.json
#   ✗ 不调 ops/publish_public.sh（官网 / 下载页 dl.json 不动）
#   ✗ 不打 tag、不 push、不改 VERSION / .release_seq / CHANGELOG
#   ✗ 不改客户端 build 号：线上客户端不会自动升级（已打开的页面只在重连时 reload 前端缓存）
EOF

# --no-web：deploy_core.sh 里 web/dist 的 rsync 是无条件的（只看目录在不在），要「只换 Core」就把目录挪开一会儿。
# 挪动在本机、可逆，trap 保证跑完（含失败/中断）一定挪回。
restore_dist() {
  [[ ${MOVED_DIST} -eq 1 ]] || return 0
  mv "${REPO}/web/dist.hold" "${REPO}/web/dist" && echo "# web/dist 已挪回（${REPO}/web/dist）"
  MOVED_DIST=0
}
trap restore_dist EXIT INT TERM
if [[ ${NO_WEB} -eq 1 ]]; then
  [[ -d "${REPO}/web/dist" ]] || die "--no-web：${REPO}/web/dist 本来就不在，没什么可挪（去掉 --no-web 或先构建）"
  [[ ! -e "${REPO}/web/dist.hold" ]] || die "${REPO}/web/dist.hold 已存在（上一次没挪回？先人工确认再删）"
  mv "${REPO}/web/dist" "${REPO}/web/dist.hold"
  MOVED_DIST=1
  ok "web/dist 已临时挪到 web/dist.hold：${DEPLOY} 看不到前端产物，不会 rsync web/dist"
fi

echo "# ── 开始 ──"
echo "#   ${DEPLOY} ${HOST}${APPLY_ARGS[*]:+ ${APPLY_ARGS[*]}}"
echo "#   OTA 段：PAM_OTA_DIR 未设置 → deploy_core.sh 的 \`if [[ -n \"\${PAM_OTA_DIR:-}\" ]]\` 整段跳过"
# 真正执行的那一行：OTA 变量此刻「未设置」，deploy_core.sh 的 OTA if 块整段跳过。
# 不用 exec：--no-web 挪开的 web/dist 要靠 trap / 这里的 restore 挪回来，exec 会把 EXIT trap 一起换掉。
RC=0
env -u PAM_OTA_DIR -u PAM_OTA_MANIFEST -u PAM_WIN_REMOTE -u PAM_ANDROID_REMOTE -u PAM_OTA_NOTES \
  HOST="${HOST}" PAM_NODE_ID="${NODE_ID}" \
  "${REPO}/${DEPLOY}" "${HOST}" ${APPLY_ARGS[@]+"${APPLY_ARGS[@]}"} || RC=$?
restore_dist
trap - EXIT INT TERM
if [[ ${APPLY} -eq 0 ]]; then
  echo "# ── 预演结束：上面就是 --apply 会执行的全部命令（没有一条碰 OTA）──"
fi
exit "${RC}"
