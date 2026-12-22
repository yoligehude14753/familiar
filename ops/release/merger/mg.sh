#!/bin/bash
# mg.sh <包名> <sha>：合进 pam-wt-0393fixes；CHANGELOG 两留；代码冲突就 abort 并列出文件
cd ~/Documents/pam-wt-0393fixes || exit 9
p=$1; s=$2
git fetch -q gitee "claude/t-$p" 2>/dev/null
git cat-file -e "$s^{commit}" 2>/dev/null || { echo "NOSHA $p $s"; exit 3; }
git merge-base --is-ancestor "$s" HEAD && { echo "ALREADY $p $s"; exit 0; }
git merge --no-ff -m "merge: claude/t-$p @ ${s:0:9}" "$s" >/tmp/mg.out 2>&1
u=$(git diff --name-only --diff-filter=U)
if [ -n "$u" ]; then
  code=$(echo "$u" | grep -v '^CHANGELOG.md$')
  if [ -n "$code" ]; then echo "CONFLICT $p: $(echo $code)"; exit 2; fi
  python3 /tmp/clboth.py CHANGELOG.md && python3 /tmp/cldedup.py CHANGELOG.md >/dev/null && git add CHANGELOG.md && git commit -q --no-edit || { echo "CLFAIL"; exit 4; }
fi
grep -q fatal /tmp/mg.out && { cat /tmp/mg.out; exit 5; }
echo "MERGED $p $s -> $(git rev-parse --short HEAD)"
git diff --name-only HEAD^1 HEAD | sed 's/^/  /' | head -60
