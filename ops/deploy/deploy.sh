#!/usr/bin/env bash
# 用途：Profile 驱动的 Git 部署器——把 Familiar147 的一个提交装到远端测试服务（默认 heyi 的 pam-core-test.service）。
#       旧做法（从 Mac rsync 覆盖远端源码 + 硬编码 daheng 拓扑）已删除：Mac 只把目标提交推到远端 bare mirror，
#       远端自己 fetch 后按提交检出（--detach），不再有「源码文件被覆盖、HEAD 不可追溯」的中间态。
# 用法：ops/deploy/deploy.sh --profile heyi [--ref <commit|branch>] [--rollback] [--dry-run]
#                              [--no-restart] [--stash-local] [--uv-sync] [--live-absent-ok]
#                              [--force-while-testing]
#       入口脚本：scripts/deploy_test_env.sh（同参数）；EVAL_PROFILE=heyi 可代替 --profile。
#       --ref 缺省用 profile 的 DEFAULT_REF。--rollback 用远端 deploy-state/previous.sha 当目标。
#       --live-absent-ok 只在真机没有正式实例时用：P1（端口）与 P2（数据目录/代码目录）都不中时，
#       默认 die；加它才退到静态校验，并打印「未做运行期核对」。
#       默认拒绝在有 pytest 在跑时部署（远端 flock /tmp/heyi-core-pytest.lock 被占）：部署会换 checkout，
#       正在跑的那轮会被打成几千个 ERROR。等它结束，或显式 --force-while-testing 越过。
# 成功判据（四条同时成立）：远端检出 HEAD == 目标提交；代码落点自证（import pam 落在 REPO_PATH/core/src、
#       不落 LIVE_REPO_PATH）在 restart 前后各过一次；GET <CORE_HEALTH_PATH> 的 ok=true 且 Git 提交号 == 目标；单元 active。
# 失败时：打印远端当前 SHA、单元状态、看日志的命令与回滚命令；不碰数据目录（PAM_HOME），不自动回滚数据。
# 红线：正式实例（LIVE_PORT / LIVE_PAM_HOME / LIVE_REPO_PATH / LIVE_SERVICE 那套：18810、~/.pam-heyi、~/work/familiar、
#       pam-core@prod.service）零影响——restart 只打在 *-test.service 上（guard_test_only），对正式实例只做只读探测。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DEPLOY_ROOT="$HERE"
REPO_ROOT="$(cd "$HERE/../.." && pwd)"
# shellcheck source=lib/common.sh
. "$HERE/lib/common.sh"
# shellcheck source=lib/profile.sh
. "$HERE/lib/profile.sh"
# shellcheck source=lib/health.sh
. "$HERE/lib/health.sh"

usage() {
  awk 'NR>1 && /^#/ { sub(/^# ?/, ""); print; next } NR>1 { exit }' "$0"
}

PROFILE="${EVAL_PROFILE:-${DEPLOY_PROFILE:-heyi}}"
REF=""
DRY=0
RESTART=1
STASH=0
UVSYNC=0
ROLLBACK=0
LIVE_ABSENT_OK=0
FORCE_WHILE_TESTING=0
while [ $# -gt 0 ]; do
  case "$1" in
    --profile) PROFILE="${2:?--profile 需要 profile 名}"; shift 2 ;;
    --profile=*) PROFILE="${1#*=}"; shift ;;
    --ref) REF="${2:?--ref 需要提交或分支}"; shift 2 ;;
    --ref=*) REF="${1#*=}"; shift ;;
    --rollback) ROLLBACK=1; shift ;;
    --dry-run) DRY=1; shift ;;
    --no-restart) RESTART=0; shift ;;
    --stash-local) STASH=1; shift ;;
    --uv-sync) UVSYNC=1; shift ;;
    --live-absent-ok) LIVE_ABSENT_OK=1; shift ;;
    --force-while-testing) FORCE_WHILE_TESTING=1; shift ;;
    -h | --help) usage; exit 0 ;;
    *) die "未知参数：$1（--help 看用法）" ;;
  esac
done

load_profile "$PROFILE"
# 隔离守卫：四项测试锚点（服务/数据目录/代码目录/端口）都不得与正式锚点相同、互为前缀或大小写变体
guard_test_only "$SERVICE" "$PAM_HOME" "$PORT" "$REPO_PATH" \
  "$LIVE_SERVICE" "$LIVE_PORT" "$LIVE_PAM_HOME" "$LIVE_REPO_PATH"
