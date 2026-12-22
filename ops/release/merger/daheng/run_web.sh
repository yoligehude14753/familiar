#!/bin/bash
# daheng 上 ~/pam-merge0393/run_web.sh <标签>：tsc、build:zh/en、web/test/run_all.sh（有 desktop-shot/layout-shot 时也跑），结果写 logs/web-<标签>.log
set -uo pipefail
R=~/pam-merge0393/repo; L=~/pam-merge0393/logs; mkdir -p $L
exec 9>~/pam-merge0393/web.lock; flock -n 9 || { echo "web 已有一次在跑"; exit 3; }
TAG=$1; LOG=$L/web-$TAG.log
export PATH="$HOME/pam-android-build/tools/node/bin:/usr/bin:/usr/local/bin:/bin" npm_config_registry=https://registry.npmmirror.com
export CHROME=$HOME/.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell CUDA_VISIBLE_DEVICES=""
cd $R/web
RC=0
step() { local n=$1; shift; local t=$(date +%s); if "$@" > $L/web-$TAG-$n.log 2>&1; then echo "OK   $n $(( $(date +%s)-t ))s"; else echo "FAIL $n $(( $(date +%s)-t ))s"; tail -30 $L/web-$TAG-$n.log; RC=1; fi; }
{ echo "# $(date '+%F %T') HEAD=$(git -C $R rev-parse HEAD) node=$(node -v)"
  h=$(sha256sum package-lock.json | cut -c1-16)
  if [ ! -f node_modules/.lock-$h ]; then
    src=$(ls -d ~/pam-remote-test/*/web/node_modules/.lock-$h 2>/dev/null | head -1)
    if [ -n "$src" ]; then rm -rf node_modules && cp -a "$(dirname "$src")" node_modules && echo "node_modules 拷自 $src"
    else step npm-ci bash -c "rm -rf node_modules && npm ci --no-audit --no-fund && touch node_modules/.lock-$h"; fi
  fi
  step tsc npx tsc -p tsconfig.json --noEmit
  step unit bash test/run_all.sh
  tail -1 $L/web-$TAG-unit.log
  step build-zh npm run -s build:zh
  step build-en npm run -s build:en
  if [ -f mock/desktop-shot.mjs ] || [ -f mock/layout-shot.mjs ]; then
    export PW=$HOME/codex-echo-demo-v0210/desktop/node_modules/playwright-core
    for p in 18981 18982 18983; do ss -ltn | grep -q ":$p " && { echo "FAIL 端口 $p 被占"; RC=1; }; done
    MP=()
    PORT=18981 node mock/server.mjs > $L/web-$TAG-mock-zh.log 2>&1 & MP+=($!)
    PORT=18982 MOCK_LANG=en node mock/server.mjs > $L/web-$TAG-mock-en.log 2>&1 & MP+=($!)
    PORT=18983 MOCK_APPROVAL=1 node mock/server.mjs > $L/web-$TAG-mock-ap.log 2>&1 & MP+=($!)
    echo "# mock PIDs ${MP[*]}"; sleep 3
    SHOTS=~/pam-merge0393/shots-$TAG; rm -rf $SHOTS
    [ -f mock/desktop-shot.mjs ] && CHROME=$HOME/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome CHROME=$HOME/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome MOCK_URL=http://127.0.0.1:18983/ step desktop-shot node mock/desktop-shot.mjs $SHOTS/desktop --check
    [ -f mock/layout-shot.mjs ] && CHROME=$HOME/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome CHROME=$HOME/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome MOCK_ZH_URL=http://127.0.0.1:18981/ MOCK_EN_URL=http://127.0.0.1:18982/ step layout-shot node mock/layout-shot.mjs $SHOTS/layout
    kill ${MP[*]} 2>/dev/null
    tail -2 $L/web-$TAG-desktop-shot.log $L/web-$TAG-layout-shot.log 2>/dev/null
  else echo "SKIP desktop-shot/layout-shot（分支里没有）"; fi
  echo "# web rc=$RC $(date '+%F %T')"
  [ $RC = 0 ] && git -C $R rev-parse HEAD > ~/pam-merge0393/PASSED-web
  exit $RC
} > $LOG 2>&1
