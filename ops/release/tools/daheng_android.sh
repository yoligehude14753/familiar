#!/bin/bash
# 名称保留（外部引用太多不重命名）：实际主机由 PAM_BUILD_PROFILE 决定（默认 heyi，见 ops/release/tools/release_env.sh）。
# 干什么：把当前 worktree 的 android/ + VERSION（git 跟踪文件 + 未提交改动 + 没被忽略的新文件）同步到远端 ~/pam-remote-android/<分支>/，在那里跑 Gradle（默认 Kotlin 编译两渠道 + cn 单测），日志与测试报告拉回 ~/.pam/logs/remote-android/<分支>-<时间>/。
# 怎么跑：在 worktree 里  ~/Documents/pam-muse-ref/tools/daheng_android.sh [--pull-apk] [Gradle 任务…]   例：daheng_android.sh assembleCnDebug --pull-apk
#         最后一行 REMOTE_ANDROID PASS|FAIL <秒>s <日志目录>，退出码 0/1。同一分支并发调用在远端 flock 排队，不同分支并行。
# 需要：本机 ssh 免密到 PAM_BUILD_HOST；远端 JDK/SDK 取 profile 的 PAM_REMOTE_JDK / PAM_ANDROID_SDK（heyi 实测 ~/jdk17 + ~/android-sdk），
#   gradle-home（可选，含 Maven 镜像 init 脚本）与 debug.keystore（可选，本机 ~/.android 那把）在 PAM_REMOTE_BUILD_ROOT 下有就用、没有就走 Gradle 默认。
#   不碰远端在跑的 pam-core / ~/.pam / 模型；CUDA_VISIBLE_DEVICES 置空，Gradle nice 10。
# ssh 代理：默认尊重 ~/.ssh/config；确需强制直连（跳过 ProxyJump / ControlMaster）时设 PAM_SSH_DIRECT=1（才加 -o ProxyCommand=none -o ProxyJump=none）。
set -uo pipefail
[[ "${PAM_SSH_DIRECT:-}" == 1 ]] && _PAM_DIRECT="-o ProxyCommand=none -o ProxyJump=none" || _PAM_DIRECT=""
# 主机与远端工具链路径默认只有这一个来源；只拿 profile，不改本进程 PATH / ERR trap。
# 降级：旁边没有 release_env.sh 时每一项都退回迁移前的默认值（老主机 / 远端 ~/android-build 下的 jdk-21 与 sdk），带 legacy-default 标记。
_release_env="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/release_env.sh"
if [[ -f "$_release_env" ]]; then PAM_ENV_PROFILE_ONLY=1 source "$_release_env"; fi

REMOTE_HOST="${REMOTE_HOST:-${PAM_BUILD_HOST:-ai@192.168.199.118}}"   # 尾值 legacy-default
DEFAULT_TASKS="${DEFAULT_TASKS:-:app:compileCnDebugKotlin :app:compileGlobalDebugKotlin :app:testCnDebugUnitTest}"
REMOTE_ROOT="${REMOTE_ROOT:-pam-remote-android}"               # 相对远端 ~；每个分支一个目录
REMOTE_BUILD="${REMOTE_BUILD:-${PAM_REMOTE_BUILD_ROOT:-android-build}}"   # 可选件（gradle-home / debug.keystore）所在的远端目录；JDK 与 SDK 单独取 profile；尾值 legacy-default（远端 ~ 下相对）
_PAM_JDK_REMOTE="${PAM_REMOTE_JDK:-\$HOME/android-build/jdk-21}"             # legacy-default：迁移前 daheng 的 jdk-21（\$HOME 留到远端展开）
_PAM_SDK_REMOTE="${PAM_ANDROID_SDK:-\$HOME/android-build/sdk}"              # legacy-default：迁移前 daheng 的 sdk
SYNC_PATHS="${SYNC_PATHS:-android VERSION ops/variants.json core/tests/data core/src/pam/data proto}"    # 构建只读这些（build.gradle.kts 读 ../VERSION；NoiseVectorTest 读 core/tests/data）
SYNC_EXCLUDE="${SYNC_EXCLUDE:-^android/(screenshots|mock)/}"   # 构建不读的大目录，按正则排除
LOCAL_LOGS="${LOCAL_LOGS:-$HOME/.pam/logs/remote-android}"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ControlMaster=no -o ControlPath=none $_PAM_DIRECT)
ssh() { command /usr/bin/ssh "${SSH_OPTS[@]}" "$@"; }

