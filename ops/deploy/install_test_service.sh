#!/usr/bin/env bash
# 用途：安装 / 启用 / 重启远端独立测试服务 pam-core-test.service（systemd --user），打印 is-active 与 GET /v1/health 回执。
# 用法：ops/deploy/install_test_service.sh [--profile heyi] [--apply] [--no-restart]
#       默认只打印渲染后的单元与将执行的命令（不连远端）；--apply 才写单元、daemon-reload、enable、（默认）restart。
# 只作用于测试单元：SERVICE 必须以 -test.service 结尾且不得含 @（模板实例与正式 pam-core@prod.service 共用单元文件），
# 单元名 / 端口 / PAM_HOME / REPO_PATH 都不得与正式锚点相同或互为前缀（guard_test_only）。
# 正式实例（LIVE_SERVICE 等）只读：本脚本只对它跑一次 systemctl --user show/is-active 做对照，restart 只打在测试单元上。
# 单元里带 ExecStartPre 代码落点自检（ops/deploy/check_code_provenance.sh）：venv editable 指回正式源码时服务拒启。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DEPLOY_ROOT="$HERE"
# shellcheck source=lib/common.sh
. "$HERE/lib/common.sh"
# shellcheck source=lib/profile.sh
. "$HERE/lib/profile.sh"
# shellcheck source=lib/health.sh
. "$HERE/lib/health.sh"

PROFILE="${EVAL_PROFILE:-${DEPLOY_PROFILE:-heyi}}"
APPLY=0
RESTART=1
while [ $# -gt 0 ]; do
  case "$1" in
    --profile) PROFILE="${2:?--profile 需要 profile 名}"; shift 2 ;;
    --profile=*) PROFILE="${1#*=}"; shift ;;
    --apply) APPLY=1; shift ;;
    --no-restart) RESTART=0; shift ;;
    -h | --help) awk 'NR>1 && /^#/ { sub(/^# ?/, ""); print; next } NR>1 { exit }' "$0"; exit 0 ;;
    *) die "未知参数：$1（--help 看用法）" ;;
  esac
done

load_profile "$PROFILE"
guard_test_only "$SERVICE" "$PAM_HOME" "$PORT" "$REPO_PATH" \
  "$LIVE_SERVICE" "$LIVE_PORT" "$LIVE_PAM_HOME" "$LIVE_REPO_PATH"

render_unit() {
  local t="$DEPLOY_ROOT/pam-core-test.service"
  [ -f "$t" ] || die "找不到单元模板：$t"
  sed -e "s|@SERVICE@|${SERVICE}|g" \
    -e "s|@BIND_HOST@|${BIND_HOST}|g" \
    -e "s|@PORT@|${PORT}|g" \
    -e "s|@PAM_HOME@|${PAM_HOME}|g" \
    -e "s|@REPO_PATH@|${REPO_PATH}|g" \
    -e "s|@CORE_PAM_BIN@|${CORE_PAM_BIN}|g" \
    -e "s|@LIVE_REPO_PATH@|${LIVE_REPO_PATH}|g" "$t"
}

UNIT="$(render_unit)"
case "$UNIT" in
  *@[A-Z_]*@*) die "单元模板还有没渲染的占位符：$(printf '%s\n' "$UNIT" | grep -o '@[A-Z_]*@' | sort -u | tr '\n' ' ')" ;;
esac