MIRROR_SSH_URL="ssh://${DEPLOY_HOST}${MIRROR_URL}"
PROV_SCRIPT="$DEPLOY_ROOT/check_code_provenance.sh"
[ -f "$PROV_SCRIPT" ] || die "找不到代码落点自证脚本：${PROV_SCRIPT}（部署器硬门禁依赖它，没有替代路径）"

# ---------- pytest 在跑就不部署（默认拒绝；--force-while-testing 才越过） ----------
# 为什么拦：部署第 3 步会把测试 checkout 换到另一个提交（git checkout --detach）。正在跑的 pytest 在同一轮里被
# 换掉文件、按旧提交的模块名 import，采集立刻炸，现场是几千个 ERROR 而且没有 summary——一轮全量白跑
# （2026-12-14 定性的根因②：多个 pytest 共用 /tmp/pytest-of-ai 互相剪目录 + 跑测期间部署换了 checkout）。
# 锁与 ops/run_core_pytest.sh 共用同一把（默认 /tmp/heyi-core-pytest.lock），两边判定一致：
# 包装器拿不到锁 exit 2；部署默认 die，除非显式 --force-while-testing。
# 这里只探测。远端检出脚本在改工作区前重新取锁，持有到检出结束。
PYTEST_LOCK="${PAM_PYTEST_LOCK:-/tmp/heyi-core-pytest.lock}"
PYTEST_HOLD_PID=""
PYTEST_HOLD_LOG=""
REMOTE_PYTEST_LOCK='set +e
LOCK="$1"; HOLD="$2"
command -v flock >/dev/null 2>&1 || { echo "LOCK=noflock"; exit 0; }
exec 9>>"$LOCK" 2>/dev/null || { echo "LOCK=unwritable"; exit 0; }
if flock -n 9; then
  if [ "$HOLD" = 1 ]; then
    printf "deploy pid=%s host=%s start=%s\n" "$$" "$(hostname 2>/dev/null || echo "?")" "$(date -Is)" >"$LOCK" 2>/dev/null
    echo "LOCK=held-by-deploy"
    # 持锁必须随持有者一起结束：原来是无条件 `while :`，只在「ssh 会话一直开着」这个假设下才释放；
    # 实测部署命令正常退出后该 helper 仍活着（ssh 断开没把它带走），锁被永久占住，下一次
    # 部署与 run_core_pytest.sh 全部被拒。这里加两道保险：父进程死了就退 + 硬超时。
    deadline=$(( $(date +%s) + ${PAM_LOCK_HOLD_MAX_S:-1800} ))
    while :; do
      kill -0 "$PPID" 2>/dev/null || exit 0          # 发起方没了 → 释放锁
      [ "$(date +%s)" -lt "$deadline" ] || exit 0     # 超时 → 释放锁（并在锁里留痕）
      sleep 5
    done
  fi
  echo "LOCK=free"
else
  echo "LOCK=busy"
  echo "LOCK_HOLDER=$(tail -1 "$LOCK" 2>/dev/null | tr -d "\r")"
fi'

pytest_lock_cleanup() {
  if [ -n "$PYTEST_HOLD_PID" ]; then
    kill "$PYTEST_HOLD_PID" 2>/dev/null || true
    wait "$PYTEST_HOLD_PID" 2>/dev/null || true
    PYTEST_HOLD_PID=""
  fi
  if [ -n "$PYTEST_HOLD_LOG" ]; then
    rm -f "$PYTEST_HOLD_LOG"
    PYTEST_HOLD_LOG=""
  fi
  return 0
}
trap pytest_lock_cleanup EXIT

