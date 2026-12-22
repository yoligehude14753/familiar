#!/bin/sh
# 干什么：用 codex exec 跑一个 Figma 提示文件；连续 RECONNECT_MAX 次网络重连就杀掉并重试，最多 RETRY 次
# 怎么跑：sh run-codex.sh <提示文件> <输出文件>
# 需要：已登录 figma MCP 的 codex CLI
PROMPT="$1"; OUT="$2"; RETRY=${RETRY:-3}; RECONNECT_MAX=${RECONNECT_MAX:-12}
cd /Users/yoligehude/Documents/personal-ai-muse || exit 1
i=1
while [ $i -le $RETRY ]; do
  codex exec --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox - < "$PROMPT" > "$OUT" 2>&1 &
  pid=$!
  while kill -0 $pid 2>/dev/null; do
    sleep 15
    n=$(tail -n $RECONNECT_MAX "$OUT" | grep -c "Reconnecting")
    if [ "$n" -ge "$RECONNECT_MAX" ]; then pkill -P $pid; kill $pid; echo "[run-codex] 网络中断，第 $i 次重试" >> "$OUT.retries"; break; fi
  done
  wait $pid 2>/dev/null
  grep -q "stream disconnected" "$OUT" || { grep -q "^tokens used" "$OUT" && exit 0; }
  i=$((i+1)); sleep 60
done
exit 1
