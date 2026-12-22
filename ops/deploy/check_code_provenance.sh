#!/usr/bin/env bash
# 代码落点自证（不了解路径名，只认落点）：证明某个解释器的 `import pam` 落在测试 checkout 的 core/src 里，
# 且不落在正式代码目录下。评审定的最易被后人破坏的点：venv 的 editable 悄悄指回正式源码，
# `/v1/health` 照样 ok，服务在跑但跑的是正式代码——所以判据只能是 realpath(pam.__file__)。
#
# 唯一判据（与评审给的命令一致，不设第二条路）：
#   env -u PYTHONPATH <INTERP> -c 'import os, pam; print(os.path.realpath(pam.__file__))'
#   → 必须落在 <--repo>/core/src 之下；必须不与 <--forbid>（正式代码目录）重叠（相等或互为前缀都不行）。
#
# 两种跑法，两条防线，共用这一份逻辑：
#   a) 部署器硬门禁（无 --skip）：deploy.sh 把本地这份文件 `bash -s` 流到远端执行，redeploy/rollback 都过闸；
#   b) systemd ExecStartPre（pam-core-test.service）：指错源码直接拒启（退出非零 + 打印期望/实际路径），
#      这样即使有人绕过部署器手改单元或 venv，服务也起不来。
#
# 模式（三选一）：
#   --bin PATH        取 PATH 的 `#!` 解释器（venv 的 console script，如 .../core/.venv/bin/pam）
#   --interp PATH     直接给解释器
#   --via-unit UNIT   对 systemd --user 单元 UNIT 的 MainPID 的解释器查（restart 之后的运行期复验）
#
# 用法：check_code_provenance.sh --repo <测试 checkout> --forbid <正式 checkout> [--bin|--interp|--via-unit] ...
#       其余：--expect-src DIR（默认 <repo>/core/src）、--pam-home DIR（--via-unit 时核对运行期 PAM_HOME）、
#             --label TEXT、--tries N（--via-unit 等 MainPID 的次数，每次 1s，默认 10）
# 自包含，不 source lib/*.sh（被 `bash -s` 流式执行时没有 $0 目录可依赖）。
set -uo pipefail

REPO=""; FORBID=""; SRC=""; BIN=""; INTERP=""; UNIT=""; PAM_HOME_EXPECT=""; LABEL="代码落点"; TRIES=10

say() { printf '%s\n' "$*"; }
err() { printf '%s\n' "$*" >&2; }

usage() {
  awk 'NR>1 && /^#/ { sub(/^# ?/, ""); print; next } NR>1 { exit }' "$0"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="${2:?--repo 需要目录}"; shift 2 ;;
    --repo=*) REPO="${1#*=}"; shift ;;
    --forbid) FORBID="${2:?--forbid 需要目录}"; shift 2 ;;
    --forbid=*) FORBID="${1#*=}"; shift ;;
    --expect-src) SRC="${2:?--expect-src 需要目录}"; shift 2 ;;
    --expect-src=*) SRC="${1#*=}"; shift ;;
    --bin) BIN="${2:?--bin 需要路径}"; shift 2 ;;
    --bin=*) BIN="${1#*=}"; shift ;;
    --interp) INTERP="${2:?--interp 需要路径}"; shift 2 ;;
    --interp=*) INTERP="${1#*=}"; shift ;;
    --via-unit) UNIT="${2:?--via-unit 需要单元名}"; shift 2 ;;
    --via-unit=*) UNIT="${1#*=}"; shift ;;
    --pam-home) PAM_HOME_EXPECT="${2:?--pam-home 需要目录}"; shift 2 ;;
    --pam-home=*) PAM_HOME_EXPECT="${1#*=}"; shift ;;
    --label) LABEL="${2:?--label 需要文本}"; shift 2 ;;
    --label=*) LABEL="${1#*=}"; shift ;;
    --tries) TRIES="${2:?--tries 需要整数}"; shift 2 ;;
    --tries=*) TRIES="${1#*=}"; shift ;;
    -h | --help) usage; exit 0 ;;
    *) err "未知参数：$1（--help 看用法）"; exit 2 ;;
  esac
done

# ---- 路径判据（与 lib/common.sh 同语义；这里独立实现，避免依赖被流式执行时的 $0 目录）----
pnorm() {
  local p
  p="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
  p="${p%"${p##*[![:space:]]}"}"
  while :; do case "$p" in *//*) p="${p//\/\//\/}" ;; *) break ;; esac; done
  while :; do case "$p" in */) p="${p%/}" ;; *) break ;; esac; done
  printf '%s/' "$p"
}
p_overlap() { # 相等或互为前缀 → 0（含空值 fail-closed）
  local a b
  if [ -z "${1:-}" ] || [ -z "${2:-}" ]; then return 0; fi
  a="$(pnorm "$1")"; b="$(pnorm "$2")"
  case "$a" in "$b"*) return 0 ;; esac
  case "$b" in "$a"*) return 0 ;; esac
  return 1
}
p_under() { # 落在其下（或相等）→ 0
  local c p
  if [ -z "${1:-}" ] || [ -z "${2:-}" ]; then return 1; fi
  c="$(pnorm "$1")"; p="$(pnorm "$2")"
  case "$c" in "$p"*) return 0 ;; esac
  return 1
}
rp() { readlink -f "$1" 2>/dev/null || printf '%s' "$1"; }

