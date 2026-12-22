#!/usr/bin/env bash
# 干什么：把「线上当前版本」的安装包直接放进国内镜像机的静态目录（/var/lib/familiar-dl/static/v1/app/i/<sha16>/<file>），
#         国内用户第一个下载就命中本地文件，不再靠 daheng→阿里云那条只有十几 KB/s 的隧道回源（= 消除每次发版的「冷缓存窗口」）。
#         每次发版上线（manifest 换成新版本）后立即执行；可重复跑（幂等：镜像上已有且 sha256 对的包直接跳过）。
# 流程：① 读 daheng ~/.pam/dist/ota-manifest.json（线上真相）；② 找源：本机已有的发版产物（build/ota、CN_PUSH_LOCAL_SRC）→ 从 daheng ~/.pam/dist rsync 拉到本机缓存；
#         ③ 核对 sha256 = manifest；④ rsync --partial --bwlimit 传到镜像机临时名，镜像机上再核字节数和 sha256，再 mv 成正式名；
#         ⑤ 用 curl 验证国内三个地址（android-cn / macos-zh / windows-zh）：Range 返回 206 且总长 = manifest size。
#         实际同步由 ops/cn_dl_sync.py 做（zh+en 六个包；core-src 不是用户下载，不进镜像）；本脚本只负责取 manifest、选源、限速和验收。
# 怎么跑：bash ops/cn_mirror_push.sh [--expect-version 0.4.0.3] [--dry-run] [--verify-only] [--manifest FILE] [--keep N]
#         --verify-only     不同步，只做第 ⑤ 步地址验收
#         --expect-version  manifest 版本号不以它开头就退出 3（发版脚本里防止对着旧 manifest 推）
#         环境变量：CN_PUSH_DAHENG（发版主机 ssh 别名，默认 daheng）、CN_PUSH_DIST（其上 dist 目录，默认 .pam/dist）、CN_PUSH_LOCAL_SRC（本机额外源目录，冒号分隔）、
#                   CN_PUSH_BWLIMIT（上传 KB/s，默认 3000）、CN_PUSH_PULL_BWLIMIT（从 daheng 拉的 KB/s，默认不限）；镜像机连接用组配置 HA_CN_HOST / HA_CN_KEY / HA_CN_USER（同 public_cn_dl.sh）。
# 退出码：0 全部就位且三个地址验证通过；1 有包没放成功或验证失败；2 manifest 读不了；3 版本不符。不打印任何凭证。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "${HERE}/ha_env.sh"

EXPECT=""; DRY=0; VERIFY_ONLY=0; MANIFEST=""; KEEP=3
while [[ $# -gt 0 ]]; do
  case "$1" in
    --expect-version) EXPECT="${2:?--expect-version 要带版本号}"; shift 2 ;;
    --manifest) MANIFEST="${2:?--manifest 要带文件}"; shift 2 ;;
    --keep) KEEP="${2:?}"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    --verify-only) VERIFY_ONLY=1; shift ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "未知参数 $1" >&2; exit 2 ;;
  esac
done

DAHENG="${CN_PUSH_DAHENG:-daheng}"; DIST="${CN_PUSH_DIST:-.pam/dist}"
CN="${HA_CN_HOST:?组配置里没有 HA_CN_HOST}"; CN_KEY="${HA_CN_KEY:?组配置里没有 HA_CN_KEY}"; CN_KEY="${CN_KEY/#\~/$HOME}"; CN_USER="${HA_CN_USER:-root}"
DL_PORT="${HA_CN_DL_PORT:-28811}"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/cn-mirror-push.XXXXXX")"; trap 'rm -rf "$TMP"' EXIT

if [[ -z "${MANIFEST}" ]]; then
  MANIFEST="${TMP}/ota-manifest.json"
  ssh -o BatchMode=yes -o ConnectTimeout=15 "${DAHENG}" "cat ~/${DIST}/ota-manifest.json" > "${MANIFEST}" 2>"${TMP}/err" || { echo "读不到 ${DAHENG}:~/${DIST}/ota-manifest.json：$(head -c 200 "${TMP}/err")" >&2; exit 2; }
