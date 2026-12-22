#!/bin/bash
# daheng 上 ~/pam-merge0393/run_android.sh <标签>：在独立 git 检出 ~/pam-merge0393/repo 跑 testCnDebugUnitTest + cn/global debug assemble，结果写 logs/android-<标签>.log
set -uo pipefail
R=~/pam-merge0393/repo; L=~/pam-merge0393/logs; mkdir -p $L
exec 9>~/pam-merge0393/android.lock; flock -n 9 || { echo "android 已有一次在跑"; exit 3; }
TAG=$1; LOG=$L/android-$TAG.log
B=~/android-build
export JAVA_HOME=$B/jdk-21 ANDROID_HOME=$B/sdk ANDROID_SDK_ROOT=$B/sdk GRADLE_USER_HOME=$B/gradle-home PAM_KEYSTORE=$B/debug.keystore CUDA_VISIBLE_DEVICES=
export PATH=$JAVA_HOME/bin:/usr/bin:/bin
cd $R
PAM_BUILD=$(( ($(git log -1 --format=%ct) - 1767225600) / 60 ))
cd android && chmod +x gradlew
{ echo "# $(date '+%F %T') HEAD=$(git -C $R rev-parse HEAD) pamBuild=$PAM_BUILD"
  nice -n 10 ./gradlew --console=plain :app:testCnDebugUnitTest :app:assembleCnDebug :app:assembleGlobalDebug -PpamBuild=$PAM_BUILD
  rc=$?
  python3 - <<'PY'
import glob, xml.etree.ElementTree as E
t=f=e=s=0
for p in glob.glob('app/build/test-results/testCnDebugUnitTest/*.xml'):
    r=E.parse(p).getroot(); t+=int(r.get('tests',0)); f+=int(r.get('failures',0)); e+=int(r.get('errors',0)); s+=int(r.get('skipped',0))
print(f"# 单测 tests={t} failures={f} errors={e} skipped={s}")
PY
  ls -la app/build/outputs/apk/*/debug/*.apk 2>/dev/null
  echo "# android rc=$rc $(date '+%F %T')"
  [ $rc = 0 ] && git -C $R rev-parse HEAD > ~/pam-merge0393/PASSED-android
  exit $rc
} > $LOG 2>&1