fail() { # fail 标题 细节...
  err "✗ ${LABEL}自检失败：$1"
  shift
  local l
  for l in "$@"; do err "   $l"; done
  err "   修法：在测试 checkout 里重建 venv 的 editable 装（cd ${REPO}/core && ~/.local/bin/uv sync --frozen），"
  err "         确认 core/.venv 的 import pam 指向 ${SRC}；部署器与 ExecStartPre 都不会跳过这一步。"
  exit 1
}

interp_of() { # interp_of BIN → 打印 `#!` 里的解释器绝对路径
  local line w1 rest
  [ -e "$1" ] || { err "解释器入口不存在：$1"; return 1; }
  [ -r "$1" ] || { err "解释器入口不可读：$1"; return 1; }
  IFS= read -r line <"$1" || [ -n "${line:-}" ] || { err "解释器入口是空文件：$1"; return 1; }
  line="${line%$'\r'}"
  case "$line" in
    '#!'*) ;;
    *) err "不是带 #! 头的可执行脚本：$1（第一行：${line}）"; return 1 ;;
  esac
  line="${line#\#\!}"
  line="${line#"${line%%[![:space:]]*}"}"            # 去前导空白
  w1="${line%%[[:space:]]*}"
  rest="${line#"$w1"}"; rest="${rest#"${rest%%[![:space:]]*}"}"
  case "$w1" in
    */env)
      w1="${rest%%[[:space:]]*}"
      [ -n "$w1" ] || { err "#!/usr/bin/env 形式但没写解释器名：$1"; return 1; }
      command -v "$w1" || { err "env 形式的解释器不在 PATH：$w1"; return 1; }
      ;;
    *) printf '%s\n' "$w1" ;;
  esac
}

mainpid_of() { # mainpid_of UNIT [TRIES] → 打印非 0 MainPID
  local unit="$1" tries="${2:-10}" i pid
  for i in $(seq 1 "$tries"); do
    pid="$(systemctl --user show -p MainPID --value "$unit" 2>/dev/null | tr -d ' ')"
    case "$pid" in
      '' | 0 | *[!0-9]*) sleep 1 ;;
      *) printf '%s\n' "$pid"; return 0 ;;
    esac
  done
  return 1
}

