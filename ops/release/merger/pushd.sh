#!/bin/bash
# 推到 daheng 的 m0393 并确认对象已在
H=$1
for i in 1 2 3; do
  GIT_SSH_COMMAND="ssh -o ControlPath=none -o ConnectTimeout=10" perl -e 'alarm 120; exec @ARGV' git push -q -f ssh://ai@192.168.199.118/home/ai/pam-merge0393/repo "$H:refs/heads/m0393" 2>/dev/null
  if ssh -o ControlPath=none ai@192.168.199.118 "cd ~/pam-merge0393/repo && git cat-file -e $H" </dev/null; then echo "pushed $H"; exit 0; fi
  sleep 3
done
echo "push FAILED $H"; exit 1