PULL_APK=false; TASKS=()
for a in "$@"; do case "$a" in --pull-apk) PULL_APK=true ;; -h|--help) sed -n 2,6p "$0"; exit 0 ;; *) TASKS+=("$a") ;; esac; done
[ ${#TASKS[@]} -gt 0 ] || read -r -a TASKS <<<"$DEFAULT_TASKS"

REPO="$(git rev-parse --show-toplevel 2>/dev/null)" || { echo "不在 git 仓库里"; exit 2; }
BRANCH="$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || echo detached)"
# 游离 HEAD（发版 worktree、合并员的校验 worktree 等）原来都落到同一个远端目录 HEAD：互相抢锁。改成按 worktree 目录名分开（同 remote_test.sh）。
if [ "$BRANCH" = "HEAD" ] || [ "$BRANCH" = "detached" ]; then BRANCH="detached-$(basename "$REPO")"; fi
SLUG="$(printf %s "$BRANCH" | tr -c 'A-Za-z0-9._-' '-' | cut -c1-60)"
REMOTE_DIR="$REMOTE_ROOT/$SLUG"
# pamBuild 与 ops/verify_build.sh、CI 同式：HEAD 提交时间推导，同一 SHA 恒得同一号（命中 build cache）
PAM_BUILD=$(( ($(git -C "$REPO" log -1 --format=%ct) - 1767225600) / 60 )); [ "$PAM_BUILD" -gt 0 ] || PAM_BUILD=1
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$LOCAL_LOGS/$SLUG-$STAMP"; mkdir -p "$OUT"
T0=$(date +%s)
finish() {  # finish <rc> <说明>
  local s=$(( $(date +%s)-T0 ))
  [ -n "${2:-}" ] && echo "$2"
  [ "$1" = 0 ] && echo "REMOTE_ANDROID PASS ${s}s $OUT" || echo "REMOTE_ANDROID FAIL ${s}s $OUT"
  exit "$([ "$1" = 0 ] && echo 0 || echo 1)"
}
echo "分支 $BRANCH @ $(git -C "$REPO" rev-parse --short HEAD) → $REMOTE_HOST:~/$REMOTE_DIR  任务：${TASKS[*]}  pamBuild=$PAM_BUILD"

# 0. 远端分支锁：一条 ssh 持有 flock 直到本脚本退出（同步 + 构建 + 拉回都在锁内，同一分支串行）
mkfifo "$OUT/.lock.fifo"
#    本机每 20s 心跳一次；本机被杀、断网时远端 90s 收不到心跳就放锁（ssh 断了远端进程不一定退出）
ssh "$REMOTE_HOST" "mkdir -p ~/$REMOTE_ROOT && exec 9>~/$REMOTE_ROOT/.$SLUG.lock && flock 9 && echo LOCKED && while read -r -t 90 _; do :; done" \
  < "$OUT/.lock.fifo" > "$OUT/lock.log" 2>&1 & LOCK_PID=$!
exec 7> "$OUT/.lock.fifo"
(while kill -0 $$ 2>/dev/null; do echo hb || exit; sleep 20 >/dev/null 7>&-; done) >&7 2>/dev/null & HB_PID=$!
trap 'kill $HB_PID 2>/dev/null; exec 7>&- 2>/dev/null; rm -f "$OUT/.lock.fifo"' EXIT
n=0
until grep -q LOCKED "$OUT/lock.log" 2>/dev/null; do
  kill -0 "$LOCK_PID" 2>/dev/null || finish 1 "ssh 不通：$(tail -2 "$OUT/lock.log")"
  [ $n = 3 ] && echo "同一分支另有一次在跑，排队等远端锁 …"
  n=$((n+1)); sleep 1
done

# 1. 同步：清单 = SYNC_PATHS 下 git 跟踪文件 + 未提交改动 + 没被忽略的新文件；远端删掉不在清单里的（保留 build/.gradle/.kotlin），回传 sha1，本机只传不同的
LIST="$OUT/files.txt"
# shellcheck disable=SC2086
(cd "$REPO" && git ls-files -z --cached --others --exclude-standard -- $SYNC_PATHS | \
  SYNC_EXCLUDE="$SYNC_EXCLUDE" python3 -c 'import os,re,sys; x=re.compile(os.environ["SYNC_EXCLUDE"]); sys.stdout.write("".join(p+"\n" for p in sys.stdin.read().split("\0") if p and os.path.isfile(p) and not x.search(p)))') > "$LIST"
SUMS_PY='import hashlib,os,sys
keep=set(l for l in sys.stdin.read().split("\n") if l)
skip={"build",".gradle",".kotlin",".cxx"}
for root,dirs,files in os.walk("."):
    dirs[:]=[d for d in dirs if d not in skip]
    for f in files:
        p=os.path.relpath(os.path.join(root,f))
        if p not in keep: os.remove(p)
        else: print(hashlib.sha1(open(p,"rb").read()).hexdigest(), p)'
gzip -c "$LIST" | ssh "$REMOTE_HOST" "mkdir -p ~/$REMOTE_DIR && cd ~/$REMOTE_DIR && gunzip -c | python3 -c '$SUMS_PY' | gzip -c" 2>"$OUT/sync.log" \
  | gunzip -c > "$OUT/remote_sums.txt" || finish 1 "同步失败：$(tail -3 "$OUT/sync.log")"
(cd "$REPO" && python3 - "$LIST" "$OUT/remote_sums.txt" > "$OUT/changed.txt" <<'PY'
import hashlib, sys
remote = dict(reversed(l.split(" ", 1)) for l in open(sys.argv[2]).read().splitlines() if " " in l)
for p in open(sys.argv[1]).read().splitlines():
    if remote.get(p) != hashlib.sha1(open(p, "rb").read()).hexdigest():
        print(p)
PY
)
NCH=$(wc -l < "$OUT/changed.txt" | tr -d ' ')
if [ "$NCH" -gt 0 ]; then
  (cd "$REPO" && COPYFILE_DISABLE=1 tar -czf - -T "$OUT/changed.txt") | \
    ssh "$REMOTE_HOST" "cd ~/$REMOTE_DIR && tar -xzf - 2>&1 | grep -v 'unknown extended header'; true" >> "$OUT/sync.log" 2>&1 \
    || finish 1 "传文件失败：$(tail -3 "$OUT/sync.log")"
fi
echo "同步完成：$(wc -l < "$LIST" | tr -d ' ') 个文件，传了 $NCH 个，$(( $(date +%s)-T0 ))s"

# 2. 远端构建：日志写远端 android/build/.remote/gradle.log
TASKS_STR="${TASKS[*]}"   # 在 IFS= read 之外展开，否则任务名之间没空格
IFS= read -r -d '' REMOTE_SCRIPT <<EOF
set -uo pipefail
B="$REMOTE_BUILD"; case "\$B" in /*) ;; *) B="\$HOME/\$B" ;; esac   # profile 给绝对路径；迁移前的默认是远端 ~ 下相对
export JAVA_HOME="$_PAM_JDK_REMOTE" ANDROID_HOME="$_PAM_SDK_REMOTE" ANDROID_SDK_ROOT="$_PAM_SDK_REMOTE" CUDA_VISIBLE_DEVICES=
export PATH="\$JAVA_HOME/bin:${PAM_NODE_BIN:+$PAM_NODE_BIN:}/usr/bin:/bin"
# 可选件：有就用（daheng 时代在构建根下），没有就走 Gradle / Android 插件的默认（heyi 上是 ~/.gradle 与 ~/.android/debug.keystore）
[ -d "\$B/gradle-home" ] && export GRADLE_USER_HOME="\$B/gradle-home"
[ -f "\$B/debug.keystore" ] && export PAM_KEYSTORE="\$B/debug.keystore"
cd ~/$REMOTE_DIR/android && chmod +x gradlew && mkdir -p build/.remote && touch build/.remote/start
# 第二把锁只包 Gradle：上一次本机被杀后远端 Gradle 可能还在跑，等它跑完
exec 8>~/$REMOTE_ROOT/.$SLUG.gradle.lock && flock 8
nice -n 10 ./gradlew --console=plain $TASKS_STR -PpamBuild=$PAM_BUILD > build/.remote/gradle.log 2>&1
EOF
ssh "$REMOTE_HOST" "bash -s" <<<"$REMOTE_SCRIPT" > "$OUT/ssh.log" 2>&1
RC=$?

# 3. 拉回：Gradle 日志、单测报告（html + xml），--pull-apk 时拉本次产出的 APK
ssh "$REMOTE_HOST" "cd ~/$REMOTE_DIR/android && tar -czf - build/.remote/gradle.log \$(ls -d app/build/reports/tests app/build/test-results 2>/dev/null)" 2>>"$OUT/ssh.log" \
  | tar -xzf - -C "$OUT" 2>>"$OUT/ssh.log"
[ -f "$OUT/build/.remote/gradle.log" ] && mv "$OUT/build/.remote/gradle.log" "$OUT/gradle.log" && rm -rf "$OUT/build"
[ -d "$OUT/app/build/reports/tests" ] && mv "$OUT/app/build/reports/tests" "$OUT/test-report"
[ -d "$OUT/app/build/test-results" ] && mv "$OUT/app/build/test-results" "$OUT/test-results"
rm -rf "$OUT/app"
if $PULL_APK; then
  mkdir -p "$OUT/apk"
  ssh "$REMOTE_HOST" "cd ~/$REMOTE_DIR/android/app/build/outputs/apk 2>/dev/null && find . -name '*.apk' -newer ~/$REMOTE_DIR/android/build/.remote/start | tar -czf - -T -" 2>>"$OUT/ssh.log" | tar -xzf - -C "$OUT/apk" 2>>"$OUT/ssh.log"
  APKS=$(cd "$OUT/apk" && find . -name '*.apk' | sed 's|^\./||')
  [ -n "$APKS" ] && echo "APK：$(printf '%s\n' "$APKS" | sed "s|^|$OUT/apk/|" | tr '\n' ' ')" || echo "没有本次产出的 APK（任务里要有 assemble…）"
fi

# 4. 汇总
grep -E '^BUILD (SUCCESSFUL|FAILED)' "$OUT/gradle.log" 2>/dev/null | tail -1
if [ -d "$OUT/test-results" ] && grep -qE '^> Task :app:test[A-Za-z]*UnitTest' "$OUT/gradle.log" 2>/dev/null; then
  python3 - "$OUT/test-results" <<'PY'
import glob, sys, xml.etree.ElementTree as ET
t = f = e = s = 0
for p in glob.glob(sys.argv[1] + "/**/*.xml", recursive=True):
    r = ET.parse(p).getroot()
    t += int(r.get("tests", 0)); f += int(r.get("failures", 0)); e += int(r.get("errors", 0)); s += int(r.get("skipped", 0))
print(f"单测：{t} 个，失败 {f}，错误 {e}，跳过 {s}")
PY
fi
if [ "$RC" != 0 ]; then
  first="$(grep -m1 -nE '(^e: |error:|FAILURE:|FAILED|What went wrong)' "$OUT/gradle.log" 2>/dev/null)"
  [ -n "$first" ] && { echo "第一个错误：$first"; grep -A8 -m1 -E '(^e: |error:|FAILURE:|FAILED|What went wrong)' "$OUT/gradle.log" | tail -n +2; } || tail -20 "$OUT/gradle.log" "$OUT/ssh.log" 2>/dev/null
fi
finish "$RC"
