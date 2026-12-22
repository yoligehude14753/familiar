#!/usr/bin/env bash
# 干什么：官方站点上的灵感目录 ${PAM_SITE_URL}/v1/app/inspiration/（新装用户联网同步的来源，docs/design/inspiration-site-deploy.md）：生成、核对、部署。
#   站点是 Cloudflare Worker familiar-site 的静态资源（site/public），先找静态文件、找不到才转回 Core：所以把目录放进 site/public/v1/app/inspiration/ 就会被边缘直接给出，
#   不改 worker.js / wrangler.jsonc / DNS / relay，也不碰 Core。目录是生成物（约 225 MB），不入库（.gitignore）；站点是整体替换式发布，
#   所以 ops/publish_public.sh 每次部署站点前都会调 build 把它放回去（site/inspiration-site.enabled 存在，或 PAM_INSPIRATION_SITE=1；=0 强制不放），否则下一次发版会把线上的灵感目录抹掉。
# 怎么跑：
#   ops/inspiration_site.sh build [--out DIR]            生成到 site/public/v1/app/inspiration（默认），先脱敏（工作机路径、内部主机名 / 内网地址、账户名、个人邮箱换成通用占位），再扫输出；有任何命中 → 失败
#   ops/inspiration_site.sh verify [--base URL] [--full|--sample N]   先做公开内容零命中检查（ops/inspiration_public_scan.py：安装包自带目录、本机已生成的站点目录、线上下载的 index 和每个包；
#        疑似密钥 / 绝对路径 / 内部主机名和 IP / 个人信息，有一处命中就失败、后面的核对不再跑），再核对线上（默认 ${PAM_SITE_URL}/v1/app/inspiration；抽样 12 个文件，--full 全下）
#   ops/inspiration_site.sh scan [--live URL] [--dir DIR]   只做公开内容零命中扫描（不核对线上缓存头等）
#   ops/inspiration_site.sh cn [--hosts "<构建主机> sunny"] [--full|--sample N]   在国内机器上核对（默认用主机 profile 的 PAM_BUILD_HOST，走 python3；sunny 是 Windows 走 py -3），报下载耗时和吞吐
#   ops/inspiration_site.sh deploy --base-ref REF [--apply]   部署前检查 + 生成 + 部署：
#        检查 site/ 相对 REF（已发版的提交 / tag）只多了允许的文件（_headers、inspiration-site.enabled），别的有差就拒绝——这样这次部署只改了站点的灵感静态内容；
#        默认只检查和生成、打印将做的事；--apply 才调 ops/publish_public.sh --site-only，之后 verify + cn。发版在跑时拒绝（本机有 release_now.sh / release_ota.sh）。
#   ops/inspiration_site.sh rollback                      打印回滚办法（不执行）
# 需要：python 带 pam 依赖（PAM_PY > core/.venv > 主工作区 core/.venv > uv run --project core）、git、curl；deploy 另需 wrangler 部署所需的 CLOUDFLARE_API_TOKEN（publish_public.sh 自己找 ops/secrets/cf_api_token）。
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
SITE="${REPO}/site"
DEST="${SITE}/public/v1/app/inspiration"
# shellcheck source=lib/build_env.sh
source "${REPO}/ops/lib/build_env.sh"
# 主机 profile（PAM_BUILD_HOST / PAM_REMOTE_*）：不装它的 ERR trap、不覆盖本脚本的 PATH，本脚本自己管 PATH 与 set -e。
# 降级：单文件拷走时旁边没有 release_env.sh，cn 子命令退回迁移前的主机别名（legacy-default）。
if [[ -f "${REPO}/ops/release/tools/release_env.sh" ]]; then
  PAM_ENV_PROFILE_ONLY=1 source "${REPO}/ops/release/tools/release_env.sh"
fi

core_python() {
  local p
  for p in "${PAM_PY:-}" "${REPO}/core/.venv/bin/python" "${HOME}/Documents/personal-ai-muse/core/.venv/bin/python"; do
    [[ -n "${p}" && -x "${p}" ]] && { printf '%s' "${p}"; return 0; }
  done
  command -v uv >/dev/null 2>&1 && { printf 'uv run --project %s python' "${REPO}/core"; return 0; }
  echo "找不到带 pam 依赖的 python（设 PAM_PY=/path/to/python，或在 core/ 下 uv sync）" >&2
  return 1
}

site_base() { printf '%s/v1/app/inspiration' "$(familiar_build_get PAM_SITE_URL | sed 's:/*$::')"; }

