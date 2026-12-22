#!/usr/bin/env bash
# 构建脚本共用：打包时的地址与口令（配置表 docs/config-table.md）从「构建配置文件」取，没写的变量用配置表默认值，没有别的来源。
# 构建配置文件 = .env 格式，和安装后的 <数据目录>/familiar.env 同一种写法；找法：FAMILIAR_ENV_FILE（指定路径）> $FAMILIAR_OVERLAY_DIR/secrets/familiar.env（私有覆盖层）> open 档另找 ops/secrets/familiar.env 与主工作区那份（日常线）> profiles/out/<档>.env（档由 FAMILIAR_PROFILE 指定，默认 open，由 profiles/compile.py 生成）；都没有就全用默认值。
# 官方发布：口令与官方地址只在私有覆盖层里（不入上游）；别人自建只写自己的地址。
# 用法：source scripts/lib/build_env.sh 之后——
#   familiar_build_env_file        打印构建配置文件路径（没有 = 空串）
#   familiar_build_get NAME        打印 NAME 现在的值（文件里写了就用，没写用默认值，校验按配置表）
#   familiar_build_default_env     打印安装包里的默认 familiar.env 内容（文件里写了的取消注释，其余是注释的默认值）
_FAMILIAR_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

familiar_build_env_file() {
  local f
  case "${FAMILIAR_PROFILE:-open}" in
    official-cn|official-global)
      f="${_FAMILIAR_REPO}/profiles/out/${FAMILIAR_PROFILE}.env"
      [[ -f "$f" ]] || { echo "缺少已编译的官方配置 ${FAMILIAR_PROFILE}" >&2; return 1; }
      printf '%s' "$f"; return 0 ;;
  esac
  local daily_repo_secrets="" daily_main_secrets=()
  if [[ "${FAMILIAR_PROFILE:-open}" == open ]]; then
    daily_repo_secrets="${_FAMILIAR_REPO}/ops/secrets/familiar.env"
    # 主工作区那份（worktree 里没有时回退）：仓库目录改名 Familiar147 前后的两个路径都认，新的在前（见 ops/RELEASE_HOWTO.md「仓库 / 目录改名同步清单」）
    if [[ -n "${HOME:-}" ]]; then
      daily_main_secrets=("${HOME}/Documents/Familiar147/ops/secrets/familiar.env" "${HOME}/Documents/personal-ai-muse/ops/secrets/familiar.env")
    fi
  fi
  for f in "${FAMILIAR_ENV_FILE:-}" "${FAMILIAR_OVERLAY_DIR:+${FAMILIAR_OVERLAY_DIR}/secrets/familiar.env}" "${daily_repo_secrets}" ${daily_main_secrets[@]+"${daily_main_secrets[@]}"} "${_FAMILIAR_REPO}/profiles/out/${FAMILIAR_PROFILE:-open}.env"; do
    [[ -n "${f}" && -f "${f}" ]] && { printf '%s' "${f}"; return 0; }
  done
  return 0
}

_familiar_ct() { (cd "${_FAMILIAR_REPO}/core/src" && python3 -m pam.conf.config_table "$@"); }

familiar_build_get() {
  local f; f="$(familiar_build_env_file)" || return 1
  _familiar_ct get "$1" ${f:+--from "${f}"}
}

familiar_build_default_env() {
  local f; f="$(familiar_build_env_file)" || return 1
  _familiar_ct env ${f:+--from "${f}"}
}
