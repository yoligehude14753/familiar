#!/usr/bin/env bash
# Profile 契约加载：ops/deploy/profiles/<name>.env 是部署参数的唯一来源，脚本里不写死主机 / 目录 / 端口。
# 契约只认 KEY=VALUE 行：不 source、不 eval —— profile 是可 review 的数据文件，不是可执行脚本。
# 键名与 familiar-eval 的 eval/env/heyi.env 同名同义；旧名（EVAL_HOST / CORE_REPO / PAM_BIN）作为别名读入。
# 正式实例锚点 LIVE_SERVICE / LIVE_PORT / LIVE_PAM_HOME / LIVE_REPO_PATH 是**必填成对项**：缺一项守卫就失效。
# 用法：DEPLOY_ROOT=<ops/deploy> ; . lib/profile.sh ; load_profile heyi

profile_file() { printf '%s/profiles/%s.env' "$DEPLOY_ROOT" "$1"; }

# 一个键的最后一个非空值（去行内注释与成对引号）；没有就是空串
_profile_value() { # _profile_value FILE KEY
  local v
  v="$(sed -n "s/^[[:space:]]*\(export[[:space:]][[:space:]]*\)\{0,1\}$2[[:space:]]*=[[:space:]]*//p" "$1" | tail -n 1)"
  v="$(printf '%s' "$v" | sed -e 's/[[:space:]]#.*$//' -e 's/[[:space:]]*$//')"
  v="${v%\"}"; v="${v#\"}"
  v="${v%\'}"; v="${v#\'}"
  printf '%s' "$v"
}

_profile_get() { # _profile_get FILE KEY [ALIAS...]：主键没有值就按顺序试别名
  local f="$1" k="$2" v a
  shift 2
  v="$(_profile_value "$f" "$k")"
  [ -n "$v" ] && { printf '%s' "$v"; return 0; }
  for a in "$@"; do
    v="$(_profile_value "$f" "$a")"
    [ -n "$v" ] && { printf '%s' "$v"; return 0; }
  done
  return 0
}

