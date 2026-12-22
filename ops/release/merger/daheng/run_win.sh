#!/bin/bash
# daheng 上 ~/pam-merge0393/run_win.sh <标签>：在 ~/pam-merge0393/repo/windows 跑 npm test，再照 release_daheng_build.sh 的 build_windows 打 zh/en 两个包（需先跑完 run_web.sh 出 web/dist、dist-en），产物 ~/pam-merge0393/win-<标签>/
set -uo pipefail
R=~/pam-merge0393/repo; L=~/pam-merge0393/logs; B=$HOME/pam-android-build; mkdir -p $L
exec 9>~/pam-merge0393/win.lock; flock -n 9 || { echo "win 已有一次在跑"; exit 3; }
TAG=$1; LOG=$L/win-$TAG.log; OUT=~/pam-merge0393/win-$TAG
export PATH="$B/tools/wine/bin:$B/tools/node/bin:/usr/bin:/usr/local/bin:/bin" WINEPREFIX="$B/wineprefix" WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml=" CUDA_VISIBLE_DEVICES=""
export ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/ ELECTRON_BUILDER_BINARIES_MIRROR=https://npmmirror.com/mirrors/electron-builder-binaries/
unset DISPLAY CI GITHUB_ACTIONS
cd $R
export PAM_BUILD=$(( ($(git log -1 --format=%ct) - 1767225600) / 60 )) PAM_BOOTSTRAP=""
cd windows
{ echo "# $(date '+%F %T') HEAD=$(git -C $R rev-parse HEAD) node=$(node -v) build=$PAM_BUILD"
  rc=0
  h=$(sha1sum package-lock.json | cut -d' ' -f1)
  if [[ "$(cat node_modules/.lockhash 2>/dev/null)" != "$h" ]]; then
    npm ci --no-audit --no-fund --registry=https://registry.npmmirror.com && echo "$h" > node_modules/.lockhash || { echo "# npm ci 失败"; echo "# win rc=7"; exit 7; }
  fi
  echo "# electron $(node -p "require('electron/package.json').version")"
  rm -f resources/build-info.json  # 上一次构建留下的产物（git 忽略），先清掉，测试不该受它影响
  npm test || { echo "# npm test 失败"; rc=1; }
  rm -rf "$OUT"; mkdir -p "$OUT"
  for loc in zh en; do
    node scripts/build_win.mjs --locale "$loc" --out "$OUT/windows-$loc.exe" || { echo "# build $loc 失败"; rc=2; break; }
    LC_ALL=C grep -a -q -F "\"build\": $PAM_BUILD," release/win-unpacked/resources/app.asar || { echo "# windows-$loc app.asar build 号不对"; rc=2; break; }
    python3 -c "import sys;b=open(sys.argv[1],'rb').read();sys.exit(0 if b[:2]==b'MZ' and len(b)>20<<20 else 1)" "$OUT/windows-$loc.exe" || { echo "# windows-$loc.exe 不是 MZ 或小于 20MB"; rc=2; break; }
  done
  ls -la "$OUT"
  echo "# win rc=$rc $(date '+%F %T')"
  [ $rc = 0 ] && git -C $R rev-parse HEAD > ~/pam-merge0393/PASSED-win
  exit $rc
} > $LOG 2>&1
