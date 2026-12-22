#!/bin/bash
# 干什么：把本机 ~/Documents/personal-ai-muse 的 main 推到 GitHub origin main（GitHub 只做备份；合并和发版都用本机 main）。推成功顺手更新本机 origin/main。
# 怎么跑：LaunchAgent dev.yoli.familiar-main-sync 每分钟跑（install_agent.sh dev.yoli.familiar-main-sync）；手动：bash ~/Documents/pam-muse-ref/tools/main_sync.sh。
# 需要：~/.pam/gh-token（release_env.sh 读）。推失败只记一行日志，下一分钟再推，不影响合并。
set -uo pipefail
REPO="${REPO:-$HOME/Documents/personal-ai-muse}"
LOG="${LOG:-$HOME/.pam/logs/main-sync.log}"
TOOLS="$HOME/Documents/pam-muse-ref/tools"
[[ -f "$TOOLS/release_env.sh" ]] && source "$TOOLS/release_env.sh" >/dev/null 2>&1
[[ -n "${PAM_SYNC_LOCKED:-}" ]] || PAM_SYNC_LOCKED=1 exec lockf -s -t 0 /tmp/pam-main-sync.lock bash "$0" "$@"   # 上一次还在推就退出
cd "$REPO" || exit 1
LOCAL="$(git rev-parse refs/heads/main)"
[[ "$(git rev-parse -q --verify refs/remotes/origin/main)" == "$LOCAL" ]] && exit 0   # 已同步
# 闸门自己推的那一路：pre-push 钩子放行（PAM_MERGE_GATE=1 + 跳过编译检查，提交已各自过过闸门）
if out="$(PAM_MERGE_GATE=1 PAM_SKIP_PREPUSH=1 "$TOOLS/with_timeout.sh" 120 git push -q origin "$LOCAL:refs/heads/main" 2>&1)"; then
  git update-ref refs/remotes/origin/main "$LOCAL"
  echo "$(date '+%F %T') SYNC_OK main → origin ${LOCAL:0:8}" >> "$LOG"
else
  echo "$(date '+%F %T') SYNC_FAIL ${LOCAL:0:8}：$(tail -1 <<< "$out")" >> "$LOG"
fi
exit 0