guard_pytest_lock() {
  local state holder i
  PYTEST_HOLD_LOG="$(mktemp)"
  # HOLD=0：只探测、不起常驻持锁进程。常驻 holder 实测会漏锁（部署命令退出后它仍活着，
  # 把 /tmp/heyi-core-pytest.lock 永久占住）；锁改由远端检出脚本自己持有（见 REMOTE_CHECKOUT）。
  ssh_script "$DEPLOY_HOST" "$REMOTE_PYTEST_LOCK" "$PYTEST_LOCK" 0 >"$PYTEST_HOLD_LOG" 2>&1 &
  PYTEST_HOLD_PID=$!
  for i in $(seq 1 150); do
    if grep -q '^LOCK=' "$PYTEST_HOLD_LOG" 2>/dev/null; then break; fi
    if ! kill -0 "$PYTEST_HOLD_PID" 2>/dev/null; then break; fi
    sleep 0.1
  done
  state="$(sed -n 's/^LOCK=//p' "$PYTEST_HOLD_LOG" 2>/dev/null | head -1)"
  holder="$(sed -n 's/^LOCK_HOLDER=//p' "$PYTEST_HOLD_LOG" 2>/dev/null | head -1)"
  case "$state" in
    held-by-deploy)
      log "== pytest 锁 ${PYTEST_LOCK} 可用（锁只在整个检出脚本内持有，结束即释放）" ;;
    free)
      pytest_lock_cleanup
      log "== pytest 锁 ${PYTEST_LOCK} 当前空闲，远端检出时重新加锁" ;;
    busy)
      pytest_lock_cleanup
      if [ "$FORCE_WHILE_TESTING" = 1 ]; then
        warn "有 pytest 在跑（${PYTEST_LOCK}：${holder:-持有者未记录}），--force-while-testing 已开：继续部署——正在跑的那轮很可能被打成 ERROR"
      else
        die "有 pytest 在跑（${PYTEST_LOCK} 被 ${holder:-某个进程} 持有），先等它结束或显式 --force-while-testing：部署会换 checkout，把正在跑的那轮打成几千个 ERROR、没有 summary"
      fi ;;
    noflock | unwritable | "")
      pytest_lock_cleanup
      warn "远端查不到 pytest 锁状态（${state:-无输出}）：本次不做锁保护（远端要能写 /tmp、有 flock）" ;;
    *)
      pytest_lock_cleanup
      warn "pytest 锁探测返回未知状态（${state}）：本次不做锁保护" ;;
  esac
}

guard_pytest_lock

# ---------- 正式实例运行期锚点（只读；优先级：端口 → 数据目录/代码目录 → 单元名只做交叉核对） ----------
# 为什么不能只看单元名：heyi 上 pam-core-heyi.service 已迁成模板实例 pam-core@prod.service，
# 对着一个不存在的单元名去 systemctl show，只会读回空值——那样"核对"永远通过，等于没守。
REMOTE_LIVE_ANCHOR='set +e
LPORT="$1"; LHOME="$2"; LREPO="$3"; LSVC="$4"
LISTEN=no
if [ -n "$LPORT" ] && command -v ss >/dev/null 2>&1; then
  if ss -ltnH 2>/dev/null | awk "{print \$4}" | grep -qE "[:.]${LPORT}\$"; then LISTEN=yes; fi
