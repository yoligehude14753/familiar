#!/usr/bin/env bash
# 部署器共用件：日志 / 失败退出 / 远端执行 / 测试服务隔离守卫。
# 被 ops/deploy/deploy.sh 与 ops/deploy/install_test_service.sh source，不单独执行。
# 分离守卫判撞工具：path_norm / path_overlap / path_under / port_collide / service_collide 是纯函数，
# 不联网、不 ssh，ops/deploy/tests/test_guard.sh 直接 source 本文件跑用例。
# 红线（heyi 拓扑，见 docs 设计文档 §5.1/§5.2）：正式实例（端口 18810、~/.pam-heyi、~/work/familiar）只读——
# 本目录脚本的 restart 只能打在 *-test.service 上，guard_test_only 在任何写操作之前就拦下错配。

# 远端 ssh：一律 BatchMode（不弹密码、不读交互 profile），连接超时明确
DEPLOY_SSH_OPTS="${DEPLOY_SSH_OPTS:--o BatchMode=yes -o ConnectTimeout=15}"

log() { printf '%s\n' "$*"; }
warn() { printf '!! %s\n' "$*" >&2; }
die() { printf '✗ %s\n' "$*" >&2; exit 1; }

ssh_run() { # ssh_run HOST CMD
  # shellcheck disable=SC2086
  ssh $DEPLOY_SSH_OPTS "$1" "$2"
}

ssh_script() { # ssh_script HOST SCRIPT [ARG...]：脚本走 stdin，参数走位置参数（不拼引号、不 eval）
  local host="$1" script="$2" args="" a
  shift 2
  for a in "$@"; do args="$args $(printf '%q' "$a")"; done
  # shellcheck disable=SC2086
  ssh $DEPLOY_SSH_OPTS "$host" "bash -s --${args}" <<<"$script"
}

ssh_script_file() { # ssh_script_file HOST FILE [ARG...]：本地脚本文件走 stdin（远端不依赖已检出内容）
  local host="$1" file="$2" args="" a
  shift 2
  for a in "$@"; do args="$args $(printf '%q' "$a")"; done
  # shellcheck disable=SC2086
  ssh $DEPLOY_SSH_OPTS "$host" "bash -s --${args}" <"$file"
}

# 代码落点闸在远端 sys 的固定落点（相对 $HOME）：单元 ExecStartPre 指这里，而不是 checkout 里的文件——
# 回滚到"还没有这个脚本"的旧提交时（deploy-state/previous.sha 就是这种情况），闸仍然在，服务不会静默无闸启动。
GATE_REL_PATH='.local/share/pam-deploy/check_code_provenance.sh'

ssh_put_file() { # ssh_put_file HOST REL_PATH LOCAL_FILE → 写到远端 $HOME/REL_PATH 并 chmod 755
  local host="$1" rel="$2" file="$3" b64 dir
  [ -f "$file" ] || { die "要上传的文件不存在：${file}"; return 1; }
  dir="$(dirname "$rel")"
  b64="$(base64 <"$file" | tr -d '\n')"
  printf '%s' "$b64" | ssh_run "$host" "mkdir -p \"\$HOME/${dir}\" && base64 -d > \"\$HOME/${rel}\" && chmod 755 \"\$HOME/${rel}\" && test -x \"\$HOME/${rel}\""
}

# ---------------- 判撞工具（纯函数，自测入口见 tests/test_guard.sh） ----------------

path_norm() { # path_norm PATH → 小写 + 压掉重复斜杠 + 去末尾斜杠 + 末尾补一个 /
  # 末尾补 / 是判前缀的前提：/home/ai/work/familiar 与 /home/ai/work/familiar-test 是兄弟目录，不算撞；
  # 不补 / 的话 "familiar" 会当成 "familiar-test" 的前缀，把合法拓扑判死。
  local p
  p="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
  p="${p%"${p##*[![:space:]]}"}" # 去尾部空白（profile 值理论上已 trim，这里兜底）
  while :; do
    case "$p" in
      *//*) p="${p//\/\//\/}" ;;
      *) break ;;
    esac
  done
  while :; do
    case "$p" in
      */) p="${p%/}" ;;
      *) break ;;
    esac
  done
  printf '%s/' "$p"
}

path_overlap() { # path_overlap A B → 相等或互为前缀（大小写不敏感）返回 0（算撞）；任一为空也返回 0（fail-closed）
  local a b
  if [ -z "${1:-}" ] || [ -z "${2:-}" ]; then
    return 0 # 空值不能当成"安全"，缺锚点等于没守
  fi
  a="$(path_norm "$1")"
  b="$(path_norm "$2")"
  case "$a" in "$b"*) return 0 ;; esac
  case "$b" in "$a"*) return 0 ;; esac
  return 1
}

