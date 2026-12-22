#!/bin/bash
# 干什么：发版后在 daheng 后台并行跑 Android 单测+两渠道包、web 单测/build/截图、Windows 单测+打包、视觉回归 VA（发版前闸门不再跑它们），
#         结果汇总写 progress：「【发版后检查】<版本> 全过」或「【发版后检查·失败】… 不回滚，只报告」。失败不回滚、不改线上，等主会话/合并员决定补修（走下一版）。
# 怎么跑：由 rel-one.sh 在 RELEASED 之后用 screen -dmS post<N> 起；手动：screen -dmS postN bash post_release_checks.sh <版本> <40 位 SHA> [上一版 SHA]
# 需要：合并员那台（PAM_MERGE_HOST，默认主机 profile 的 PAM_BUILD_HOST）~/pam-merge0393 里的 chain-full.sh（post 模式）与 run_*.sh；ssh 免密。VA 只在上一版..本版动了 web/ 时跑；上一版 SHA 不给就一律跑。
export LC_ALL=C
# 主机只有这一个来源；只拿 profile，不改本进程 PATH / ERR trap
PAM_ENV_PROFILE_ONLY=1 source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/release_env.sh"
VER="$1"; SHA="$2"; PREV="${3:-}"; N="${VER##*.}"
P=~/Documents/pam-muse-ref/status/batch-release/progress-0.3.9.3.txt
HOST="${PAM_MERGE_HOST:-$PAM_BUILD_HOST}"; TAG="p$N"
now() { date '+%F %T'; }
rs() { ssh -o BatchMode=yes -o ConnectTimeout=15 -o ControlPath=none "$HOST" "$@" </dev/null; }
say() { echo "$(now) $*" >> "$P"; }
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "用法：$0 <版本> <40 位 SHA> [上一版 SHA]"; exit 2; }

VA=1
if [[ -n "$PREV" ]] && git -C ~/Documents/pam-wt-release-daheng cat-file -e "$PREV" 2>/dev/null; then
  git -C ~/Documents/pam-wt-release-daheng diff --quiet "$PREV" "$SHA" -- web 2>/dev/null && VA=0
fi
say "【发版后检查】$VER 开始（daheng 后台并行：Android 单测 / web / Windows / VA=${VA}；不拦发版，失败只报告）"
# daheng 上的检出要在本版 SHA：对象已在（发版时送过）就切过去；别的整批检查在用锁时等它跑完（最多 40 分钟）
rs "cd ~/pam-merge0393/repo && git cat-file -e $SHA" || { say "【发版后检查·未跑】${VER}：daheng 检出里没有 ${SHA}（先 pushd.sh 送过去）"; exit 1; }
for i in $(seq 1 80); do
  rs "for l in android web win core; do flock -n ~/pam-merge0393/\$l.lock true || exit 1; done" && break
  sleep 30
done
rs "cd ~/pam-merge0393/repo && git checkout -q -f --detach $SHA && git rev-parse HEAD" | grep -q "$SHA" || { say "【发版后检查·未跑】${VER}：daheng 检出切不到 $SHA"; exit 1; }
rs "cd ~/pam-merge0393 && rm -f logs/$TAG.done && VA_DIR=pam-visual-all-release VA_PORT=19261 nohup bash chain-full.sh $TAG $VA 1 post > logs/chain-$TAG.out 2>&1 < /dev/null & sleep 1; echo started"
for i in $(seq 1 240); do
  rs "test -f ~/pam-merge0393/logs/$TAG.done" && break
  sleep 30
done
R="$(rs "cd ~/pam-merge0393/logs; echo A:\$(grep -a '^# android rc=' android-$TAG.log | tail -1); echo A1:\$(grep -a '^# 单测' android-$TAG.log | tail -1); echo W:\$(grep -a '^web 单测' web-$TAG.log | tail -1); echo WB:\$(grep -a '^# web rc=' web-$TAG.log | tail -1); echo N:\$(grep -a '^# win rc=' win-$TAG.log | tail -1); echo V:\$(grep -a '^VA rc=' va-$TAG.log | tail -1); grep -a '^FAIL' web-$TAG.log | head -5")"
echo "$R" > ~/.cache/post-$VER.out
fail=""
grep -q "^A:# android rc=0" <<<"$R" || fail="$fail android"
grep -q "^WB:# web rc=0" <<<"$R" || fail="$fail web"
grep -q "^N:# win rc=0" <<<"$R" || fail="$fail windows"
if [[ $VA == 1 ]]; then grep -q "^V:VA rc=0" <<<"$R" || fail="$fail 视觉回归"; fi
brief="$(grep -E '^(A1|W|V):' <<<"$R" | tr '\n' ' ')"
if [[ -z "$fail" ]]; then
  say "【发版后检查】$VER 全过：${brief}（日志 daheng ~/pam-merge0393/logs/*-$TAG.log）"
else
  say "【发版后检查·失败】${VER}：${fail# } 没过（${brief}）。已上线版本不回滚；日志 daheng ~/pam-merge0393/logs/*-$TAG.log，结果摘要 ~/.cache/post-$VER.out。主会话/合并员判断：测试问题补修进下一版，真缺陷才考虑回退。"
fi
