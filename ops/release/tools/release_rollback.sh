#!/bin/bash
# 干什么：把 heyi 切回上一版（deploy_pull <上一版 SHA> + 重启 pam-core），在 release.log 记 ROLLBACK 和 RELEASE_FAILED，成功后删掉「部署后未验证」标记。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/release_rollback.sh <主机> <上一版 SHA> <本轮 SHA> <原因>；DRY_RUN=1 只打印要做的事。
#         release_now.sh 在探针失败时同步调它；发版进程在部署后、探针通过前被杀（kickstart -k、bootout、pkill）时由 release_guard.sh 在后台调它；release_auto.sh 开头发现标记还在也会调它。
# 需要：ssh 主机、tools/deploy_pull.sh（heyi 缺上一版时从 Mac 本机仓库推，不连 GitHub）。回滚后核对 heyi HEAD、/v1/health、写回 STAMP，任一不对 exit 1。同一时间只跑一个（锁 /tmp/pam-release-rollback.lock）。
set -uo pipefail
HOST="${1:?用法: release_rollback.sh <主机> <上一版SHA> <本轮SHA> <原因>}"; PREV="${2:?}"; HEAD="${3:-}"; WHY="${4:-部署后未验证}"
TOOLS="$HOME/Documents/pam-muse-ref/tools"
LOG="${LOG:-$HOME/.pam/logs/release.log}"
MARKER="${RELEASE_MARKER:-$HOME/.pam/release-unverified}"
RLOCK="${RLOCK:-/tmp/pam-release-rollback.lock}"

if [[ -z "${PAM_ROLLBACK_LOCKED:-}" ]]; then export PAM_ROLLBACK_LOCKED=1; exec lockf -t 900 "$RLOCK" bash "$0" "$@"; fi
log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }
run() { if [[ "${DRY_RUN:-}" == 1 ]]; then log "DRY_RUN 回滚：$*"; else "$@"; fi; }

# 标记已被清掉（别的回滚做完了，或探针后来过了）就不再动线上
[[ -f "$MARKER" ]] || { log "回滚跳过：$MARKER 不在（已处理）"; exit 0; }
log "ROLLBACK ${HEAD:0:8} → ${PREV:0:8}（${WHY}）"
bash "$TOOLS/dev_event.sh" release_rollback "main@${HEAD:0:8}" reason="$WHY" rollback_to="$PREV" 2>/dev/null || true
ok=1
# PAM_NO_GITHUB=1：heyi 没有上一版的对象时由 Mac 本机仓库推过去，回滚不等 heyi 连 GitHub（11-06 14:24、18:20 两次回滚都卡在这）
run env PAM_NO_GITHUB=1 bash "$TOOLS/deploy_pull.sh" "$HOST" "$PREV" >> "$LOG" 2>&1 || { log "回滚 deploy_pull 失败"; ok=0; }
run ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" 'systemctl --user restart pam-core.service' >> "$LOG" 2>&1 || { log "回滚重启 pam-core 失败"; ok=0; }
[[ "${DRY_RUN:-}" == 1 ]] && { log "DRY_RUN 回滚：跳过校验"; exit 0; }
# 校验：heyi ~/.pam/src 的 HEAD == 上一版，且 Core health ok（重启后最多等 HEALTH_TRIES×3s）
R_SRC="${PAM_REMOTE_HOME:-.pam}/src"
live="$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" "git -C ~/$R_SRC rev-parse HEAD" 2>/dev/null || true)"
[[ "$live" == "$PREV" ]] || { log "回滚校验：heyi HEAD=${live:-未知}，不是 ${PREV:0:8}"; ok=0; }
health=fail
for _ in $(seq 1 "${HEALTH_TRIES:-20}"); do
  h="$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" "curl -s -m 8 --noproxy '*' http://127.0.0.1:18810/v1/health" 2>/dev/null || true)"
  [[ "$h" == *'"ok": true'* || "$h" == *'"ok":true'* ]] && { health=ok; break; }
  sleep "${HEALTH_SLEEP:-3}"
done
[[ $health == ok ]] || { log "回滚校验：Core health 不正常（${h:0:120}）"; ok=0; }
STAMP="${STAMP:-$HOME/Documents/pam-muse-ref/status/.last_release}"
if [[ $ok == 1 ]]; then echo "$PREV" > "$STAMP" || { log "回滚校验：写 STAMP 失败"; ok=0; }; fi
if [[ $ok == 1 ]]; then rm -f "$MARKER"; log "RELEASE_FAILED ${WHY}，已回滚到 ${PREV:0:8}（heyi HEAD、health、STAMP 已核对）"
else log "RELEASE_FAILED ${WHY}，回滚没做完：线上实际停在 ${live:0:8}（health=${health}），STAMP=$(cat "$STAMP" 2>/dev/null | cut -c1-8)（标记 $MARKER 保留，下一轮发版开头再回滚），需人工看 ${HOST}"; exit 1; fi
