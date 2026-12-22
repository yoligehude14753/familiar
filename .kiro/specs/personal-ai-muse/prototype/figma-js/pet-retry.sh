#!/bin/sh
# 干什么：遇 429 时按间隔重试 pet-run.sh，直到每个参数都拿到 out/<名>-result.json
# 怎么跑：sh pet-retry.sh pet-b2 pet-c（间隔 WAIT 秒，默认 240，最多 TRIES 轮，默认 6）
cd "$(dirname "$0")"
for n in "$@"; do rm -f "out/$n-result.json"; done
i=0
while [ $i -lt "${TRIES:-6}" ]; do
  left=0
  for n in "$@"; do [ -f "out/$n-result.json" ] && continue; sh pet-run.sh "$n" >/dev/null 2>&1; [ -f "out/$n-result.json" ] || left=1; done
  [ $left = 0 ] && { echo ALL-OK; exit 0; }
  i=$((i+1)); sleep "${WAIT:-240}"
done
echo GAVE-UP
