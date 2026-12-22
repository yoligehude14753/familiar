#!/bin/bash
# 干什么：盯 Familiar 发版前置——origin/main 出现目标提交（S5/S3/#462/S2 与灵感库 33 项）就退出，供主线会话被唤醒后立刻补验、发版。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/watch_release_ready.sh [基线sha]   （后台跑；GitHub 拉不到就每 60 s 再试，最多 3 小时）
# 需要：~/Documents/personal-ai-muse 主仓库；gh 可选（只用来补查 PR 状态，失败不影响）。
set -uo pipefail
REPO="${REPO:-$HOME/Documents/personal-ai-muse}"
BASE="${1:-$(git -C "$REPO" rev-parse origin/main)}"
WANT_PRS="${WANT_PRS:-445 446 449 462}"         # 这些 PR 号都出现在 main 的提交信息里，或者 gh 报 MERGED
INSP_RX="${INSP_RX:-showcase|灵感库.*33|33 *项|illustrative}"   # 灵感库 33 项那批的提交信息特征（Core 部分 afed3dd3 已在 main）
DEADLINE=$(( $(date +%s) + ${MAX_SEC:-10800} ))
cd "$REPO" || exit 2
last=""
while (( $(date +%s) < DEADLINE )); do
  git fetch -q origin 2>/dev/null || true
  head="$(git rev-parse origin/main)"
  if [[ "$head" != "$last" ]]; then
    last="$head"
    log="$(git log --format='%s' "$BASE..origin/main" 2>/dev/null)"
    missing=""
    for n in $WANT_PRS; do
      if ! grep -q "#$n\b" <<<"$log"; then
        st="$(gh pr view "$n" --repo yoligehude14753/personal-ai-muse --json state --jq .state 2>/dev/null || echo ?)"
        [[ "$st" == MERGED ]] || missing+=" #$n"
      fi
    done
    insp_new="$(git log --format='%h %s' "afed3dd3..origin/main" 2>/dev/null | grep -E -i "$INSP_RX" | head -3)"
    echo "$(date '+%H:%M:%S') main=${head:0:8} 缺:${missing:- 无} 灵感库新提交:${insp_new:-无}"
    if [[ -z "$missing" ]]; then
      echo "READY main=${head:0:8} 新提交:"; git log --oneline "$BASE..origin/main" | head -30
      exit 0
    fi
  fi
  sleep 60
done
echo "TIMEOUT main=${last:0:8}"; exit 1
