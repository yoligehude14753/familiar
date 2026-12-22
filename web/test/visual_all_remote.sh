#!/usr/bin/env bash
# 在远端机器（默认 daheng）跑 visual_all.sh：同步 web 源码，复用远端已装好的 node_modules，在远端构建、起 mock、截图，跑完把截图和报告拉回本机。
# 本机负载高或要和别的会话并行时用它；结果和本机跑 visual_all.sh 一样（同一套脚本、同一套 mock）。
# 用法：web/test/visual_all_remote.sh [本机输出目录] [-- visual_all / allpages-shot 的参数...]
#   例：web/test/visual_all_remote.sh ~/.cache/pamsmoke/visual-all/after
#       web/test/visual_all_remote.sh /tmp/v -- -- --grep=settings --vp=m390
# 环境：VA_HOST（默认 ai@192.168.199.118，不通换 daheng-cf）、VA_DIR（远端工作目录，默认 pam-visual-all）、
#       VA_NM（远端现成的 web/node_modules）、VA_PW（远端 playwright-core）、VA_CHROME（远端 Chromium）、VA_PORT（远端 mock 起始端口）
set -uo pipefail
WEB="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$WEB/screenshots/visual-all-remote}"; shift || true
[ "${1:-}" = "--" ] && shift
HOST=${VA_HOST:-ai@192.168.199.118}
DIR=${VA_DIR:-pam-visual-all}
NM=${VA_NM:-/home/ai/pam-fix0392-visual-web/web/node_modules}
PWR=${VA_PW:-/home/ai/codex-echo-demo-v0210/desktop/node_modules/playwright-core}
CHR=${VA_CHROME:-/usr/bin/chromium-browser}
PORT=${VA_PORT:-18961}
ARGS=$(printf ' %q' "$@")

ssh "$HOST" "mkdir -p $DIR/web $DIR/site" || { echo "连不上 $HOST"; exit 2; }
rsync -az --delete --exclude node_modules --exclude dist --exclude dist-en --exclude screenshots "$WEB/" "$HOST:$DIR/web/" || { echo "同步到 $HOST 失败"; exit 2; }
rsync -az "$WEB/../VERSION" "$HOST:$DIR/VERSION" || { echo "同步 VERSION 失败"; exit 2; } # vite.config.ts 读 ../VERSION
rsync -az --delete "$WEB/../site/public/" "$HOST:$DIR/site/public/" || { echo "同步 site/public 失败"; exit 2; } # visual-shot.mjs 截落地页
rc=0
ssh "$HOST" "set -e; cd $DIR/web && ln -sfn $NM node_modules
  export PATH=\$(ls -d \$HOME/.nvm/versions/node/*/bin | tail -1):\$PATH
  rm -rf \$HOME/$DIR/out
  PW=$PWR CHROME=$CHR VA_PORT=$PORT bash test/visual_all.sh \$HOME/$DIR/out$ARGS" || rc=$?
mkdir -p "$OUT"
rsync -az --delete "$HOST:$DIR/out/" "$OUT/" || echo "拉回结果失败（远端在 ~/$DIR/out）"
echo "远端 $HOST 跑完：退出码 ${rc}；截图与报告已拉回 $OUT"
exit $rc