fi
python3 - "${MANIFEST}" <<'PY' || exit 2
import json, sys
m = json.load(open(sys.argv[1]))
ks = [k for k in ("android-cn","android-global","macos-zh","macos-en","windows-zh","windows-en") if k in m]
print("manifest：" + "，".join(f"{k} {m[k].get('version')}" for k in ks)); sys.exit(0 if len(ks) == 6 else 2)
PY
VER="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["android-cn"]["version"])' "${MANIFEST}")"
if [[ -n "${EXPECT}" && "${VER}" != "${EXPECT}"* ]]; then echo "manifest 版本是 ${VER}，不是期望的 ${EXPECT}，不推" >&2; exit 3; fi

SRC_ARGS=()
# 本机已有产物优先（cn_dl_sync.py 按 sha256+字节数核对，对得上就直接用，不再从 daheng 拉——daheng→本机常只有 ~100KB/s）：
# 本仓库 build/ota，以及发版 worktree（pam-wt-release-*）的 build/ota、build/ota-send
for d in "${REPO}/build/ota" "${HOME}"/Documents/pam-wt-release-*/build/ota "${HOME}"/Documents/pam-wt-release-*/build/ota-send; do
  [[ -d "$d" ]] && SRC_ARGS+=(--src "$d")
done
IFS=: read -r -a extra <<< "${CN_PUSH_LOCAL_SRC:-}"; for d in "${extra[@]+"${extra[@]}"}"; do [[ -n "$d" && -d "$d" ]] && SRC_ARGS+=(--src "$d"); done
SRC_ARGS+=(--rsync-src "${DAHENG}:${DIST}")
[[ ${DRY} == 1 ]] && SRC_ARGS+=(--dry-run)

if [[ ${VERIFY_ONLY} == 0 ]]; then
echo "→ 同步 ${VER} 到 ${CN}:/var/lib/familiar-dl/static（上传限速 ${CN_PUSH_BWLIMIT:-3000} KB/s）"
rc=0
CN_DL_SYNC_BWLIMIT="${CN_PUSH_BWLIMIT:-3000}" CN_DL_SYNC_PULL_BWLIMIT="${CN_PUSH_PULL_BWLIMIT:-}" \
HA_CN_HOST="${CN}" HA_CN_KEY="${CN_KEY}" HA_CN_USER="${CN_USER}" \
  python3 "${HERE}/cn_dl_sync.py" "${MANIFEST}" "${SRC_ARGS[@]}" --keep "${KEEP}" || rc=$?
[[ ${rc} == 0 ]] || { echo "FAIL：同步没全部成功（rc=${rc}）" >&2; exit 1; }
[[ ${DRY} == 1 ]] && { echo "dry-run 结束，未验证地址"; exit 0; }
fi

echo "→ 验证国内三个下载地址"
bad=0
for k in android-cn macos-zh windows-zh; do
  read -r url size < <(python3 - "${MANIFEST}" "$k" "http://${CN}:${DL_PORT}" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))[sys.argv[2]]
print(m.get("mirror") or f"{sys.argv[3]}/v1/app/i/{m['sha256'][:16]}/{m['file']}", m["size"])
PY
)
  hdr="$(curl -s -m 30 -r 0-0 -o /dev/null -D - "$url" | tr -d '\r')"
  code="$(head -1 <<<"$hdr" | awk '{print $2}')"; total="$(grep -i '^content-range:' <<<"$hdr" | sed 's#.*/##')"
  if [[ "$code" == 206 && "$total" == "$size" ]]; then echo "  ok   ${k}  206 总长 ${total}  ${url}"; else echo "  FAIL ${k}  HTTP ${code:-无响应} 总长 ${total:-?}（期望 ${size}）${url}" >&2; bad=1; fi
done
[[ ${bad} == 0 ]] || exit 1
echo "完成：${VER} 已在国内镜像静态目录，三个地址验证通过"
