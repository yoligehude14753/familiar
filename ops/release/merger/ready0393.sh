#!/bin/bash
# 列出 gitee 上 claude/fix-0392-* / fix-0393-* 分支相对合并分支还没合的提交数、对应本机 worktree 是否干净、最后提交距今分钟数
cd ~/Documents/pam-wt-0393fixes || exit 1
perl -e 'alarm 120; exec @ARGV' git fetch -q gitee --prune 2>/dev/null
now=$(date +%s)
wt=$(git worktree list --porcelain | awk '/^worktree /{w=$2} /^branch /{sub("refs/heads/","",$2); print $2" "w}')
for r in $(git for-each-ref --format='%(refname:short)' 'refs/remotes/gitee/claude/fix-0392-*' 'refs/remotes/gitee/claude/fix-0393-*' 'refs/remotes/gitee/claude/fix-0394-*' 'refs/remotes/gitee/claude/fix-0395-*' 'refs/remotes/gitee/claude/fix-0396-*' 'refs/remotes/gitee/claude/fix-0397-*' 'refs/remotes/gitee/claude/fix-0398-*' 'refs/remotes/gitee/claude/fix-0398-*' 'refs/remotes/gitee/claude/hotfix-share-relay-hibernate'); do
  b=${r#gitee/}
  n=$(git rev-list --count HEAD..$r)
  [ "$n" = 0 ] && continue
  ct=$(git log -1 --format=%ct $r); age=$(( (now-ct)/60 ))
  w=$(echo "$wt" | awk -v b="$b" '$1==b{print $2}')
  if [ -n "$w" ]; then
    d=$(git -C "$w" status --porcelain | wc -l | tr -d ' '); lh=$(git -C "$w" rev-parse --short HEAD); lct=$(git -C "$w" log -1 --format=%ct); lage=$(( (now-lct)/60 ))
    ws="wt=$(basename $w) dirty=$d local=$lh(${lage}m)"
  else ws="wt=无"; fi
  echo "$b $(git rev-parse --short $r) 新提交=$n 距今=${age}m $ws"
done
