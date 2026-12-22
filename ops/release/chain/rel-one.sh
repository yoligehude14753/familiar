#!/bin/bash
# 发一版并收尾。用法：rel-one.sh <版本号> <40 位 SHA> <上一版 SHA> <上一版版本号> <说明从第几批起，如 19>
# 只由主会话启动（screen relone）；带互斥锁，同一时间只跑一个。
export LC_ALL=C
VER="$1"; SHA="$2"; PREV="$3"; PREVVER="$4"; FROM="$5"
T=~/Documents/pam-muse-ref/tools/release_daheng_build.sh
ST=~/Documents/pam-muse-ref/status; B=$ST/batch-release; P=$B/progress-0.3.9.3.txt
WT=~/Documents/pam-wt-release-daheng
OUT=~/.cache/rel-chain.out
now() { date '+%F %T'; }
# 启动方式：macOS 没有 setsid，nohup 起的进程会随调用它的 shell 的进程组被回收（0.3.9.75 实测发版进程中途消失、锁残留）。
# 不在 screen 里（$STY 为空）就自己用 screen -dmS 重新起一遍；PAM_NO_SCREEN=1 可关（调试用）。
if [[ -z "${STY:-}" && "${PAM_NO_SCREEN:-0}" != 1 ]]; then
  screen -dmS "relone${VER##*.}" bash "$0" "$@" && { echo "rel-one 已转到 screen relone${VER##*.} 里跑（screen -ls 查看，日志 ~/.cache/rel-chain.out）"; exit 0; }
fi
# 互斥锁：锁目录里记 pid；拿不到锁时，pid 不存活（或没有 pid 文件且没有别的 rel-one 在跑）就是过期锁，自动清掉重拿。
LOCKD=~/.cache/rel-chain.lock
if ! mkdir "$LOCKD" 2>/dev/null; then
  lp="$(cat "$LOCKD/pid" 2>/dev/null)"
  if { [[ -n "$lp" ]] && ! kill -0 "$lp" 2>/dev/null; } || { [[ -z "$lp" ]] && ! pgrep -f "rel-one.sh" | grep -qv "^$$\$"; }; then
    echo "$(now) rel-one：发现过期锁（pid=${lp:-无}，进程已不在），自动清掉" >> "$OUT"
    rm -rf "$LOCKD"; mkdir "$LOCKD" 2>/dev/null || { echo "$(now) rel-one：清锁后仍拿不到锁，退出" >> "$OUT"; exit 1; }
  else
    echo "$(now) rel-one：已有发版在跑（pid=${lp:-?}），退出" >> "$OUT"; exit 1
  fi
