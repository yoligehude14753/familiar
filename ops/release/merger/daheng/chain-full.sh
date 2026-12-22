#!/bin/bash
# chain-full.sh <标签> <VA 0/1> <WIN 0/1> [模式 gate|post|all]：整批检查，完成写 logs/<标签>.done
#   gate（默认）：发版前闸门，只跑 Core 全量 pytest（发版必须过）。编译打包由发版的 release_daheng_build 做，不在这里重复。
#   post        ：发版后检查，Android 单测+两渠道包、web（tsc/单测/build/截图）、Windows（WIN=1：npm test+打包）、visual_all（VA=1）；不拦发版，由 post_release_checks.sh 汇总报告。
#   all         ：以上全跑（旧行为，需要整批严查时用）。
TAG=$1; VA=${2:-0}; WIN=${3:-0}; MODE=${4:-gate}
cd ~/pam-merge0393
if [ "$MODE" = gate ] || [ "$MODE" = all ]; then
  (ulimit -n 8192; bash run_core.sh $TAG) &
fi
if [ "$MODE" = post ] || [ "$MODE" = all ]; then
  bash run_android.sh $TAG &
  bash run_web.sh $TAG
  [ "$WIN" = 1 ] && bash run_win.sh $TAG &
  if [ "$VA" = 1 ]; then
    (cd repo/web && PATH=$HOME/pam-android-build/tools/node/bin:$PATH PW=$HOME/codex-echo-demo-v0210/desktop/node_modules/playwright-core CHROME=/usr/bin/chromium-browser BUILD=0 bash test/visual_all.sh /tmp/va-$TAG > ~/pam-merge0393/logs/va-$TAG.log 2>&1; echo "VA rc=$?" >> ~/pam-merge0393/logs/va-$TAG.log)
  fi
fi
wait
echo ALLDONE > ~/pam-merge0393/logs/$TAG.done