path_under() { # path_under CHILD PARENT → CHILD 等于 PARENT 或落在其下返回 0；空值返回 1（无法证明落点）
  local c p
  if [ -z "${1:-}" ] || [ -z "${2:-}" ]; then
    return 1
  fi
  c="$(path_norm "$1")"
  p="$(path_norm "$2")"
  case "$c" in "$p"*) return 0 ;; esac
  return 1
}

port_collide() { # port_collide A B → 数值相等返回 0；空串或非整数返回 0（fail-closed）
  if [ -z "${1:-}" ] || [ -z "${2:-}" ]; then
    return 0
  fi
  case "$1$2" in *[!0-9]*) return 0 ;; esac
  [ "$((10#$1))" = "$((10#$2))" ]
}

service_collide() { # service_collide A B → 单元名相等（大小写不敏感）返回 0；空串返回 0（fail-closed）
  local a b
  if [ -z "${1:-}" ] || [ -z "${2:-}" ]; then
    return 0
  fi
  a="$(printf '%s' "$1" | tr '[:upper:]' '[:lower:]')"
  b="$(printf '%s' "$2" | tr '[:upper:]' '[:lower:]')"
  [ "$a" = "$b" ]
}

# ---------------- 隔离守卫 ----------------

# 隔离守卫：写操作只允许落在测试单元 / 测试数据目录 / 测试代码目录 / 测试端口上。
# 正式实例的三类锚点（单元名、端口、数据目录）+ 代码目录任意一项被复用就停（不猜、不自动改 profile）。
# 任一项为空也停：空串比不出相等，守卫会静默失效（评审漏洞 1）。
guard_test_only() { # guard_test_only SERVICE PAM_HOME PORT REPO_PATH LIVE_SERVICE LIVE_PORT LIVE_PAM_HOME LIVE_REPO_PATH
  local service="${1:-}" pam_home="${2:-}" port="${3:-}" repo_path="${4:-}"
  local live_service="${5:-}" live_port="${6:-}" live_home="${7:-}" live_repo="${8:-}"

  [ -n "$service" ] || die "SERVICE 为空：没有测试单元名，守卫无从比较"
  [ -n "$pam_home" ] || die "PAM_HOME 为空：测试数据目录缺失，守卫无从比较（绝不允许落到 \$HOME 或正式目录）"
  [ -n "$port" ] || die "PORT 为空：测试端口缺失，守卫无从比较"
  [ -n "$repo_path" ] || die "REPO_PATH 为空：测试代码目录缺失，守卫无从比较"
  [ -n "$live_service" ] || die "LIVE_SERVICE 为空：正式单元名锚点缺失，守卫失去比较基准（profile 必填项）"
  [ -n "$live_port" ] || die "LIVE_PORT 为空：正式端口锚点缺失，守卫失去比较基准（profile 必填项）"
  [ -n "$live_home" ] || die "LIVE_PAM_HOME 为空：正式数据目录锚点缺失，守卫失去比较基准（profile 必填项）"
  [ -n "$live_repo" ] || die "LIVE_REPO_PATH 为空：正式代码目录锚点缺失，守卫失去比较基准（profile 必填项）"

  case "$service" in
    *@*)
      die "SERVICE=${service} 含 @：@ 是 systemd 模板实例分隔符。正式实例 pam-core@prod.service 与模板单元 pam-core@.service 共用同一份单元文件与同名 drop-in 目录，测试单元一旦带 @，restart/enable 的实例解析、日志名与 drop-in 都会落进正式命名空间（写测试单元等于写正式单元的模板），必须用无 @ 的独立单元名"
      ;;
  esac
  case "$service" in
    *[!A-Za-z0-9._-]*) die "SERVICE 名有非法字符：${service}" ;;
  esac
  case "$service" in
    *-test.service) ;;
    *) die "SERVICE=${service} 不是测试单元（必须以 -test.service 结尾）：本脚本只装 / 启 / 重启测试服务" ;;
  esac
  case "$port" in
    '' | *[!0-9]*) die "PORT 必须是整数：${port}" ;;
  esac

  service_collide "$service" "$live_service" && die "SERVICE 与正式单元同名（${live_service}）：拒绝执行"
  port_collide "$port" "$live_port" && die "PORT=${port} 与正式服务端口（${live_port}）相同：拒绝执行"
  path_overlap "$pam_home" "$live_home" \
    && die "PAM_HOME=${pam_home} 与正式数据目录（${live_home}）相同或互为前缀：拒绝执行（测试数据必须物理隔离）"
  path_overlap "$repo_path" "$live_repo" \
    && die "REPO_PATH=${repo_path} 与正式代码目录（${live_repo}）相同或互为前缀：拒绝执行（测试服务必须跑独立 checkout，含 /home/ai/work/familiar → /home/ai/work/familiar/core-* 这类嵌套）"
  return 0
}