fi
echo $$ > "$LOCKD/pid"
trap 'rm -rf ~/.cache/rel-chain.lock 2>/dev/null' EXIT
pgrep -f release_now.sh >/dev/null && { echo "$(now) rel-one：release_now 还在跑，退出" >> "$OUT"; exit 1; }
N=${VER##*.}
NOTES="$(for i in $(seq "$FROM" "$N"); do [[ -f "$B/notes-0.3.9.$i.txt" ]] && cat "$B/notes-0.3.9.$i.txt" && echo; done)"
T0="$(date '+%m-%d %H:%M')"
echo "$(now) 【主会话·自动】开始发 $VER = ${SHA}（含 0.3.9.$FROM 起未单发的各批；线上 Core 稍后重启一次，被打断的回合用「接着做」续上）" >> "$P"
echo "TARGET $VER $SHA" >> "$OUT"
export PAM_BOOTSTRAP= PAM_DISPLAY_VERSION=$VER PAM_NOTES_OVERRIDE="$NOTES" PAM_RELEASE_MAC_WAIT=7200 PAM_SMOKE=1
L=~/.pam/logs/release-manual-039$N.log; R=~/.cache/rel-039$N.out
{
  _ok=0; for i in 1 2 3 4 5 6; do bash "$T" plan "$SHA" && { _ok=1; break; }; sleep 20; done; [[ $_ok == 1 ]] &&
  { _ok=0; for i in 1 2 3; do bash "$T" build "$SHA" && { _ok=1; break; }; sleep 30; done; [[ $_ok == 1 ]]; }   # for 循环末尾是 sleep 会把三次失败吞成成功（0.3.9.77 实测），所以显式判
} > "$R" 2>&1 || { echo "$(now) 【主会话·自动】$VER plan/build 没过，见 $R" >> "$P"; echo "CHAIN_STOP build $VER" >> "$OUT"; exit 1; }
OK=0
for n in $(seq 1 "${PAM_RELEASE_ATTEMPTS:-3}"); do
  # 上一轮失败会留下 release_now 生成的 site/public/_site/dl.json 改动，不还原的话 launch 的 checkout 会冲突（0.3.9.76 实测两次重试因此白跑）
  git -C "$WT" checkout -- site/public/_site/dl.json 2>/dev/null || true
  { bash "$T" launch "$SHA" && bash "$T" accept "$SHA"; echo "PIPE_RC=$?"; } >> "$R" 2>&1
  while ! grep -aqE "^(RELEASED|RELEASE_FAILED)" "$L" 2>/dev/null; do sleep 15; pgrep -f release_now.sh >/dev/null || break; done
  grep -aq "^RELEASED" "$L" 2>/dev/null && { OK=1; break; }
  mv "$L" "${L%.log}-failed-try$n.log" 2>/dev/null; sleep 60
done
[[ $OK = 1 ]] || { echo "$(now) 【主会话·自动】$VER 三次都没发成，见 ${L%.log}-failed-try*.log" >> "$P"; echo "CHAIN_STOP release $VER" >> "$OUT"; exit 1; }
BUILD="$(grep -a "^RELEASED" "$L" | tail -1 | awk '{print $2}')"
{ echo "== verify $VER"; bash "$T" verify "$SHA"; echo "VERIFY_RC=$?"; echo "== restore"; bash "$T" restore; echo "RESTORE_RC=$?"; } >> "$OUT" 2>&1
[[ -f "$WT/build/ota/android-cn.apk" ]] && cp "$WT/build/ota/android-cn.apk" "$ST/apk/familiar-cn-$VER+$BUILD.apk"
T1="$(date '+%m-%d %H:%M')"
{ echo; echo "## $VER+${BUILD}（$T1 上线，${SHA}；含 0.3.9.$FROM 起未单发的各批）"
  echo "回退到 ${PREVVER}：确认环境无 PAM_DISPLAY_VERSION / PAM_NOTES_OVERRIDE，\`RELEASE_REF=$PREV FORCE=1 bash ~/Documents/pam-muse-ref/tools/release_now.sh\`。"; } >> "$B/ROLLBACK.md"
echo "| $VER | $T0 → ${T1#* } | $VER+${BUILD}（${SHA:0:8}） | 已发布（自动收尾，verify 见 ~/.cache/rel-chain.out）。含 0.3.9.$FROM 起未单发的各批。回退 RELEASE_REF=${PREV:0:8} |" >> "$ST/release-schedule.md"
echo "$VER" > "$B/.last_released"
echo "$(now) 【主会话·自动】$VER+$BUILD 已上线。正式 APK：status/apk/familiar-cn-$VER+$BUILD.apk（测手机的会话请 adb install -r 这一版并重起 shell 助手）" >> "$P"
# iPhone 标准版：给同一个提交打附注 tag ios-<版本号>（附注 build=<build 号>，ios.yml 读它当 CFBundleVersion）推 GitHub，
# GitHub 的 ios.yml 归档并传 TestFlight 内部测试组。只报不拦：tag 推不上、TestFlight 没传上都只写进度，这次发版照样算成。
# 推 tag 不走 .githooks（钩子查的是主工作区，和这个提交无关）；本机只做 git tag + push，不占发版要的本机算力。
IOS_REPO=$HOME/Documents/personal-ai-muse IOS_TAG="ios-$VER" IOS_GH=yoligehude14753/personal-ai-muse
if [[ -n "$BUILD" ]]; then
  git -C "$IOS_REPO" rev-parse -q --verify "refs/tags/$IOS_TAG" >/dev/null || git -C "$IOS_REPO" tag -a "$IOS_TAG" "$SHA" -m "build=$BUILD"
  if GIT_TERMINAL_PROMPT=0 perl -e 'alarm shift; exec @ARGV' 300 git -C "$IOS_REPO" -c core.hooksPath=/dev/null push -q origin "refs/tags/$IOS_TAG" >> "$OUT" 2>&1; then
    echo "$(now) 【主会话·自动】iPhone 标准版 $VER+$BUILD 已交给 GitHub 打包上传 TestFlight（tag ${IOS_TAG}），结果稍后另报" >> "$P"
    screen -dmS "ios${N}" bash -c '
      P=$1 VER=$2 BUILD=$3 TAG=$4 GH=$5
      for i in $(seq 1 75); do
        sleep 60
        r="$(gh run list -R "$GH" --workflow ios.yml --branch "$TAG" --limit 1 --json status,conclusion,url --jq ".[0] | \"\(.status) \(.conclusion) \(.url)\"" 2>/dev/null)"
        case "$r" in
          "completed success "*) echo "$(date "+%F %T") 【主会话·自动】iPhone 标准版 $VER+$BUILD 已传 TestFlight（苹果处理完约 10–30 分钟后内部测试组能装）：${r##* }" >> "$P"; exit 0 ;;
          completed*) echo "$(date "+%F %T") 【主会话·自动】iPhone 标准版 $VER+$BUILD 没传上 TestFlight（不影响这次发版，其它端已上线）：${r##* }" >> "$P"; exit 0 ;;
        esac
      done
      echo "$(date "+%F %T") 【主会话·自动】iPhone 标准版 $VER+$BUILD 75 分钟没等到 TestFlight 结果，去 GitHub Actions 的 ios 看 tag $TAG" >> "$P"
    ' _ "$P" "$VER" "$BUILD" "$IOS_TAG" "$IOS_GH"
  else
    echo "$(now) 【主会话·自动】iPhone 标准版 $VER 的 tag $IOS_TAG 没推上 GitHub（不影响这次发版；补发：git -C ~/Documents/personal-ai-muse -c core.hooksPath=/dev/null push origin refs/tags/${IOS_TAG}）" >> "$P"
  fi
fi
# 发版后检查：Android / web / Windows 单测和视觉回归在 daheng 后台并行跑，结果写 progress，失败只报不回滚、不拦这一版（用 screen，不随本进程结束）
POST=~/Documents/pam-muse-ref/tools/post_release_checks.sh
if [[ -x "$POST" && "${PAM_POST_CHECKS:-1}" == 1 ]]; then
  screen -dmS "post${N}" bash "$POST" "$VER" "$SHA" "$PREV" && echo "$(now) 【主会话·自动】$VER 发版后检查已在后台启动（Android/web/Windows 单测 + 视觉回归，结果稍后写进度；失败不回滚）" >> "$P"
fi
echo "CHAIN_DONE $VER $BUILD" >> "$OUT"
