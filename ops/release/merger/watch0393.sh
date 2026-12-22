#!/bin/bash
# 每 5 分钟跑一次 ready0393.sh；有分支满足「gitee 有、worktree 干净且与 gitee 同一提交（或无 worktree）、最后提交超过 5 分钟」时打印 READY 后退出
while :; do
  out=$(bash ~/Documents/pam-muse-ref/status/batch-release/ready0393.sh)
  echo "$(date '+%T') ---"; echo "$out"
  r=$(echo "$out" | awk '{
    sha=$2; age=$4; sub("距今=","",age); sub("m","",age)
    ok=(age+0>=5)
    if ($5=="wt=无") { if (ok) print; next }
    d=$6; sub("dirty=","",d); l=$7; sub("local=","",l); sub(/\(.*/,"",l)
    if (ok && d=="0" && l==sha) print
  }')
  [ -n "$r" ] && { echo "READY"; echo "$r"; exit 0; }
  sleep 300
done