[ -n "$REPO" ] || { err "缺 --repo（测试 checkout 绝对路径）"; exit 2; }
[ -n "$FORBID" ] || { err "缺 --forbid（正式代码目录绝对路径）：没有禁止区就无法证明隔离"; exit 2; }
case "$REPO" in /*) ;; *) err "--repo 必须是绝对路径：$REPO"; exit 2 ;; esac
case "$FORBID" in /*) ;; *) err "--forbid 必须是绝对路径：$FORBID"; exit 2 ;; esac
[ -n "$SRC" ] || SRC="${REPO%/}/core/src"
case "$SRC" in /*) ;; *) err "--expect-src 必须是绝对路径：$SRC"; exit 2 ;; esac
case "$TRIES" in '' | *[!0-9]*) err "--tries 必须是整数：$TRIES"; exit 2 ;; esac

modes=0
[ -n "$BIN" ] && modes=$((modes + 1))
[ -n "$INTERP" ] && modes=$((modes + 1))
[ -n "$UNIT" ] && modes=$((modes + 1))
[ "$modes" = 1 ] || { err "--bin / --interp / --via-unit 三选一（当前 ${modes} 个）"; exit 2; }

say "== ${LABEL}自检"
say "   期望源码树：${SRC}"
say "   禁止区（正式代码）：${FORBID}"

RUN_PID=""
if [ -n "$UNIT" ]; then
  RUN_PID="$(mainpid_of "$UNIT" "$TRIES")" || fail "${UNIT} 等不到 MainPID（单元没起来 / 起完就退）" \
    "   systemctl --user status ${UNIT}；journalctl --user -u ${UNIT} -n 50 --no-pager"
  exe="$(rp "/proc/$RUN_PID/exe")"
  cwd="$(rp "/proc/$RUN_PID/cwd")"
  say "   单元=${UNIT} MainPID=${RUN_PID}"
  say "   /proc/${RUN_PID}/exe=${exe}"
  say "   /proc/${RUN_PID}/cwd=${cwd}"
  p_overlap "$exe" "$FORBID" && fail "运行进程的解释器落在正式代码目录下（/proc/${RUN_PID}/exe=${exe}）" \
    "   禁止区：${FORBID}"
  p_overlap "$cwd" "$FORBID" && fail "运行进程的工作目录落在正式代码目录下（/proc/${RUN_PID}/cwd=${cwd}）" \
    "   禁止区：${FORBID}"
  # 解释器必须用 /proc/<pid>/cmdline 的 argv[0]，**不能**用 /proc/<pid>/exe：
  # exe 被内核解析成 venv 指向的真实 python（uv 那套在 ~/.local/share/uv/...），用真实 python
  # 跑 `import pam` 看不到 venv 的 site-packages，会得到假的 ModuleNotFoundError。
  # argv[0] 是 systemd 按 ExecStart 的 shebang 传进来的 venv python（未解析的符号链接），用它才对。
  argv0="$(tr '\0' '\n' < "/proc/$RUN_PID/cmdline" 2>/dev/null | head -1)"
  case "$argv0" in /*) ;; *) argv0="" ;; esac
  if [ -n "$argv0" ] && [ -f "$argv0" ] && [ "$(head -c 2 "$argv0" 2>/dev/null)" = '#!' ]; then
    INTERP="$(interp_of "$argv0")" || fail "取不到 MainPID argv[0]=${argv0} 的 #! 解释器"
  elif [ -n "$argv0" ] && [ -x "$argv0" ]; then
    INTERP="$argv0"
  else
    fail "取不到 MainPID 的解释器（argv[0]=${argv0:-空}，/proc/${RUN_PID}/exe=${exe}）" \
      "   期望：ExecStart 的 venv 解释器（如 ${REPO}/core/.venv/bin/python）"
  fi
  if [ -n "$PAM_HOME_EXPECT" ]; then
    rh="$(tr '\0' '\n' <"/proc/$RUN_PID/environ" 2>/dev/null | sed -n 's/^PAM_HOME=//p' | head -1)"
    if [ -z "$rh" ]; then
      err "!! 看不到运行期 PAM_HOME（/proc/${RUN_PID}/environ 不可读或未设置），该项跳过"
    elif [ "$rh" != "$PAM_HOME_EXPECT" ]; then
      fail "运行期 PAM_HOME=${rh} 与 profile 的 ${PAM_HOME_EXPECT} 不一致（测试服务会写正式数据）" \
        "   期望：${PAM_HOME_EXPECT}" "   实际：${rh}"
    else
      say "   运行期 PAM_HOME=${rh}（与 profile 一致）"
    fi
  fi
else
  if [ -n "$BIN" ]; then
    INTERP="$(interp_of "$BIN")" || { err "✗ ${LABEL}自检失败：取不到 ${BIN} 的解释器"; exit 1; }
    say "   入口：${BIN}"
  fi
  # 不解析符号链接：venv 的 bin/python 一旦被 readlink 成 uv 的 base python，
  # `import pam` 就看不到 venv 的 site-packages（假失败）；判据只认"这个路径能不能 import 到 pam"。
  case "$INTERP" in /*) ;; *) INTERP="$(cd "$(dirname "$INTERP")" 2>/dev/null && pwd)/$(basename "$INTERP")" ;; esac
fi

[ -n "$INTERP" ] || { err "✗ ${LABEL}自检失败：解释器为空"; exit 1; }
say "   解释器：${INTERP}"
say "   真实二进制：$(rp "$INTERP")"
[ -x "$INTERP" ] || fail "解释器不可执行：${INTERP}"

ERRF="$(mktemp "${TMPDIR:-/tmp}/pam-provenance.XXXXXX")" || { err "mktemp 失败"; exit 1; }
PAM_FILE="$(env -u PYTHONPATH "$INTERP" -c 'import os, pam; print(os.path.realpath(pam.__file__))' 2>"$ERRF")"
RC=$?
if [ "$RC" != 0 ] || [ -z "$PAM_FILE" ]; then
  err "✗ ${LABEL}自检失败：解释器跑不起来 import pam（退出码 ${RC}）"
  err "   解释器：${INTERP}"
  sed 's/^/   /' "$ERRF" >&2
  rm -f "$ERRF"
  exit 1
fi
rm -f "$ERRF"
PAM_FILE="$(printf '%s\n' "$PAM_FILE" | tail -n 1)"
say "   实际 import pam：${PAM_FILE}"

p_overlap "$PAM_FILE" "$FORBID" && fail "import pam 落在正式代码目录下（editable 指回正式 checkout）" \
  "   实际：${PAM_FILE}" \
  "   禁止区：${FORBID}" \
  "   期望：${SRC} 之下的 pam/__init__.py"

p_under "$PAM_FILE" "$SRC" || fail "import pam 不在测试源码树里" \
  "   实际：${PAM_FILE}" \
  "   期望：${SRC} 之下" \
  "   禁止区：${FORBID}"

say "✓ ${LABEL}正确：import pam → ${PAM_FILE}（落在 ${SRC}，未落 ${FORBID}）"
exit 0
