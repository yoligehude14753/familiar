#!/bin/bash
# 干什么：发版「部署后未验证」守护（F108）。部署成功后 guard_mark 写标记，探针通过 guard_clear 删标记；发版进程中途退出或被杀时 guard_on_exit 发现标记还在，就起一个脱离进程组的后台回滚（launchd 杀整组也杀不到它）。
# 怎么跑：release_now.sh source 进来用；测试见 tools/test_release_guard.sh。
# 需要：tools/release_rollback.sh。标记文件 ${RELEASE_MARKER}（默认 ~/.pam/release-unverified），内容一行「主机 上一版SHA 本轮SHA」。
RELEASE_MARKER="${RELEASE_MARKER:-$HOME/.pam/release-unverified}"
GUARD_TOOLS="${GUARD_TOOLS:-$HOME/Documents/pam-muse-ref/tools}"

guard_mark()  { mkdir -p "$(dirname "$RELEASE_MARKER")"; echo "$1 $2 $3" > "$RELEASE_MARKER"; }
guard_clear() { rm -f "$RELEASE_MARKER"; }
# 后台回滚：perl setpgrp 新开进程组 + nohup，发版进程被 kickstart -k / bootout / pkill 杀掉后它照常跑完
guard_spawn_rollback() {
  local host prev head; read -r host prev head < "$RELEASE_MARKER" || return 0
  [[ -n "$prev" ]] || { echo "RELEASE_FAILED $(date '+%F %T') ${1}，但没有上一版可回滚（${RELEASE_MARKER}）" >&2; return 0; }
  RELEASE_MARKER="$RELEASE_MARKER" nohup perl -e 'setpgrp; exec @ARGV' bash "$GUARD_TOOLS/release_rollback.sh" "$host" "$prev" "$head" "$1" >/dev/null 2>&1 &
  echo "RELEASE_FAILED $(date '+%F %T') ${1}：后台回滚到 ${prev:0:8}（pid $!，结果看 release.log 的 ROLLBACK 行）" >&2
}
# EXIT trap 里调：正常结束（标记已清）什么也不做
guard_on_exit() { [[ -f "$RELEASE_MARKER" ]] && guard_spawn_rollback "发版在部署后、探针通过前中断（${1:-退出}）"; return 0; }