load_profile() { # load_profile NAME → 导出部署参数
  local name="$1" f v
  [ -n "$name" ] || die "缺 profile 名（--profile <name> 或 EVAL_PROFILE）"
  case "$name" in *[!A-Za-z0-9_-]*) die "profile 名只能含字母数字与 _ -：$name" ;; esac
  PROFILE_NAME="$name"
  f="$(profile_file "$name")"
  [ -f "$f" ] || die "找不到 profile：${f}（现有：$(ls "$DEPLOY_ROOT/profiles" 2>/dev/null | sed -n 's/\.env$//p' | tr '\n' ' ')）"
  PROFILE_FILE="$f"

  DEPLOY_HOST="$(_profile_get "$f" DEPLOY_HOST EVAL_HOST)"
  REPO_PATH="$(_profile_get "$f" REPO_PATH CORE_REPO)"
  MIRROR_URL="$(_profile_get "$f" MIRROR_URL)"
  SERVICE="$(_profile_get "$f" SERVICE)"
  PAM_HOME="$(_profile_get "$f" PAM_HOME)"
  PORT="$(_profile_get "$f" PORT)"
  BIND_HOST="$(_profile_get "$f" BIND_HOST)"; BIND_HOST="${BIND_HOST:-127.0.0.1}"
  CORE_HEALTH_PATH="$(_profile_get "$f" CORE_HEALTH_PATH)"; CORE_HEALTH_PATH="${CORE_HEALTH_PATH:-/v1/health}"
  CORE_PAM_BIN="$(_profile_get "$f" CORE_PAM_BIN PAM_BIN)"
  DEFAULT_REF="$(_profile_get "$f" DEFAULT_REF)"
  PROBE_TRIES="$(_profile_get "$f" PROBE_TRIES)"; PROBE_TRIES="${PROBE_TRIES:-30}"
  PROBE_INTERVAL="$(_profile_get "$f" PROBE_INTERVAL)"; PROBE_INTERVAL="${PROBE_INTERVAL:-2}"
  # 正式实例锚点：四件全是必填（评审漏洞 1/2：LIVE_* 缺项 → 空串比空串 → 守卫静默失效）
  LIVE_SERVICE="$(_profile_get "$f" LIVE_SERVICE)"
  LIVE_PORT="$(_profile_get "$f" LIVE_PORT)"
  LIVE_PAM_HOME="$(_profile_get "$f" LIVE_PAM_HOME)"
  LIVE_REPO_PATH="$(_profile_get "$f" LIVE_REPO_PATH LIVE_CORE_REPO)"

  for v in DEPLOY_HOST REPO_PATH MIRROR_URL SERVICE PAM_HOME PORT \
    LIVE_SERVICE LIVE_PORT LIVE_PAM_HOME LIVE_REPO_PATH; do
    [ -n "${!v}" ] || die "profile ${f} 缺必填键 ${v}（正式实例锚点必须写全：缺锚点等于没有隔离守卫）"
  done
  case "$REPO_PATH$MIRROR_URL$PAM_HOME$CORE_PAM_BIN$LIVE_PAM_HOME$LIVE_REPO_PATH" in
    *[[:space:]]* | *\'* | *\"*) die "profile 里的路径不允许空格与引号" ;;
  esac
  case "$REPO_PATH" in /*) ;; *) die "REPO_PATH 必须是远端绝对路径：${REPO_PATH}" ;; esac
  case "$MIRROR_URL" in /*) ;; *) die "MIRROR_URL 必须是远端绝对路径：${MIRROR_URL}" ;; esac
  case "$LIVE_PAM_HOME" in /*) ;; *) die "LIVE_PAM_HOME 必须是远端绝对路径：${LIVE_PAM_HOME}" ;; esac
  case "$LIVE_REPO_PATH" in /*) ;; *) die "LIVE_REPO_PATH 必须是远端绝对路径：${LIVE_REPO_PATH}" ;; esac
  case "$LIVE_PORT" in '' | *[!0-9]*) die "LIVE_PORT 必须是整数：${LIVE_PORT}" ;; esac
  case "$CORE_HEALTH_PATH" in /*) ;; *) die "CORE_HEALTH_PATH 必须以 / 开头：${CORE_HEALTH_PATH}" ;; esac
  case "$CORE_HEALTH_PATH" in *[[:space:]]*) die "CORE_HEALTH_PATH 不能含空白：${CORE_HEALTH_PATH}" ;; esac
  case "$PROBE_TRIES$PROBE_INTERVAL" in *[!0-9]*) die "PROBE_TRIES / PROBE_INTERVAL 必须是整数" ;; esac
  [ -n "$CORE_PAM_BIN" ] || CORE_PAM_BIN="${REPO_PATH}/core/.venv/bin/pam"
  # 成对校验：测试项自己也不许与正式项重合（守卫里再做一次，含前缀 / 大小写；这里先给出可读的早失败）
  [ "$REPO_PATH" != "$LIVE_REPO_PATH" ] || die "REPO_PATH 与 LIVE_REPO_PATH 相同（${REPO_PATH}）：测试服务会跑正式代码"
  [ "$PAM_HOME" != "$LIVE_PAM_HOME" ] || die "PAM_HOME 与 LIVE_PAM_HOME 相同（${PAM_HOME}）：测试服务会写正式数据"

  export PROFILE_NAME PROFILE_FILE DEPLOY_HOST REPO_PATH MIRROR_URL SERVICE PAM_HOME PORT BIND_HOST \
    CORE_HEALTH_PATH CORE_PAM_BIN DEFAULT_REF PROBE_TRIES PROBE_INTERVAL \
    LIVE_SERVICE LIVE_PORT LIVE_PAM_HOME LIVE_REPO_PATH
}
