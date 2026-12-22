#!/bin/bash
# 干什么：把一条功能分支放进合并队列（~/.pam/merge-queue/<分支>，内容=提交标题），守护进程 dev.yoli.familiar-merge-queue 1 分钟内取走跑 merge_gate。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/enqueue.sh <分支> ["提交标题"]（给标题 = squash 成一个提交）；结果看 ~/.pam/merge-queue/<分支>.result，被退回修好后重新入队。
# 需要：分支已提交（本地或 origin 都行）。重复入队同一分支只更新标题，不重复排队；正在跑的那条不受影响，跑完会再跑一次新入队的。
set -euo pipefail
QUEUE="${QUEUE:-$HOME/.pam/merge-queue}"
BRANCH="${1:?用法: enqueue.sh <分支> [\"提交标题\"]}"
TITLE="${2:-}"
SRC_REPO="${SRC_REPO:-$HOME/Documents/personal-ai-muse}"
[[ "$BRANCH" != main && "$BRANCH" != */../* && "$BRANCH" != ../* && "$BRANCH" != .* ]] || { echo "分支名不合法：$BRANCH" >&2; exit 2; }
git -C "$SRC_REPO" rev-parse -q --verify "refs/heads/$BRANCH" >/dev/null \
  || git -C "$SRC_REPO" rev-parse -q --verify "refs/remotes/origin/$BRANCH" >/dev/null \
  || { echo "主仓库 $SRC_REPO 里找不到分支 ${BRANCH}（本地或 origin/）" >&2; exit 2; }
F="$QUEUE/$BRANCH"
mkdir -p "$(dirname "$F")"
# 已在队列里：只改标题，保留原入队时间（不插队也不掉队）
if [[ -f "$F" ]]; then T=$(stat -f %m "$F"); printf '%s\n' "$TITLE" > "$F"; touch -t "$(date -r "$T" '+%Y%m%d%H%M.%S')" "$F"; echo "已在队列中，更新标题：$BRANCH"
else printf '%s\n' "$TITLE" > "$F"; rm -f "$F.result"; echo "已入队：$BRANCH"; fi
PAM_EVENT_SOURCE=enqueue "$(dirname "$0")/dev_event.sh" enqueued "$BRANCH" title="$TITLE"
N=$(find "$QUEUE" -type f ! -name '*.result' ! -name '*.log' ! -name "*.running" ! -name "*.retries" ! -name "*.dryrun" ! -name '.*' | wc -l | tr -d ' ')
R=$(find "$QUEUE" -type f -name '*.running' | sed "s#^$QUEUE/##; s#\.running\$##")
echo "队列 ${N} 条${R:+；正在跑：$R}；结果：$F.result"