UNIT_FILE="~/.config/systemd/user/$SERVICE"
log "== profile=${PROFILE_NAME} host=${DEPLOY_HOST} unit=${UNIT_FILE} port=${PORT} PAM_HOME=${PAM_HOME} REPO=${REPO_PATH}（正式侧只读：${LIVE_SERVICE} / :${LIVE_PORT} / ${LIVE_PAM_HOME} / ${LIVE_REPO_PATH}）"
if [ "$APPLY" != 1 ]; then
  log "--- 渲染后的单元（加 --apply 才写到 ${DEPLOY_HOST}）"
  printf '%s' "$UNIT"
  log ""
  log "--- 将要执行的远端命令"
  log "   mkdir -p ~/.config/systemd/user"
  log "   install ${DEPLOY_ROOT}/check_code_provenance.sh → \$HOME/${GATE_REL_PATH}（chmod 755，单元 ExecStartPre 指它）"
  log "   base64 -d > ${UNIT_FILE}"
  log "   systemctl --user daemon-reload"
  log "   systemctl --user enable ${SERVICE}"
  [ "$RESTART" = 0 ] || log "   systemctl --user restart ${SERVICE}"
  log "   systemctl --user is-active ${SERVICE}；curl -fsS http://${BIND_HOST}:${PORT}${CORE_HEALTH_PATH} → health_probe.py"
  exit 0
fi

B64="$(printf '%s' "$UNIT" | base64 | tr -d '\n')"
ssh_put_file "$DEPLOY_HOST" "$GATE_REL_PATH" "$DEPLOY_ROOT/check_code_provenance.sh" \
  || die "上传代码落点闸失败：\$HOME/${GATE_REL_PATH}（单元 ExecStartPre 依赖它，没有它服务起不来）"
log "== 代码落点闸已装：\$HOME/${GATE_REL_PATH}"
ssh_run "$DEPLOY_HOST" "mkdir -p \"\$HOME/.config/systemd/user\"" || die "远端建 ~/.config/systemd/user 失败"
printf '%s' "$B64" | ssh_run "$DEPLOY_HOST" "base64 -d > \"\$HOME/.config/systemd/user/${SERVICE}\"" \
  || die "写单元文件失败：~/.config/systemd/user/${SERVICE}"
ssh_run "$DEPLOY_HOST" "systemctl --user daemon-reload" || die "daemon-reload 失败"
ssh_run "$DEPLOY_HOST" "systemctl --user enable '${SERVICE}'" || die "enable ${SERVICE} 失败"
if [ "$RESTART" = 1 ]; then
  ssh_run "$DEPLOY_HOST" "systemctl --user restart '${SERVICE}'" || warn "restart ${SERVICE} 返回非零（看下面 is-active 与 health）"
else
  warn "--no-restart：单元已装好并 enable，但没有重启 ${SERVICE}"
fi

ACT="$(ssh_run "$DEPLOY_HOST" "systemctl --user is-active '${SERVICE}' || true")"
log "== ${SERVICE} is-active=${ACT:-未知}"
if [ -n "$LIVE_SERVICE" ]; then
  LIVE_ACT="$(ssh_run "$DEPLOY_HOST" "systemctl --user is-active '${LIVE_SERVICE}' || true")"
  log "== 只读对照 ${LIVE_SERVICE} is-active=${LIVE_ACT:-未知}（本脚本未触碰）"
fi

HEAD_SHA="$(ssh_run "$DEPLOY_HOST" "git -C '${REPO_PATH}' rev-parse HEAD 2>/dev/null || true")"
[ -n "$HEAD_SHA" ] || die "远端 ${REPO_PATH} 还没有 Git 检出：先跑 ops/deploy/deploy.sh --profile ${PROFILE_NAME}"
if [ "$RESTART" = 0 ]; then
  log "== 探针跳过（--no-restart）：远端检出 ${HEAD_SHA:0:8}，单元 ${SERVICE}=${ACT:-未知}"
  exit 0
fi
if ! probe_health "$DEPLOY_HOST" "$PORT" "$CORE_HEALTH_PATH" "$HEAD_SHA" "$PROBE_TRIES" "$PROBE_INTERVAL"; then
  warn "单元已装但 /v1/health 不过：ssh ${DEPLOY_HOST} journalctl --user -u ${SERVICE} -n 50 --no-pager"
  warn "看解释器/配置起没起来；数据目录 ${PAM_HOME} 与正式服务未受影响"
  exit 1
fi
log "== 回执：${SERVICE} is-active=${ACT:-未知} port=${PORT} health=${CORE_HEALTH_PATH} sha=${HEAD_SHA:0:8}"