fi
echo "P1_PORT_LISTEN=$LISTEN"
LOAD=$(systemctl --user show -p LoadState --value "$LSVC" 2>/dev/null)
case "$LOAD" in ""|" "*|*" "*) LOAD=absent ;; esac
echo "P3_UNIT_LOADSTATE=$LOAD"
echo "P3_UNIT_ACTIVE=$(systemctl --user is-active "$LSVC" 2>/dev/null)"
MP=$(systemctl --user show -p MainPID --value "$LSVC" 2>/dev/null)
echo "P3_UNIT_MAINPID=$MP"
PIDS=""
case "$MP" in ""|0|*[!0-9]*) ;; *) PIDS="$PIDS $MP" ;; esac
for p in $(pgrep -u "$(id -u)" -f "pam-core|pam serve|bin/pam" 2>/dev/null); do PIDS="$PIDS $p"; done
HOME_HIT=no; REPO_HIT=no; HIT_PID=""
for p in $PIDS; do
  [ -r "/proc/$p/environ" ] || continue
  h=$(tr "\0" "\n" < "/proc/$p/environ" 2>/dev/null | sed -n "s/^PAM_HOME=//p" | head -1)
  c=$(readlink -f "/proc/$p/cwd" 2>/dev/null)
  e=$(readlink -f "/proc/$p/exe" 2>/dev/null)
  if [ -n "$h" ] && [ "$h" = "$LHOME" ]; then HOME_HIT=yes; HIT_PID="${HIT_PID:-$p}"; fi
  for d in "$c" "$e"; do
    [ -n "$d" ] || continue
    case "$d/" in "$LREPO"/*) REPO_HIT=yes; HIT_PID="${HIT_PID:-$p}" ;; esac
  done
done
echo "P2_HOME_MATCH=$HOME_HIT"
echo "P2_REPO_MATCH=$REPO_HIT"
echo "LIVE_PID=$HIT_PID"
LIVE_CMD=""
if [ -n "$HIT_PID" ] && [ -r "/proc/$HIT_PID/cmdline" ]; then
  LIVE_CMD=$(tr "\0" " " < "/proc/$HIT_PID/cmdline" | cut -c1-140)
fi
echo "LIVE_CMD=$LIVE_CMD"
'

live_anchor() { # 只读探测正式实例；判定结果放 ANCHOR（checked|static）
  local out line k v
  if ! out="$(ssh_script "$DEPLOY_HOST" "$REMOTE_LIVE_ANCHOR" \
    "$LIVE_PORT" "$LIVE_PAM_HOME" "$LIVE_REPO_PATH" "$LIVE_SERVICE")"; then
    die "正式实例锚点探测失败（ssh ${DEPLOY_HOST} 只读探测返回非零）：无法证明正式实例在场，拒绝部署"
  fi
  A_P1=""; A_P2H=""; A_P2R=""; A_P3=""; A_P3A=""; A_P3MP=""; A_PID=""; A_CMD=""
  while IFS= read -r line; do
    k="${line%%=*}"; v="${line#*=}"
    case "$k" in
      P1_PORT_LISTEN) A_P1="$v" ;;
      P2_HOME_MATCH) A_P2H="$v" ;;
      P2_REPO_MATCH) A_P2R="$v" ;;
      P3_UNIT_LOADSTATE) A_P3="$v" ;;
      P3_UNIT_ACTIVE) A_P3A="$v" ;;
      P3_UNIT_MAINPID) A_P3MP="$v" ;;
      LIVE_PID) A_PID="$v" ;;
      LIVE_CMD) A_CMD="$v" ;;
    esac
  done <<<"$out"
  log "== 正式实例锚点（只读）P1 端口 ${LIVE_PORT} 监听=${A_P1:-?}；P2 数据目录 ${LIVE_PAM_HOME}=${A_P2H:-?} 代码目录 ${LIVE_REPO_PATH}=${A_P2R:-?}；P3 单元 ${LIVE_SERVICE} loadstate=${A_P3:-?} active=${A_P3A:-?} MainPID=${A_P3MP:-?}"
  if [ -n "$A_CMD" ]; then
    log "   命中进程 pid=${A_PID} cmd=${A_CMD}"
  fi
  if [ "$A_P1" = yes ] || [ "$A_P2H" = yes ] || [ "$A_P2R" = yes ]; then
    if [ "$A_P3" != loaded ] || [ "$A_P3A" != active ]; then
      warn "LIVE_SERVICE=${LIVE_SERVICE} 未在运行（loadstate=${A_P3:-?} active=${A_P3A:-?} MainPID=${A_P3MP:-?}）：单元名只做交叉核对，判定以 P1 端口 / P2 目录锚点为准"
    fi
    ANCHOR=checked
    return 0
  fi
  if [ "$LIVE_ABSENT_OK" = 1 ]; then
    warn "未做运行期核对（--live-absent-ok）：P1 端口 ${LIVE_PORT} 未监听、P2 目录 ${LIVE_PAM_HOME} / ${LIVE_REPO_PATH} 无活进程命中、P3 单元 ${LIVE_SERVICE} loadstate=${A_P3:-?}；本次只有静态 profile 校验"
    ANCHOR=static
    return 0
  fi
  die "正式实例锚点全不中：P1 端口 ${LIVE_PORT} 未监听、P2 目录 ${LIVE_PAM_HOME} / ${LIVE_REPO_PATH} 无活进程命中、P3 单元 ${LIVE_SERVICE} loadstate=${A_P3:-?} active=${A_P3A:-?} MainPID=${A_P3MP:-?}。不允许对着一个不存在（或已改名）的单元算通过——先确认真机上正式实例的端口/目录，或显式加 --live-absent-ok（会打印未做运行期核对）"
}

# ---------- 代码落点自证（硬门禁，没有 --skip） ----------
# 判据是落点而不是路径名：env -u PYTHONPATH <interp> -c 'import os, pam; print(os.path.realpath(pam.__file__))'
# 必须是 REPO_PATH/core/src 之下的那一份，且不落 LIVE_REPO_PATH。venv 的 editable 悄悄指回正式源码时，
# /v1/health 照样 ok，所以单元健康不能代替这一步。
require_provenance_bin() { # require_provenance_bin LABEL
  local out rc
  set +e
  out="$(ssh_script_file "$DEPLOY_HOST" "$PROV_SCRIPT" \
    --repo "$REPO_PATH" --forbid "$LIVE_REPO_PATH" --bin "$CORE_PAM_BIN" --label "$1" 2>&1)"
  rc=$?
  set -e
  printf '%s\n' "$out" | sed 's/^/   /'
  [ "$rc" = 0 ] || die "代码落点校验失败（$1）：${CORE_PAM_BIN} 的 import pam 不在 ${REPO_PATH}/core/src，或落在正式代码 ${LIVE_REPO_PATH} 下 → 不 restart，正式实例未受影响"
}

require_provenance_runtime() { # restart 之后：对 MainPID 的解释器再验一遍
  local out rc
  set +e
  out="$(ssh_script_file "$DEPLOY_HOST" "$PROV_SCRIPT" \
    --repo "$REPO_PATH" --forbid "$LIVE_REPO_PATH" --via-unit "$SERVICE" \
    --pam-home "$PAM_HOME" --label "运行期（${SERVICE} MainPID）" --tries 10 2>&1)"
  rc=$?
  set -e
  printf '%s\n' "$out" | sed 's/^/   /'
  [ "$rc" = 0 ] || die "运行期代码落点校验失败：${SERVICE} 的 MainPID 跑的不是 ${REPO_PATH}/core/src 下的 pam（正式实例未受影响）；看 journalctl --user -u ${SERVICE} -n 50 --no-pager"
}

# ---------- 远端状态（只读） ----------
REMOTE_REPORT='set +e
REPO="$1"; SERVICE="$2"
report_empty() { echo "REPO=$1"; echo "HEAD="; echo "DIRTY="; echo "DEPLOYED="; echo "PREV="; echo "ACTIVE="; exit 0; }
cd "$REPO" 2>/dev/null || report_empty missing
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || report_empty not_git
echo "REPO=ok"
echo "HEAD=$(git rev-parse HEAD 2>/dev/null || true)"
echo "DIRTY=$(git status --porcelain 2>/dev/null | wc -l | tr -d " ")"
GD=$(git rev-parse --git-dir 2>/dev/null || true)
echo "DEPLOYED=$(cat "$GD/deploy-state/deployed.sha" 2>/dev/null || true)"
echo "PREV=$(cat "$GD/deploy-state/previous.sha" 2>/dev/null || true)"
echo "ACTIVE=$(systemctl --user is-active "$SERVICE" 2>/dev/null || true)"'

remote_report() {
  local out line k v
  out="$(ssh_script "$DEPLOY_HOST" "$REMOTE_REPORT" "$REPO_PATH" "$SERVICE")"
  R_REPO=""; R_HEAD=""; R_DIRTY=""; R_DEPLOYED=""; R_PREV=""; R_ACTIVE=""
  while IFS= read -r line; do
    k="${line%%=*}"; v="${line#*=}"
    case "$k" in
      REPO) R_REPO="$v" ;;
      HEAD) R_HEAD="$v" ;;
      DIRTY) R_DIRTY="$v" ;;
      DEPLOYED) R_DEPLOYED="$v" ;;
      PREV) R_PREV="$v" ;;
      ACTIVE) R_ACTIVE="$v" ;;
    esac
  done <<<"$out"
}

live_anchor
remote_report
[ "$R_REPO" != "not_git" ] || die "远端 ${REPO_PATH} 存在但不是 Git 工作区（旧 rsync 目录？）：备份后移走再部署，部署器不替你删目录"

if [ "$ROLLBACK" = 1 ]; then
  [ -n "$R_PREV" ] || die "远端没有 deploy-state/previous.sha：还没部署过。回滚请用 --ref <旧SHA> 指定"
  TARGET_SHA="$R_PREV"
  log "== 回滚目标 = previous.sha $TARGET_SHA"
else
  REF="${REF:-$DEFAULT_REF}"
  [ -n "$REF" ] || die "没有 --ref，profile 也没写 DEFAULT_REF"
  TARGET_SHA="$(git -C "$REPO_ROOT" rev-parse --verify --quiet "${REF}^{commit}" || true)"
  [ -n "$TARGET_SHA" ] || die "本机没有提交 ${REF}（先 git fetch / 确认分支名；部署器不替你从远端拉）"
fi
case "$TARGET_SHA" in
  *[!0-9a-f]*) die "目标提交不是 40 位 SHA：${TARGET_SHA}" ;;
esac

FROM_SHA="${R_HEAD:-(空)}"
log "== profile=${PROFILE_NAME}（${PROFILE_FILE}）"
log "== 目标 ${DEPLOY_HOST}:${REPO_PATH}  ${FROM_SHA} → ${TARGET_SHA}"
log "== 服务 ${SERVICE}  ${BIND_HOST}:${PORT}  PAM_HOME=${PAM_HOME}  探针 ${CORE_HEALTH_PATH}"
log "== 正式侧只读锚点：${LIVE_SERVICE} / :${LIVE_PORT} / ${LIVE_PAM_HOME} / ${LIVE_REPO_PATH}  锚点判定=${ANCHOR}"

if [ "$DRY" = 1 ]; then
  log "== dry-run：以下命令不会执行（远端状态与锚点已只读读回）"
  log "   1) ssh ${DEPLOY_HOST} mkdir -p \$(dirname ${MIRROR_URL}) && git init --bare ${MIRROR_URL}（已存在则跳过）"
  log "   2) git -C ${REPO_ROOT} push ${MIRROR_SSH_URL} +${TARGET_SHA}:refs/deploy/target"
  log "   3) ssh ${DEPLOY_HOST}: cd ${REPO_PATH} && git fetch ${MIRROR_URL} refs/deploy/target && git checkout --detach ${TARGET_SHA}"
  if [ "$STASH" = 1 ]; then
    log "      （工作区有未提交改动时先 git stash push -u：--stash-local 已开）"
  fi
  log "   4) 装闸脚本 → \$HOME/${GATE_REL_PATH}；代码落点自证（硬门禁）：--repo ${REPO_PATH} --forbid ${LIVE_REPO_PATH} --bin ${CORE_PAM_BIN}"
  if [ "$RESTART" = 1 ]; then
    log "   5) ssh ${DEPLOY_HOST} systemctl --user restart ${SERVICE}（只这个单元）"
    log "   6) 运行期复验：check_code_provenance.sh --via-unit ${SERVICE} --pam-home ${PAM_HOME}"
    log "   7) ssh ${DEPLOY_HOST} curl -fsS http://127.0.0.1:${PORT}${CORE_HEALTH_PATH} → health_probe.py --expect-sha ${TARGET_SHA}"
  else
    log "   5) 跳过重启与探针（--no-restart：部署不验证）"
  fi
  exit 0
fi

# ---------- 幂等：同一提交在跑且探针通过就不再动 ----------
# 注意顺序：探针通过也要先过代码落点自证——venv editable 指回正式源码时 /v1/health 照样 ok。
if [ "$R_HEAD" = "$TARGET_SHA" ] && [ "$R_ACTIVE" = "active" ] && [ "$RESTART" = 1 ]; then
  if probe_health "$DEPLOY_HOST" "$PORT" "$CORE_HEALTH_PATH" "$TARGET_SHA" "$PROBE_TRIES" "$PROBE_INTERVAL"; then
    require_provenance_bin "已是最新提交（未重启）"
    require_provenance_runtime
    log "== 已是最新：${TARGET_SHA:0:8} 在跑、探针通过、代码落点正确，不重复部署"
    exit 0
  fi
  warn "目标提交已在 HEAD 但探针不过：按同一提交重启 ${SERVICE} 后再验"
fi

# ---------- 1/2：确保 bare mirror 存在，并把目标提交推过去 ----------
ssh_run "$DEPLOY_HOST" "mkdir -p \"\$(dirname '${MIRROR_URL}')\" && { [ -d '${MIRROR_URL}' ] || git init --bare --quiet '${MIRROR_URL}'; } && [ -d '${MIRROR_URL}' ]" \
  || die "远端 bare mirror 建不起来：${MIRROR_URL}"
log "== 推送 ${TARGET_SHA:0:8} → ${DEPLOY_HOST}:${MIRROR_URL}（refs/deploy/target，部署专用命名空间）"
GIT_SSH_COMMAND="ssh ${DEPLOY_SSH_OPTS}" git -C "$REPO_ROOT" push --quiet --force "$MIRROR_SSH_URL" "+${TARGET_SHA}:refs/deploy/target" \
  || die "推送到 mirror 失败：${MIRROR_SSH_URL}"

# ---------- 3：远端按提交检出（幂等；脏工作区默认拒绝覆盖） ----------
REMOTE_CHECKOUT='set -eu
REPO="$1"; MIRROR="$2"; SHA="$3"; STASH="$4"; UVSYNC="$5"; PAM_BIN="$6"
# 换 checkout 是唯一会踩到「正在跑的 pytest」的关键区：在这里持锁、脚本退出即释放。
# 拿不到锁就放弃检出（exit 2），不冒险把别人的一轮全量打成几千个 ERROR。
if command -v flock >/dev/null 2>&1; then
  exec 9>>"${PAM_PYTEST_LOCK:-/tmp/heyi-core-pytest.lock}" 2>/dev/null || true
  if [ -e /proc/self/fd/9 ]; then
    flock -w "${PAM_LOCK_WAIT_S:-120}" 9 || { echo "✗ pytest 锁被占（等 ${PAM_LOCK_WAIT_S:-120}s 仍没拿到），放弃检出"; exit 2; }
    printf "deploy-checkout pid=%s\n" "$$" >&9 2>/dev/null || true
  fi
fi
if ! git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  if [ -e "$REPO" ]; then
    echo "✗ $REPO 存在但不是 Git 工作区（旧 rsync 目录？）：备份后移走再部署，部署器不删目录"; exit 1
  fi
  mkdir -p "$REPO"
  git -C "$REPO" init --quiet || { echo "✗ 在 $REPO 建 Git 工作区失败"; exit 1; }
  echo "INIT=1"
fi
cd "$REPO"
CUR=$(git rev-parse HEAD 2>/dev/null || true)
DIRTY=$(git status --porcelain | wc -l | tr -d " ")
if [ "$DIRTY" != 0 ]; then
  if [ "$STASH" = 1 ]; then
    git stash push -q -u -m "deploy-$(date +%Y%m%d-%H%M%S)" && echo "STASHED=$(git rev-parse --short "stash@{0}")"
  else
    echo "✗ 工作区有 ${DIRTY} 处未提交改动：部署器不覆盖它们。备份并清理后再部署，或加 --stash-local（进 git stash，不丢）"; exit 1
  fi
fi
git fetch --quiet --no-tags "$MIRROR" "+refs/deploy/target:refs/deploy/target" \
  || { echo "✗ 从 $MIRROR fetch refs/deploy/target 失败"; exit 1; }
git cat-file -e "${SHA}^{commit}" 2>/dev/null || { echo "✗ mirror 里没有提交 $SHA"; exit 1; }
if [ "$CUR" = "$SHA" ]; then
  echo "CHECKOUT=skip"
else
  git checkout --quiet --detach "$SHA" || { echo "✗ 检出 $SHA 失败"; exit 1; }
  echo "CHECKOUT=done"
fi
GD=$(git rev-parse --git-dir)
mkdir -p "$GD/deploy-state"
if [ -s "$GD/deploy-state/deployed.sha" ]; then
  PREV=$(cat "$GD/deploy-state/deployed.sha")
  [ "$PREV" = "$SHA" ] || printf "%s\n" "$PREV" > "$GD/deploy-state/previous.sha"
fi
printf "%s\n" "$SHA" > "$GD/deploy-state/deployed.sha"
echo "REMOTE_SHA=$(git rev-parse HEAD)"
echo "STATE=$GD/deploy-state/deployed.sha"
if [ "$UVSYNC" = 1 ]; then
  UV=""
  for c in "$HOME/.local/bin/uv" "$(command -v uv 2>/dev/null || true)"; do
    if [ -n "$c" ] && [ -x "$c" ]; then UV="$c"; break; fi
  done
  [ -n "$UV" ] || { echo "✗ --uv-sync 要求远端有 uv（~/.local/bin/uv 或 PATH）"; exit 1; }
  echo "UV_SYNC=$(basename "$UV")"
  "$UV" sync --project "$REPO/core" --frozen --quiet || { echo "✗ uv sync --project $REPO/core 失败"; exit 1; }
fi
[ -x "$PAM_BIN" ] || { echo "✗ 解释器不存在：${PAM_BIN}（先 cd ${REPO}/core && ~/.local/bin/uv sync --frozen，或加 --uv-sync）"; exit 1; }
'

log "== 远端检出 ${TARGET_SHA:0:8}"
if ! CHECKOUT_OUT="$(ssh_script "$DEPLOY_HOST" "$REMOTE_CHECKOUT" "$REPO_PATH" "$MIRROR_URL" "$TARGET_SHA" "$STASH" "$UVSYNC" "$CORE_PAM_BIN")"; then
  warn "远端检出失败："
  printf '%s\n' "$CHECKOUT_OUT" | sed 's/^/   /' >&2
  remote_report
  warn "远端当前 HEAD=${R_HEAD:-未知}  服务单元 ${SERVICE}=${R_ACTIVE:-未知}（未重启、未改数据目录 ${PAM_HOME}）"
  exit 1
fi
printf '%s\n' "$CHECKOUT_OUT" | sed 's/^/   /'
R_SHOT="$(printf '%s\n' "$CHECKOUT_OUT" | sed -n 's/^REMOTE_SHA=//p')"
[ "$R_SHOT" = "$TARGET_SHA" ] || die "远端检出后的 HEAD（${R_SHOT:-未知}）不是目标提交 ${TARGET_SHA}"

# ---------- 4：代码落点自证（restart 之前的硬门禁） ----------
# 先把闸脚本装到远端固定落点：单元 ExecStartPre 指它，这样 --rollback 回到还没有这个脚本的旧提交时，
# 闸仍然在（不会因为文件缺失把服务卡死，也不会静默无闸启动）。
log "== 安装代码落点闸 → \$HOME/${GATE_REL_PATH}"
ssh_put_file "$DEPLOY_HOST" "$GATE_REL_PATH" "$PROV_SCRIPT" \
  || die "上传代码落点闸失败：${PROV_SCRIPT} → ${DEPLOY_HOST}:\$HOME/${GATE_REL_PATH}"
require_provenance_bin "部署后 / restart 前"

# ---------- 5：只重启测试单元 ----------
if [ "$RESTART" = 1 ]; then
  log "== 重启 ${SERVICE}（只这个单元；${LIVE_SERVICE} 不碰）"
  ssh_run "$DEPLOY_HOST" "systemctl --user restart '${SERVICE}'" || warn "restart ${SERVICE} 返回非零，继续看探针"
else
  warn "--no-restart：新代码已检出但没有重启 ${SERVICE}，探针跳过（验证未完成）"
  remote_report
  log "== 部署未验证（--no-restart）：远端 ${R_HEAD}  单元 ${SERVICE}=${R_ACTIVE:-未知}"
  exit 0
fi

# ---------- 6：运行期代码落点复验（MainPID 的解释器） ----------
require_provenance_runtime

# ---------- 7：唯一探针校验 ----------
if ! probe_health "$DEPLOY_HOST" "$PORT" "$CORE_HEALTH_PATH" "$TARGET_SHA" "$PROBE_TRIES" "$PROBE_INTERVAL"; then
  remote_report
  warn "部署失败，现场："
  warn "  远端当前 HEAD=${R_HEAD:-未知}  deploy-state=${R_DEPLOYED:-未知}"
  warn "  单元 ${SERVICE} 状态=${R_ACTIVE:-未知}（journal: ssh ${DEPLOY_HOST} journalctl --user -u ${SERVICE} -n 50 --no-pager）"
  warn "  数据目录 ${PAM_HOME} 未改动；不自动回滚数据"
  warn "  回滚代码：ops/deploy/deploy.sh --profile ${PROFILE_NAME} --rollback"
  exit 1
fi

remote_report
log "== 部署完成：${FROM_SHA} → ${TARGET_SHA}"
log "   remote_head=${R_HEAD}  unit=${SERVICE}:${R_ACTIVE:-未知}  port=${PORT}  health=${CORE_HEALTH_PATH}"
log "   代码落点：import pam 在 ${REPO_PATH}/core/src（restart 前后各验过一次，MainPID 也验过）"
log "   deploy-state=${REPO_PATH}/.git/deploy-state/deployed.sha  记录=${R_DEPLOYED:-未知}（previous.sha=${R_PREV:-空}）"
log "   回滚：ops/deploy/deploy.sh --profile ${PROFILE_NAME} --rollback"