cmd_build() {
  local out="${DEST}" py
  while [[ $# -gt 0 ]]; do case "$1" in --out) out="$2"; shift 2 ;; *) echo "未知参数 $1" >&2; exit 2 ;; esac; done
  py="$(core_python)"
  [[ -d "${REPO}/core/catalog/inspiration" ]] || { echo "没有 core/catalog/inspiration（内置灵感目录）：这份代码里生成不了站点目录" >&2; exit 2; }
  mkdir -p "${REPO}/build"
  # shellcheck disable=SC2086
  (cd "${REPO}/core" && ${py} scripts/build_inspiration_seed.py --site --out "${out}" --report "${REPO}/build/inspiration-site-report.json") || { echo "✗ 灵感站点生成失败" >&2; return 2; }
  python3 - "${REPO}/build/inspiration-site-report.json" "${out}" <<'EOF'
import json, sys
r = json.load(open(sys.argv[1]))
s = r["scan"]
print(f"# 灵感站点 → {sys.argv[2]}：{r['entries']} 条目，{r['files']} 个文件，{r['bytes'] / 1e6:.1f} MB")
z = r["sanitized"]
print(f"# 脱敏：{z['packages_touched']} 个包里改了 {z['files_changed']} 个文本文件（记着的文件哈希同步改了 {z['files_rehashed']} 个）；媒体和二进制没动")
print(f"# 输出扫描（密钥 / 绝对路径 / 内部主机名和 IP / 个人信息）：{'零命中' if s['ok'] else '命中 ' + str(s['hits'])}（报告 build/inspiration-site-report.json）")
EOF
}

cmd_scan() {  # 公开内容零命中：自带目录 + 本机已生成的站点目录（有就扫）+ 线上（--live BASE 才扫）
  local args=(--dir "${REPO}/core/src/pam/data/inspiration-seed") live=""
  while [[ $# -gt 0 ]]; do case "$1" in --live) live="$2"; shift 2 ;; --dir) args+=(--dir "$2"); shift 2 ;; *) echo "未知参数 $1" >&2; exit 2 ;; esac; done
  [[ -f "${DEST}/index.json" ]] && args+=(--dir "${DEST}")
  [[ -n "${live}" ]] && args+=(--live "${live}")
  python3 "${REPO}/ops/inspiration_public_scan.py" "${args[@]}"
}

cmd_verify() {
  local base="" extra=()
  while [[ $# -gt 0 ]]; do case "$1" in --base) base="$2"; shift 2 ;; --full) extra+=(--full); shift ;; --sample) extra+=(--sample "$2"); shift 2 ;; *) echo "未知参数 $1" >&2; exit 2 ;; esac; done
  base="${base:-$(site_base)}"
  # 零命中是硬条件：任何一处命中就失败，不继续核对（线上已有内容时这是「需要立刻撤」的信号，见 rollback）
  local rc=0; cmd_scan --live "${base}" || rc=$?
  [[ ${rc} == 0 ]] || { echo "✗ 公开内容扫描不通过（退出码 ${rc}：1 = 有命中，2 = 取不到 / 用法，可重跑 verify）" >&2; return 1; }
  python3 "${REPO}/ops/inspiration_site_check.py" --base "${base}" ${extra[@]+"${extra[@]}"}
}

cmd_cn() {
  local base hosts="${PAM_CN_HOSTS:-${PAM_BUILD_HOST:-daheng} sunny}" extra=() rc=0 h   # 尾值 legacy-default：迁移前默认 daheng（ssh 别名）
  base="$(site_base)"
  while [[ $# -gt 0 ]]; do case "$1" in --hosts) hosts="$2"; shift 2 ;; --base) base="$2"; shift 2 ;; --full) extra+=(--full); shift ;; --sample) extra+=(--sample "$2"); shift 2 ;; *) echo "未知参数 $1" >&2; exit 2 ;; esac; done
  for h in ${hosts}; do
    echo "== ${h}"
    if [[ "${h}" == sunny* ]]; then  # Windows：py -3，stdin 读脚本
      ssh -o BatchMode=yes -o ConnectTimeout=20 "${h}" "py -3 - --base ${base} ${extra[*]+${extra[*]}}" < "${REPO}/ops/inspiration_site_check.py" 2>&1 | grep -v "post-quantum\|store now\|openssh.com\|^$" || rc=1
    else
      ssh -o BatchMode=yes -o ConnectTimeout=20 "${h}" "python3 - --base ${base} ${extra[*]+${extra[*]}}" < "${REPO}/ops/inspiration_site_check.py" 2>&1 | grep -v "post-quantum\|store now\|openssh.com" || rc=1
    fi
  done
  return "${rc}"
}

release_running() { pgrep -fl 'release_now\.sh|release_ota\.sh|release_daheng_build\.sh' | grep -v 'inspiration_site' || true; }

cmd_deploy() {
  local ref="" apply=0
  while [[ $# -gt 0 ]]; do case "$1" in --base-ref) ref="$2"; shift 2 ;; --apply) apply=1; shift ;; *) echo "未知参数 $1" >&2; exit 2 ;; esac; done
  [[ -n "${ref}" ]] || { echo "要给 --base-ref <已发版的提交或 tag>：用它核对「这次部署站点相对已发版的只多了灵感静态内容」" >&2; exit 2; }
  git -C "${REPO}" rev-parse --verify -q "${ref}^{commit}" >/dev/null || { echo "找不到 ${ref}" >&2; exit 2; }
  local drift; drift="$(git -C "${REPO}" diff --name-only "${ref}" -- site/ ':!site/public/_headers' ':!site/inspiration-site.enabled' ':!site/public/v1/app/inspiration' ':!site/public/_site/dl.json')"
  if [[ -n "${drift}" ]]; then
    echo "✗ site/ 相对 ${ref} 还有别的改动，部署会把它们一起发上去（只想改灵感静态内容）：" >&2; echo "${drift}" | sed 's/^/    /' >&2; exit 2
  fi
  echo "# site/ 相对 ${ref} 只多了允许的文件（_headers、inspiration-site.enabled）；worker.js / wrangler.jsonc 没动"
  local busy; busy="$(release_running)"
  if [[ -n "${busy}" ]]; then
    [[ ${apply} == 1 ]] && { echo "✗ 本机有发版在跑，不部署（等发完）：" >&2; echo "${busy}" | sed 's/^/    /' >&2; exit 4; }
    echo "# （dry-run；注意：本机有发版在跑，--apply 会被拒绝）"
  fi
  cmd_build
  cmd_scan || { echo "✗ 公开内容扫描没有零命中：不部署" >&2; exit 5; }  # 脱敏后的生成物 + 自带目录都要零命中才往下走
  if [[ -z "${busy}" ]]; then  # 不存在的静态文件会被 Worker 转给 Core 回 404，发版期间不碰线上，所以只在没有发版时探
    local before; before="$(curl -s -o /dev/null -m 30 -w '%{http_code}' "$(site_base)/index.json" 2>/dev/null || true)"
    echo "# 部署前线上 $(site_base)/index.json → HTTP ${before:-?}（200 = 已经部署过；其它 = 还没有）"
  fi
  if [[ ${apply} != 1 ]]; then
    echo "# 将执行：PAM_INSPIRATION_SITE=1 ${REPO}/ops/publish_public.sh --site-only，然后 verify + cn。加 --apply 才部署。"
    return 0
  fi
  PAM_INSPIRATION_SITE=1 "${REPO}/ops/publish_public.sh" --site-only
  cmd_verify
  cmd_cn || echo "警告：国内机器核对有失败，见上；不回滚，先看是线路问题还是内容问题" >&2
}

cmd_rollback() {
  cat <<EOF
回滚（按快慢）：
 1) 立即撤掉灵感内容、站点其它部分不变：删掉 site/inspiration-site.enabled（或设 PAM_INSPIRATION_SITE=0），rm -rf ${DEST}，再跑 ${REPO}/ops/publish_public.sh --site-only。
    线上 /v1/app/inspiration/ 回到「静态文件没有 → Worker 转 Core → Core 404」（和部署前一样），已装用户继续用自带目录和本地缓存。
 2) 退回上一个 Worker 版本（连同站点其它内容一起退）：cd ${SITE} && npx wrangler@4 deployments list，再 npx wrangler@4 rollback <上一个 version-id>。
 用户端不需要动：Core 同步失败 / 站点没有 index 都会继续用缓存和自带目录，不会变成空目录。
EOF
}

case "${1:-}" in
  build) shift; cmd_build "$@" ;;
  scan) shift; cmd_scan "$@" ;;
  verify) shift; cmd_verify "$@" ;;
  cn) shift; cmd_cn "$@" ;;
  deploy) shift; cmd_deploy "$@" ;;
  rollback) cmd_rollback ;;
  *) sed -n '2,20p' "$0"; exit 2 ;;
esac
