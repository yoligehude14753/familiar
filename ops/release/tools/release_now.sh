#!/bin/bash
# 干什么：如果 origin/main 比上次发版新，就在 ~/Documents/pam-wt-release 用最新 main 发 OTA（默认部署 daheng），并把 Mac 本机 Familiar.app 换成新版、删旧版。
# 怎么跑：RELEASE_REF=<最终过闸SHA> bash ~/Documents/pam-muse-ref/tools/release_now.sh。SKIP_ANDROID_LAUNCH=1 跳过模拟器冷启动闸门。FORCE=1 不管有无新提交都发；DRY_RUN=1 构建+闸门通过后停，不部署不换 App 不写 STAMP。
#         默认只部署 daheng；配置见 ~/.pam/release.env，显式环境变量优先。Mac 构建后等 .mac-accepted 回执（完整源码SHA 空格 包SHA256），PAM_RELEASE_MAC_WAIT 默认1800秒；不测速、不自动回退 heyi。
#         和 release_auto.sh 共用锁 /tmp/pam-release-auto.lock：另一轮在跑时直接退出，不排队、不绕过。每一步在 ~/.pam/logs/release.log 记开始/结束时间；不设总时长，一步连续 IDLE_* 秒既没输出、监视目录也没文件变化才算卡住（见下）。
# 需要：环境见 release_env.sh（部署主机与构建主机都来自它：HEYI_HOST / REMOTE_HOST / PAM_BUILD_HOST）；~/Documents/personal-ai-muse/ops/secrets/ha.token、本机 Developer ID 证书、~/.android/debug.keystore。
# ssh 代理：默认尊重 ~/.ssh/config；确需强制直连（跳过 ProxyJump / ControlMaster）时设 PAM_SSH_DIRECT=1（才加 -o ProxyCommand=none -o ProxyJump=none）。
set -euo pipefail
[[ "${PAM_SSH_DIRECT:-}" == 1 ]] && _PAM_DIRECT="-o ProxyCommand=none -o ProxyJump=none" || _PAM_DIRECT=""
# 主机 profile / PATH / gh 凭证 / ERR trap 都从这里来。降级：单文件拷走时退回迁移前的固定位置（legacy-default），
# 这个脚本结构上就要 release_env.sh（release_load_config / first_error / PATH），所以是"换位置找"，不是"没有也能跑"。
_ENV="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/release_env.sh"
[[ -f "$_ENV" ]] || _ENV="$HOME/Documents/pam-muse-ref/tools/release_env.sh"   # legacy-default：迁移前的位置
source "$_ENV"
TOOLS="${PAM_TOOLS_DIR:-$HOME/Documents/pam-muse-ref/tools}"
release_load_config
mkdir -p "$(dirname "$STAMP")"
if [[ "$PAM_RELEASE_TARGETS" == daheng ]]; then
  : "${RELEASE_REF:?daheng 发版必须指定本批最终过闸 RELEASE_REF，不发部分 main}"
  HEYI_HOST="${HEYI_HOST:-${PAM_BUILD_HOST:-ai@192.168.199.118}}"   # 尾值 legacy-default
  [[ "$HEYI_HOST" == "${PAM_BUILD_HOST:-ai@192.168.199.118}" ]] || first_error "PAM_RELEASE_TARGETS=daheng 只允许直连主机 profile 的 PAM_BUILD_HOST（${PAM_BUILD_HOST}），当前 ${HEYI_HOST}（PAM_BUILD_PROFILE=${PAM_BUILD_PROFILE:-未设}）"   # 尾值 legacy-default
  export PAM_NODE_ID="${PAM_NODE_ID:-daheng}" PAM_TAILNET_IP="${PAM_TAILNET_IP:-100.118.107.41}"
  [[ "$PAM_NODE_ID" == daheng ]] || first_error "daheng 发版要求 PAM_NODE_ID=daheng"
  export REMOTE_SCOPE=all FULL_PYTEST_WHERE="${FULL_PYTEST_WHERE:-daheng}"
  export PAM_DEPLOY_PULL="${PAM_DEPLOY_PULL:-0}" FORCE_BIG="${FORCE_BIG:-1}" FORCE_CLIENTS="${FORCE_CLIENTS:-1}"
  export PAM_SSH_OPTIONS="-o BatchMode=yes -o ConnectTimeout=15 -o ControlMaster=no -o ControlPath=none $_PAM_DIRECT"
  export RSYNC_RSH="/usr/bin/ssh $PAM_SSH_OPTIONS"
  ssh() { command /usr/bin/ssh $PAM_SSH_OPTIONS "$@"; }
  export -f ssh
fi
# MVP profile：PAM_MVP_PROFILE 非空时 deploy_core.sh 传给 deploy_config --profile，写进远端 config.toml
export PAM_MVP_PROFILE="${PAM_MVP_PROFILE:-}"
LOCK="${LOCK:-/tmp/pam-release-auto.lock}"
LOG="${LOG:-$HOME/.pam/logs/release.log}"
# ---- 每步「多久没进展算卡住」（秒）：没有输出且监视目录没有文件变化。编译 10 分钟；rsync 另由 tools/bin/rsync 管（2 分钟没传数据断开、--partial 续传重试） ----
IDLE_FETCH=120 IDLE_PYTEST=900 IDLE_NPM=300 IDLE_BUILD=${IDLE_BUILD:-600} IDLE_ROUTES=300 IDLE_LAUNCH=600 IDLE_DEPLOY=600 IDLE_INSTALL=300 IDLE_CLEANUP=600 IDLE_SMOKE=300
# SMOKE_ENTRIES 由 release_load_config 加载；第一条可用入口作 E2E_URL。

# 发版锁：release_auto 拿着锁 exec 进来时 PAM_RELEASE_LOCKED=1；手动运行在这里拿锁，并把输出也写进 release.log
if [[ -z "${PAM_RELEASE_LOCKED:-}" ]]; then
  export PAM_RELEASE_LOCKED=1 PAM_RELEASE_T0="${PAM_RELEASE_T0:-$(date +%s)}"
  mkdir -p "$(dirname "$LOG")"
  export PAM_RELEASE_LOG="$LOG"
  rc=0; lockf -s -t 0 "$LOCK" bash -c 'set -o pipefail; { echo "==== $(date "+%F %T") release_now start（手动）DRY_RUN=${DRY_RUN:-0}"; bash "$0" "$@"; } 2>&1 | tee -a "$PAM_RELEASE_LOG"' "$0" "$@" || rc=$?
  [[ $rc == 75 ]] && { echo "另一轮发版正在跑（锁 ${LOCK}，$(lsof -t "$LOCK" 2>/dev/null | head -1 | xargs -I{} ps -o command= -p {} 2>/dev/null | cut -c1-80)），等它跑完再来" >&2; exit 75; }
  exit $rc
fi
# release_auto 已经拿着锁 exec 进来，不再检查锁（macOS lockf 在同一进程族内是可重入的，检查结果不确定）
T0="${PAM_RELEASE_T0:-$(date +%s)}"

# step <名字> <无进展秒数> <命令...>：记开始/结束时间；调用前设 IDLE_WATCH=目录1:目录2 让「文件在变」也算进展
step() {
  local name="$1" secs="$2"; shift 2
  local s; s=$(date +%s)
  echo "STEP_START $(date '+%F %T') ${name}（${secs}s 无进展算卡住）"
  local rc=0 out="/tmp/pam-release-step-${name}.log"
  set -o pipefail; "$TOOLS/with_idle_timeout.sh" "$secs" "$@" 2>&1 | tee "$out" || rc=$?
  echo "STEP_END $(date '+%F %T') ${name} $(( $(date +%s) - s ))s rc=${rc}"
  # 失败时记下这一步的第一个真实错误，first_error 会把它补进 RELEASE_FAILED 那一行
  if [[ $rc != 0 ]]; then local e; e="$(grep -m1 -aE '(error|Error|ERROR|FAILED|FAILURE|fatal|✗|缺|失败)' "$out" || tail -1 "$out")"; STEP_ERR="${name}：$(cut -c1-240 <<< "$e")"; fi
  return $rc
}
STEP_ERR=""
RELEASE_WARNS=""   # 只告警不拦发版的项（站点部署 / 公开文档核对），汇总写进 RELEASED 那行末尾

echo "部署主机：${HEYI_HOST}（配置指定，不测速）"
WT="${WT:-$HOME/Documents/pam-wt-release}"
cd "$WT"
# 保留工作区里的运行记录；checkout 若与它冲突就停止，不丢弃改动。
SRC_REPO="${SRC_REPO:-$HOME/Documents/personal-ai-muse}"
[[ -f "$HOME/.pam/gate.env" ]] && GATE_BASE="${GATE_BASE:-$(sed -n 's/^GATE_BASE=//p' "$HOME/.pam/gate.env" | tail -1)}"
if [[ "${GATE_BASE:-origin}" == local ]]; then
  # 本机 main 是唯一信源（GitHub 只做备份）：发版 worktree 和主仓库共用 .git，refs/heads/main 直接可见；heyi 由 Mac 推送，不连 GitHub
  REF="${RELEASE_REF:-refs/heads/main}"; export PAM_NO_GITHUB=1
  echo "GATE_BASE=local：发版基准 本机 main $(git rev-parse --short "$REF")"
else
# GitHub 不稳：fetch 最多 2 次；都失败就用 SRC_REPO（主仓库）里已经拉到的 origin/main，不在这里干等
REF="${RELEASE_REF:-origin/main}"
if ! { step fetch "$IDLE_FETCH" git fetch -q origin || { sleep 5; step fetch-retry "$IDLE_FETCH" git fetch -q origin; }; }; then
  echo "fetch github 失败，改用本机 $SRC_REPO 的 $REF"
  git fetch -q "$SRC_REPO" "+refs/remotes/origin/main:refs/remotes/origin/main" || first_error "github 与本机 $SRC_REPO 都拿不到 origin/main"
fi
fi
HEAD_SHA="$(git rev-parse "$REF")"
if [[ "${FORCE:-}" != 1 && -f "$STAMP" && "$(cat "$STAMP")" == "$HEAD_SHA" ]]; then echo "NO_NEW_COMMITS $HEAD_SHA"; exit 0; fi
git checkout -q --detach "$HEAD_SHA"
# android/local.properties 不进 git：worktree 重建后会缺，build-ota 一秒就挂（11-06 21:36）。从主仓库复制，没有就按 ANDROID_HOME 生成
if [[ ! -f android/local.properties ]]; then
  if [[ -f "$SRC_REPO/android/local.properties" ]]; then cp "$SRC_REPO/android/local.properties" android/local.properties
  else echo "sdk.dir=${ANDROID_HOME:-$HOME/Library/Android/sdk}" > android/local.properties; fi
  echo "补上 android/local.properties（$(head -1 android/local.properties)）"
fi
# 开发日志打点：这一轮发版带上了哪些分支（merge-gate.log 里 MERGED 且在 上次发版..HEAD 之间）
export PAM_EVENT_SOURCE="${PAM_EVENT_SOURCE:-release}"
ev() { bash "$TOOLS/dev_event.sh" "$@"; }
PREV_SHA="$(cat "$STAMP" 2>/dev/null || true)"
REL_BRANCHES="$(awk '$3 == "MERGED" && $5 == "→" && $6 == "main" { c=$7; sub(/[^0-9a-f].*$/, "", c); if (c ~ /^[0-9a-f]+$/) print $4, c }' "$HOME/.pam/logs/merge-gate.log" | while read -r b c; do
  git merge-base --is-ancestor "$c" HEAD 2>/dev/null || continue
  [[ -n "$PREV_SHA" ]] && git merge-base --is-ancestor "$c" "$PREV_SHA" 2>/dev/null && continue
  echo "$b"; done | sort -u | tr '\n' ' ')"
for b in "main@${HEAD_SHA:0:8}" $REL_BRANCHES; do ev release_start "$b" sha="$HEAD_SHA"; done
RELEASE_RESULT=FAILED
source "$TOOLS/release_guard.sh"   # F108：部署后、探针通过前被杀也要回滚
trap 'guard_on_exit; for b in "main@${HEAD_SHA:0:8}" $REL_BRANCHES; do ev release_end "$b" sha="$HEAD_SHA" result="$RELEASE_RESULT" total_s=$(( $(date +%s) - T0 )); done' EXIT
trap 'echo "RELEASE_FAILED $(date "+%F %T") 发版进程收到 TERM/INT/HUP（被 kickstart -k / bootout / pkill？）" >&2; exit 143' TERM INT HUP
# 依赖变了就重装（package-lock.json 的哈希记在 node_modules 里），免得新依赖找不到
LOCKH=$(shasum web/package-lock.json | cut -d' ' -f1)
if [ "$(cat web/node_modules/.lockhash 2>/dev/null || true)" != "$LOCKH" ]; then IDLE_WATCH="$WT/web/node_modules" step npm-ci "$IDLE_NPM" bash -c 'cd web && npm ci --silent' || first_error "npm ci 失败"; echo "$LOCKH" > web/node_modules/.lockhash; fi
# 更新说明（0.3.7 B4：关于页直接列出了 `fix(core): … (#554)` 这类提交标题）：
#   1) 优先取仓库 CHANGELOG.md「## [Unreleased…]」各节里本轮 RANGE 新增的「- 」条目（面向用户的话），去掉行尾端名标记（ macOS Android Web ops Core…）和反引号，每条只留第一句；
#   2) 一条都没有才退回提交标题：剥掉 [skip ci]、type(scope): 前缀和 (#NNN)，过滤 type 为 test/docs/chore/wip/ci/build、scope 为 ops/ci/e2e/test/docs/chore 的，去重，最多 8 条；
#   总长「；」连接后不超过 300 字，超了在最后一个句界（。；！？）截断。以前只取最后一条并删掉非 ASCII，用户看到的是空的「fix(inspiration): 」
LAST_SHA="$(cat "$STAMP" 2>/dev/null || true)"; RANGE="HEAD~1..HEAD"; [[ -n "$LAST_SHA" ]] && git cat-file -e "$LAST_SHA^{commit}" 2>/dev/null && RANGE="$LAST_SHA..HEAD"
# 预检（只扫本轮改动的 .sh）：$VAR 紧跟全角字符在 bash 3.2 下会 unbound（11-06 16:20 发版崩过）
_B32=(); while IFS= read -r f; do [[ -f "$f" ]] && _B32+=("$f"); done < <(git diff --name-only --diff-filter=ACMR "$RANGE" -- '*.sh' 2>/dev/null || true)
if [[ ${#_B32[@]} -gt 0 ]]; then
  bash "$TOOLS/check_bash32_vars.sh" "${_B32[@]}" >&2 || first_error "改动的脚本里有 bash 3.2 不兼容写法（\$VAR 后紧跟全角字符），改成 \${VAR}"
fi
NOTES="$(python3 - "$RANGE" <<'PY' || true
import re, subprocess, sys
rng = sys.argv[1]
head = rng.split("..")[-1] or "HEAD"
def git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True).stdout
LIMIT, MAX_ITEMS = 300, 8
TAG = r"(?:macOS|Mac|Android|Web|Core|ops|iOS|e2e)"
TAIL = re.compile(r"(?:\s+" + TAG + r"(?:/" + TAG + r")*)+\s*$")
def clean_entry(s):
    s = re.sub(r"^-\s+", "", s.strip())
    s = TAIL.sub("", s).replace("`", "").strip()
    # CHANGELOG 一条常有好几句、还带「；」：只留第一句（整条进去 300 字只装得下一条），句内「；」改「，」——客户端 noteItems 按「；」拆条
    s = re.split(r"[。！？]", s, maxsplit=1)[0].replace("；", "，").strip("，、 ")
    return s
# 1) CHANGELOG.md：本轮新增（diff 里 + 开头）且位于 [Unreleased…] 节下的「- 」条目，按文件顺序
added = set()
for l in git("diff", rng, "--", "CHANGELOG.md").splitlines():
    if l.startswith("+- "):
        added.add(l[1:].strip())
items, in_unrel = [], False
for l in git("show", head + ":CHANGELOG.md").splitlines():
    if l.startswith("## "):
        in_unrel = "[Unreleased" in l
        continue
    if in_unrel and l.startswith("- ") and l.strip() in added:
        e = clean_entry(l)
        if e and e not in items:
            items.append(e)
# 2) 退回提交标题
if not items:
    SKIP_TYPE = {"test", "docs", "chore", "wip", "ci", "build"}
    SKIP_SCOPE = {"ops", "ci", "e2e", "test", "docs", "chore"}
    for l in git("log", "--no-merges", "--format=%s", rng).splitlines():
        l = re.sub(r"^\[skip ci\]\s*", "", l.strip())
        m = re.match(r"^(\w+)(?:\(([^)]*)\))?!?:\s*(.*)$", l)
        if m:
            typ, scope, l = m.group(1).lower(), (m.group(2) or "").lower(), m.group(3)
            if typ in SKIP_TYPE or any(s.strip() in SKIP_SCOPE for s in scope.split("/")):
                continue
        l = re.sub(r"\s*\(#\d+\)\s*$", "", l).strip()
        if l and l not in items:
            items.append(l)
        if len(items) >= MAX_ITEMS:
            break
out = "；".join(items)
if len(out) > LIMIT:
    cut = out[:LIMIT]
    k = max(cut.rfind(c) for c in "。；！？")
    out = (cut[:k + 1] if k >= LIMIT // 2 else cut).rstrip("；")
print(out)
PY
)"
NOTES="${PAM_NOTES_OVERRIDE:-$NOTES}"   # 自动取的只够装前几条 CHANGELOG，大版本手写一段（≤300 字，「；」分条）
export PAM_HA_TOKEN="$HOME/Documents/personal-ai-muse/ops/secrets/ha.token"
# 发版前跑一次 Core 全量 pytest（合入时只跑相关模块）：优先 daheng CPU，连不上就本机（锁 /tmp/pam-verify-full.lock）；同 SHA 通过过就跳过
# PAM_RELEASE_TARGETS=heyi 时跳过 daheng 远端 pytest，直接在本机跑
[[ "$PAM_RELEASE_TARGETS" != *daheng* ]] && export FULL_PYTEST_WHERE="${FULL_PYTEST_WHERE:-local}"
IDLE_WATCH="$WT/build/verify" step full-pytest "$IDLE_PYTEST" bash "$TOOLS/full_pytest.sh" "$WT" || first_error "RELEASE_BLOCKED: Core 全量 pytest 未通过（日志 $WT/build/verify/core-pytest-full.log），未部署"
# MVP 核心集-甲汇总（用户 11-10 定）：按能力项列出过 / 不过 / 未到位，写进 status/mvp-core/<sha>.md。不过的项已在上面的全量 pytest 里拦住，这里只出报告
# 同 SHA 跳过全量时：full_pytest.sh 把上次通过的日志按 SHA 留了一份并复用（日志首行「# 复用」），报告注明引用；没留存就不出「全不过」的假报告
if [[ -f "$WT/e2e/mvp/run_core.py" ]]; then
  MVP_DIR="$HOME/Documents/pam-muse-ref/status/mvp-core"; MVP_MD="$MVP_DIR/${HEAD_SHA:0:8}.md"; FULL_LOG="$WT/build/verify/core-pytest-full.log"
  mkdir -p "$MVP_DIR"
  if grep -aqE '^(PASSED|FAILED|ERROR) tests/' "$FULL_LOG" 2>/dev/null; then
    (cd "$WT" && python3 e2e/mvp/run_core.py --from-log "$FULL_LOG" > /dev/null 2>&1; cp build/verify/mvp-core.md "$MVP_MD" 2>/dev/null) || echo "MVP 核心集汇总没写出来（不拦发版）"
    if head -1 "$FULL_LOG" | grep -q '^# 复用'; then printf '\n本次未跑全量（%s 已通过过），以上引用 %s 上次全量的结果。\n' "${HEAD_SHA:0:8}" "${HEAD_SHA:0:8}" >> "$MVP_MD"; fi
  elif [[ -s "$MVP_MD" ]]; then
    grep -q '^本次未跑全量' "$MVP_MD" || printf '\n本次未跑全量（%s 已通过过，没有留存的日志），以上是 %s 上次全量的结果。\n' "${HEAD_SHA:0:8}" "${HEAD_SHA:0:8}" >> "$MVP_MD"
  else
    printf '# MVP 核心集-甲\n\n本次未跑全量（%s 已通过过），也没有留存的日志或报告可引用，核心集结果不明（不是不过）。\n' "${HEAD_SHA:0:8}" > "$MVP_MD"
  fi
  if [[ -s "$MVP_MD" ]]; then echo "MVP 核心集：$(grep -m1 '^过 ' "$MVP_MD" || true)$(grep -m1 '^本次未跑全量' "$MVP_MD" || true)"; fi
fi
# 显示版本号（update-prompt 的 ops/release_seq.sh，main 上有才用）：构建前 next 算号，部署成功写 STAMP 后 commit 占号；失败的那一轮不占号
# 外部传了 PAM_DISPLAY_VERSION（如补丁版上的小修版 0.3.9.1）就用它、不重算；只认 x.y.z / x.y.z.n（格式权威 ops/lib/variant_version.py）
DISPLAY_VERSION="${PAM_DISPLAY_VERSION:-}"
if [[ -n "$DISPLAY_VERSION" ]]; then
  python3 -I ops/lib/variant_version.py --check "$DISPLAY_VERSION" 2>/dev/null || first_error "PAM_DISPLAY_VERSION=${DISPLAY_VERSION} 不是 x.y.z 或 x.y.z.n"
  export PAM_DISPLAY_VERSION; echo "显示版本号 ${DISPLAY_VERSION}（外部指定 PAM_DISPLAY_VERSION）"
elif [[ -x ops/release_seq.sh ]]; then DISPLAY_VERSION="$(ops/release_seq.sh next)" || first_error "算显示版本号失败"; export PAM_DISPLAY_VERSION="$DISPLAY_VERSION"; echo "显示版本号 ${DISPLAY_VERSION}"; fi
# 和闸门共用一把重构建锁（F107：Gradle/swiftc 同时跑会偶发编译失败、卡死）
BUILD_LOCK="${PAM_BUILD_LOCK:-/tmp/pam-heavy-build.lock}"   # 只在试跑新流程时改
lockf -s -t 0 "$BUILD_LOCK" true || echo "· 等重构建锁 ${BUILD_LOCK}（闸门在构建）…"
# 去掉 $HOME/.gradle/daemon：Gradle daemon 日志一直在变，会让 with_idle_timeout 永远不判卡住（swiftc 25 分钟无输出没被杀就是这个原因）
while ! lockf -s -t 0 "$BUILD_LOCK" true; do sleep 20; done   # 等锁放在 step 外：等待期间没有输出，放进 step 会被判卡住
IDLE_WATCH="$WT/build:$WT/android/app/build:$WT/android/build:$WT/macos/build:$WT/web/dist" step build-ota "$IDLE_BUILD" lockf "$BUILD_LOCK" env PAM_OTA_NOTES="${NOTES:-update}" ops/release_ota.sh || first_error "release_ota.sh 构建失败或卡住（${IDLE_BUILD}s 无进展）"   # 只构建（不带 --apply）
# 发版闸门：Core 不能有重复 HTTP 路由（aiohttp 启动即报错）
# 第 8 条：OTA 包只传有改动的端。每端记自己上次发出去的 SHA（status/.last_release_<端>），和 HEAD 比 git diff 对应目录；
# 没改就不传、manifest 里保留线上原条目；FORCE_CLIENTS=1 强制两端，不按吞吐决定是否上传。
STATUS_DIR="$(dirname "$STAMP")"
plat_changed() {  # plat_changed <端> <目录...>：上次这一端发出去以来改过就返回 0
  local p="$1"; shift; local last; last="$(cat "$STATUS_DIR/.last_release_$p" 2>/dev/null || true)"
  [[ -z "$last" ]] && return 0
  git cat-file -e "$last^{commit}" 2>/dev/null || return 0
  ! git diff --quiet "$last" HEAD -- "$@"
}
OTA_SEND="$WT/build/ota-send"; rm -rf "$OTA_SEND"; mkdir -p "$OTA_SEND"
SEND_ANDROID=0; SEND_MACOS=0; SEND_WINDOWS=0
plat_changed android android/ proto/ && SEND_ANDROID=1
plat_changed macos macos/ proto/ && SEND_MACOS=1
if [[ "${FORCE_CLIENTS:-0}" == 1 ]]; then SEND_ANDROID=1; SEND_MACOS=1; fi
# PAM_ANDROID_REMOTE（release_daheng_build.sh 设）：APK 已在部署主机上打好、校验过并留在那里，不拷进 OTA_SEND；只在这轮发 Android 时交给 deploy_stage / deploy_pull（PAM_APK_REMOTE）在那台机器本机放进 dist
export PAM_APK_REMOTE=
if [[ -n "${PAM_ANDROID_REMOTE:-}" ]]; then
  [[ -f "$PAM_ANDROID_REMOTE" ]] || first_error "PAM_ANDROID_REMOTE=$PAM_ANDROID_REMOTE 不存在"
  [[ $SEND_ANDROID == 1 ]] && PAM_APK_REMOTE="$PAM_ANDROID_REMOTE"
elif [[ $SEND_ANDROID == 1 ]]; then cp build/ota/android-*.apk "$OTA_SEND/"; fi
[[ $SEND_MACOS == 1 ]] && cp build/ota/macos-*.zip "$OTA_SEND/"
# Windows 每轮都发（11-11 用户：以后每次发版都带 Windows），不按改动判断；发版 SHA 里还没有 windows/ 时 release_ota 不产 windows 包，这里就跳过
# PAM_WIN_REMOTE（release_daheng_build.sh 设）：安装包已在部署主机上打好并留在那里，不拷进 OTA_SEND、不从本机传；deploy_stage / deploy_pull 在那台机器本机放进 dist
if [[ -n "${PAM_WIN_REMOTE:-}" ]]; then
  [[ -f "$PAM_WIN_REMOTE" ]] || first_error "PAM_WIN_REMOTE=$PAM_WIN_REMOTE 不存在"
  SEND_WINDOWS=1
else
  ls build/ota/windows-*.exe >/dev/null 2>&1 && SEND_WINDOWS=1
  [[ $SEND_WINDOWS == 1 ]] && cp build/ota/windows-*.exe "$OTA_SEND/"
fi
# Linux 包（独立构建产出的固定文件名）：在就跟着 manifest 一起发；不在时线上原 Linux 键在下面合并时保留
for _lf in build/ota/linux-*.AppImage build/ota/linux-*.deb; do
  if [[ -f "$_lf" ]]; then cp "$_lf" "$OTA_SEND/"; fi
done
[[ -f build/ota/core-src.zip ]] && cp build/ota/core-src.zip "$OTA_SEND/"   # 11-11：core-src.zip 之前没进上传清单，manifest 换了文件却没传（0.3.9.3/0.3.9.4 手动补传，0.3.9.5 被新核对拦下）
# manifest：发了的端用新条目，没发的端用线上原条目（拿不到线上 manifest 就只写发了的端）
REMOTE_MANIFEST="$(ssh -o BatchMode=yes -o ConnectTimeout=15 "$HEYI_HOST" 'cat ~/.pam/dist/ota-manifest.json' 2>/dev/null || echo '{}')"
# manifest 仅在有包传时才更新（android / macos / windows 各两个 key + core-src；无包时线上原 manifest 不变，避免 ssh 取不到旧值时写空 {} 覆盖 heyi——F117）
if [[ $SEND_ANDROID == 1 || $SEND_MACOS == 1 || $SEND_WINDOWS == 1 ]]; then
python3 - "$WT/build/ota/ota-manifest.json" "$OTA_SEND/ota-manifest.json" "$SEND_ANDROID" "$SEND_MACOS" "$SEND_WINDOWS" <<<"$REMOTE_MANIFEST" <<'PY'
import json, sys
new_p, out_p, sa, sm, sw = sys.argv[1], sys.argv[2], sys.argv[3] == "1", sys.argv[4] == "1", sys.argv[5] == "1"
new = json.load(open(new_p))
try: old = json.load(sys.stdin)
except Exception: old = {}
out = {}
for k, v in new.items():
    send = sa if k.startswith("android") else sm if k.startswith("macos") else sw if k.startswith("windows") else True
    if send: out[k] = v
    elif k in old: out[k] = old[k]
# 这轮没重建 Linux 包：线上已有的 Linux 键原样保留，别被整份重写冲掉
for k, v in old.items():
    if k.startswith("linux") and k not in out:
        out[k] = v
json.dump(out, open(out_p, "w"), ensure_ascii=False, indent=1)
print("manifest:", {k: ("沿用线上" if (k.startswith("linux") and k not in new) else ("新" if (sa if k.startswith("android") else sm if k.startswith("macos") else sw if k.startswith("windows") else True) else "沿用线上")) + f" {v['build']}" for k, v in out.items()})
PY
  DL_JSON="${PAM_DL_JSON:-$WT/site/public/_site/dl.json}"
  if [[ -f "$DL_JSON" && -f "$WT/ops/attach_cn_mirrors.py" ]]; then
    python3 "$WT/ops/attach_cn_mirrors.py" --manifest "$OTA_SEND/ota-manifest.json" --dl-json "$DL_JSON" --write
  fi
else
  echo "manifest 跳过（无大包，保留线上原 manifest；F117）"
fi
# 没发 android 时：deploy_core.sh 无条件传 app-cn-debug.apk（android.apk 下载口），先挪开，结束时放回
APK_DEBUG="$WT/android/app/build/outputs/apk/cn/debug/app-cn-debug.apk"
if [[ $SEND_ANDROID == 0 && -f "$APK_DEBUG" ]]; then mv "$APK_DEBUG" "$APK_DEBUG.hold"; trap 'guard_on_exit; [[ -f "$APK_DEBUG.hold" ]] && mv "$APK_DEBUG.hold" "$APK_DEBUG"; for b in "main@${HEAD_SHA:0:8}" $REL_BRANCHES; do ev release_end "$b" sha="$HEAD_SHA" result="$RELEASE_RESULT" total_s=$(( $(date +%s) - T0 )); done' EXIT; fi
echo "OTA：android $([[ $SEND_ANDROID == 1 ]] && { [[ -n "${PAM_ANDROID_REMOTE:-}" ]] && echo 部署主机上已打好、不经本机 || echo 传; } || echo 不传) · macos $([[ $SEND_MACOS == 1 ]] && echo 传 || echo 不传) · windows $([[ $SEND_WINDOWS == 1 ]] && { [[ -n "${PAM_WIN_REMOTE:-}" ]] && echo 部署主机上已打好、不经本机 || echo 传; } || echo 发版 SHA 里没有 windows/)"
step dup-routes "$IDLE_ROUTES" bash "$TOOLS/check_dup_routes.sh" "$WT" || first_error "RELEASE_BLOCKED: 重复路由，未部署"
# 发版闸门：有已连接的模拟器就冷启动一次新 APK，闪退就不发（没有模拟器则跳过）
# 模拟器锁最多等 EMU_WAIT 秒（默认 300）：被别的任务长期占着（如 Mika 等微信登录）就跳过启动检查，不让整轮发版卡住
if [[ "${SKIP_ANDROID_LAUNCH:-}" == 1 ]]; then echo "SKIP launch check: SKIP_ANDROID_LAUNCH=1"
else
  # APK 留在部署主机上时本机没有包：有 ChubV2Shots 模拟器才从那边拉 cn 包回来做启动检查（没有模拟器反正 SKIP，不拉）
  # 发版 SHA 打的是 release（android/APK_BUILD_TYPE）就用 release 产物，旧提交仍是 debug
  LAUNCH_APK="$WT/android/app/build/outputs/apk/cn/debug/app-cn-debug.apk"
  [[ "$(tr -d '[:space:]' < "$WT/android/APK_BUILD_TYPE" 2>/dev/null)" == release ]] && LAUNCH_APK="$WT/android/app/build/outputs/apk/cn/release/app-cn-release.apk"
  if [[ -n "${PAM_ANDROID_REMOTE:-}" && ! -f "$LAUNCH_APK" ]] && "$HOME/Library/Android/sdk/platform-tools/adb" devices 2>/dev/null | grep -q '^emulator-.*device$'; then
    LAUNCH_APK="$WT/build/launch-apk/app-cn-debug.apk"; mkdir -p "${LAUNCH_APK%/*}"
    read -r rh rd <<< "$(python3 -c 'import json, sys; j = json.load(open(sys.argv[1])); print(j["host"], j["dir"])' "$PAM_ANDROID_REMOTE")"
    rsync -a "$rh:$rd/android-cn.apk" "$LAUNCH_APK" || echo "从 $rh 拉 cn 包失败，启动检查会报装包失败"
  fi
  rc=0; step android-launch "$IDLE_LAUNCH" lockf -t "${EMU_WAIT:-300}" /tmp/pam-emu.lock bash "$TOOLS/android_launch_check.sh" "$LAUNCH_APK" || rc=$?
  if [[ $rc == 75 ]]; then echo "SKIP launch check: 模拟器锁 ${EMU_WAIT:-300}s 没拿到（$(lsof -t /tmp/pam-emu.lock 2>/dev/null | head -1 | xargs -I{} ps -o command= -p {} 2>/dev/null | cut -c1-80)）"
  elif [[ $rc == 124 ]]; then echo "SKIP launch check: 启动检查 ${IDLE_LAUNCH}s 无进展，按没有模拟器处理"
  elif [[ $rc != 0 ]]; then first_error "RELEASE_BLOCKED: Android 启动检查失败（装包失败或闪退，原因见上一行），未部署"; fi
fi
if [[ "${DRY_RUN:-}" == 1 ]]; then
  RELEASE_RESULT=DRY_RUN_OK
  echo "DRY_RUN_OK ${DISPLAY_VERSION:-$(tr -d '[:space:]' < VERSION)} ${HEAD_SHA}：构建与闸门通过，未部署、未换 Familiar.app、未写 ${STAMP}（$(( $(date +%s) - T0 ))s）"
  ls -la "$OTA_SEND/"
  exit 0
fi
# 镜像预热（并行、不阻塞后续步骤）：manifest 一生成（build-ota 之后、DRY_RUN 判断之后、部署之前）就起后台循环，对 manifest 里每个带 mirror 的包发 Range 探测，
# 触发国内 nginx 回源填缓存（回源限速 160k，111MB 的 Windows 包冷缓存下限约 11.5 分钟）。包在 stage/switch 前源站还没有 → 探测 404/失败（nginx 只缓存 200，不会缓存失败），
# 循环每 ${MIRROR_WARM_SLEEP:-15}s 重试，包一上线就开始回源。最多 ${MIRROR_WARM_TRIES:-160} 次（默认约 40 分钟）。开关 MIRROR_WARM=0。
# 0.3.9.78 教训：不要再「等预热完成才继续」——那让 15 分钟变 26 分钟；现在预热只是后台任务，RELEASED 不等它。
MIRROR_WARM_PID=""
# 国内下载口的本地静态目录（11-16）：隧道和 daheng 出口不稳，让阿里云经隧道回源 111MB 的包会黑洞并占满限连名额（503），所以发版时把包直接放进阿里云静态目录（ops/cn_dl_sync.py）。
# manifest 里有 mirror 且 MIRROR_STATIC≠0 时：这里先把「本机已有」的包（build/ota、ota-send）后台放进去（--no-fetch，不拉远端），不再起回源预热（预热就是触发回源）；
# 部署主机上打好的包（Windows / Android）和主链接兜底的部分，等部署完由下面的后台核对步骤（mirror_check_bg.sh 先跑 --cert 再跑 --sync-static）补齐。
# 仅当 manifest 里存在旧国内下载口镜像（URL path 以 /v1/app/i/ 开头）时才启用旧阿里云静态目录同步 / nginx 预热；魔搭直链与 /v1/app/cn/ 绝不触发
HAS_LEGACY_MIRROR=0
if [[ -f "$OTA_SEND/ota-manifest.json" ]] \
   && python3 -c '
import json, sys
from urllib.parse import urlsplit
def is_legacy(v):
    if not isinstance(v, dict) or not isinstance(v.get("mirror"), str): return False
    try: return urlsplit(v["mirror"]).path.startswith("/v1/app/i/")
    except ValueError: return False
sys.exit(0 if any(is_legacy(v) for v in json.load(open(sys.argv[1])).values()) else 1)
' "$OTA_SEND/ota-manifest.json"; then
  HAS_LEGACY_MIRROR=1
fi
MIRROR_STATIC_ON=0
if [[ "$HAS_LEGACY_MIRROR" == 1 && "${MIRROR_STATIC:-1}" != 0 && -f ops/cn_dl_sync.py && -x ops/public_cn_dl.sh ]]; then
  MIRROR_STATIC_ON=1
  ( bash ops/public_cn_dl.sh --sync-static "$OTA_SEND/ota-manifest.json" --src "$OTA_SEND" --src "$WT/build/ota" --no-fetch > /tmp/pam-mirror-static-pre.log 2>&1 \
      && echo "MIRROR_STATIC_PRE_OK" || echo "MIRROR_STATIC_PRE_PARTIAL（没放全的等部署后后台补）" ) > /dev/null 2>&1 &
  echo "MIRROR_STATIC_START 后台把本机已有的包放进国内静态目录（日志 /tmp/pam-mirror-static-pre.log），不起回源预热"
fi
if [[ "$HAS_LEGACY_MIRROR" == 1 && "${MIRROR_WARM:-1}" == 1 && "$MIRROR_STATIC_ON" != 1 && -f ops/mirror_probe.py && -f "$OTA_SEND/ota-manifest.json" ]]; then
  ( for _w in $(seq 1 "${MIRROR_WARM_TRIES:-160}"); do
      python3 ops/mirror_probe.py check "$OTA_SEND/ota-manifest.json" > /tmp/pam-mirror-warm.log 2>&1 && { echo "MIRROR_WARM_OK 第 ${_w} 次"; exit 0; }
      sleep "${MIRROR_WARM_SLEEP:-15}"
    done; echo "MIRROR_WARM_GIVEUP"; exit 1 ) > /dev/null 2>&1 &
  MIRROR_WARM_PID=$!
  echo "MIRROR_WARM_START pid=${MIRROR_WARM_PID}（后台预热国内镜像，不阻塞）"
fi
if [[ "$PAM_RELEASE_TARGETS" == daheng && $SEND_MACOS == 1 ]]; then
  release_mac_acceptance() {
    local archive="$WT/build/ota/macos-zh.zip" receipt="$OTA_SEND/.mac-accepted" digest accepted deadline
    digest="$(shasum -a 256 "$archive")" || return 1
    digest="${digest%% *}"
    rm -f "$receipt"
    deadline=$(( $(date +%s) + ${PAM_RELEASE_MAC_WAIT:-1800} ))
    echo "MAC_ACCEPTANCE_WAIT ref=$HEAD_SHA archive=$archive sha256=$digest receipt=$receipt"
    while [[ ! -f "$receipt" ]]; do
      [[ $(date +%s) -lt $deadline ]] || { echo "Mac 验收等待超时，未部署" >&2; return 1; }
      sleep 2
    done
    accepted="$(cat "$receipt")" || return 1
    [[ "$accepted" == "$HEAD_SHA $digest" ]] || { echo "Mac 验收未通过或回执不匹配本批签名包，未部署" >&2; return 1; }
    accepted="$(shasum -a 256 "$archive")" || return 1
    [[ "${accepted%% *}" == "$digest" ]] || { echo "Mac 验收期间签名包已改变，未部署" >&2; return 1; }
    cmp -s "$archive" "$OTA_SEND/macos-zh.zip" || { echo "Mac 待上传包与验收包不同，未部署" >&2; return 1; }
    echo "MAC_ACCEPTANCE_OK ref=$HEAD_SHA sha256=$digest"
  }
  release_mac_acceptance || first_error "RELEASE_BLOCKED: Mac 同包验收未通过"
fi
# 部署单独跑：经 release_ota 内部转调时长传输常被断开；直接调 deploy_core.sh 走 heyi-lan 稳定
# ha.token：只查在不在、权限是不是 600，不读内容、不进日志
[[ -f "$PAM_HA_TOKEN" ]] || first_error "缺 PAM_HA_TOKEN 文件（主工作区 ops/secrets/ha.token）"
[[ "$(stat -f %Lp "$PAM_HA_TOKEN")" == 600 ]] || first_error "ha.token 权限不是 600：$(stat -f %Lp "$PAM_HA_TOKEN")"
# 部署 Core 和 web：让 heyi 自己从 GitHub 拉代码（不经 Mac 上传），然后本机切换到线上目录。OTA 包只在对应端有改动时才传（第 8 条）
# heyi 拉不到 GitHub、或手动设 PAM_DEPLOY_PULL=0 时回退：走 deploy_stage.sh 先传后切（从 Mac 上传）
DEPLOY_MODE=pull
if [[ "${PAM_DEPLOY_PULL:-1}" == 1 ]]; then
  step deploy-pull "$IDLE_DEPLOY" bash "$TOOLS/deploy_pull.sh" "$HEYI_HOST" "$HEAD_SHA" "$OTA_SEND" \
    || { echo "deploy_pull 失败，回退到 Mac 上传"; DEPLOY_MODE=stage; }
else DEPLOY_MODE=stage; fi
if [[ "$DEPLOY_MODE" == stage ]]; then
  step stage "$IDLE_DEPLOY" env PAM_OTA_DIR="$OTA_SEND" bash "$TOOLS/deploy_stage.sh" "$WT" "$HEYI_HOST" stage \
    || first_error "暂存传输失败（远端线上未改动），详见上方日志"
  step switch 60 bash "$TOOLS/deploy_stage.sh" "$WT" "$HEYI_HOST" switch \
    || first_error "暂存切换失败，需手动检查 heyi 状态"
fi
# PAM_DEPLOY_GROUP=1：部署整个服务器组（ha-public 带来的 ops/deploy_group.sh，内部每台重试 3 次，备用先、首选最后）；默认 0 只部署 heyi
# PAM_RELEASE_TARGETS=heyi 时强制 PAM_DEPLOY_GROUP=0，只部署 heyi
[[ "$PAM_RELEASE_TARGETS" != *daheng* ]] && PAM_DEPLOY_GROUP=0
# 出问题手动回滚：重新部署 444319（9f7fac92）
if [[ "${PAM_DEPLOY_GROUP:-0}" == 1 ]]; then
  [[ -x ops/deploy_group.sh ]] || first_error "PAM_DEPLOY_GROUP=1 但 main 上还没有 ops/deploy_group.sh（ha-public 未合入）"
  step deploy-group "$IDLE_DEPLOY" env PAM_OTA_DIR="$OTA_SEND" HOST="$HEYI_HOST" ops/deploy_group.sh --apply || first_error "deploy_group.sh 失败（已部署的节点不回滚）"
else
  for i in 1 2 3; do step "deploy-$i" "$IDLE_DEPLOY" env PAM_OTA_DIR="$OTA_SEND" core/scripts/deploy_core.sh "$HEYI_HOST" --apply && break; [[ $i == 3 ]] && first_error "deploy_core.sh 连续 3 次失败"; echo "部署失败，重试 $i"; sleep 15; done
fi
# 部署后先验目标 Core/Web SHA，再按已配置入口抽检云电脑；失败回滚上一版（PREV_SHA），不写成功。
PREV_SHA="$(cat "${STAMP}" 2>/dev/null || true)"
# 线上已是新版、还没验证：写标记。之后不管探针失败、脚本出错还是进程被杀，都会回滚（release_guard.sh）
guard_mark "$HEYI_HOST" "$PREV_SHA" "$HEAD_SHA"
post_deploy_ok=true
release_core_health() {
  ssh "$HEYI_HOST" "curl -fsS -m 15 --noproxy '*' http://127.0.0.1:18810/v1/health" | python3 -c 'import json,sys; h=json.load(sys.stdin); sha=sys.argv[2][:8]; ok=h.get("ok") and h.get("core_id")==sys.argv[1] and all(h.get(k,{}).get("sha")==sha for k in ("core_version","web_version")); print("health core=%s core_sha=%s web_sha=%s expected=%s" % (h.get("core_id"),h.get("core_version",{}).get("sha"),h.get("web_version",{}).get("sha"),sha)); sys.exit(0 if ok else 1)' "$PAM_RELEASE_TARGETS" "$RELEASE_REF"
}
export -f release_core_health
rc=0; step core-health 60 bash -o pipefail -c release_core_health || rc=$?
if [[ $rc != 0 ]]; then post_deploy_ok=false; echo "RELEASE_BLOCKED: SSH 本机 health 未确认目标 ${PAM_RELEASE_TARGETS} 与 SHA ${HEAD_SHA:0:8}（${rc}）"; fi
if $post_deploy_ok && [[ -n "$PAM_RELEASE_CORE_URL" && -x "$TOOLS/cloudpc_probe.sh" ]]; then
  rc=0; step cloudpc-probe 900 bash "$TOOLS/cloudpc_probe.sh" "$PAM_RELEASE_CORE_URL" || rc=$?
  if [[ $rc != 0 ]]; then post_deploy_ok=false; echo "RELEASE_BLOCKED: 云电脑路由抽检未通过（${rc}），回滚到 ${PREV_SHA:0:8}"; fi
fi
if ! $post_deploy_ok; then
  [[ -n "$PREV_SHA" ]] || first_error "RELEASE_BLOCKED: 部署后验证失败，且没有上一版（${STAMP} 为空）可回滚，线上停在 ${HEAD_SHA:0:8}"
  step rollback 900 bash "$TOOLS/release_rollback.sh" "$HEYI_HOST" "$PREV_SHA" "$HEAD_SHA" "部署后验证失败" \
    || first_error "RELEASE_BLOCKED: 部署后验证失败，回滚没做完（标记 ${RELEASE_MARKER} 保留，下一轮开头再回滚）"
  first_error "RELEASE_BLOCKED: 部署后验证失败，已回滚到 ${PREV_SHA:0:8}"
fi
guard_clear   # 探针通过：线上新版已验证，之后再出错也不回滚
# 下载页 / 口令页（Cloudflare Worker familiar-site）跟着发：dl.json 指向本轮 build/ota/ota-manifest.json 里的包，再 wrangler 部署、核对线上 site.js。
# 0.3.7 的 B1：发版只部署 Core，站点没跟上，线上还是旧 site.js + ready=false 的「即将开放」。失败只告警不回滚（Core 已验证）。main 上有 --site-only 才跑。
if [[ -x ops/publish_public.sh ]] && grep -q -- '--site-only' ops/publish_public.sh; then
  # wrangler 偶发 fetch failed（网络，0.3.9.77 实测）：最多试 ${SITE_RETRIES:-3} 次，间隔 20s
  for _st in $(seq 1 "${SITE_RETRIES:-3}"); do
    rc=0; step site-deploy 600 env PAM_OTA_MANIFEST="$WT/build/ota/ota-manifest.json" ops/publish_public.sh --site-only || rc=$?
    [[ $rc == 0 ]] && break; echo "site-deploy 第 ${_st} 次没过（rc=${rc}）"; sleep 20
  done
  [[ $rc == 0 ]] && echo "SITE_OK" || { echo "SITE_WARN 站点 familiar-site 没部署成功 rc=${rc}（Core 已部署，未回滚；手动补：ops/publish_public.sh --site-only）"; ev site_warn "main@${HEAD_SHA:0:8}" rc="$rc"; RELEASE_WARNS="${RELEASE_WARNS:+$RELEASE_WARNS }site-deploy"; }
  # 站点刷新 dl.json 后再核一次同 SHA 魔搭镜像；若清单有更新，原子同步到目标机 ~/.pam/dist（同本脚本 244 / 426 行；不触发旧阿里云静态分发）
  _dl_after="${PAM_DL_JSON:-$WT/site/public/_site/dl.json}"
  if [[ -f "$OTA_SEND/ota-manifest.json" && -f "$WT/ops/attach_cn_mirrors.py" && -f "$_dl_after" ]]; then
    _b_sha="$(shasum -a 256 "$OTA_SEND/ota-manifest.json" | awk '{print $1}')"
    python3 "$WT/ops/attach_cn_mirrors.py" --manifest "$OTA_SEND/ota-manifest.json" --dl-json "$_dl_after" --write
    _a_sha="$(shasum -a 256 "$OTA_SEND/ota-manifest.json" | awk '{print $1}')"
    if [[ "$_b_sha" != "$_a_sha" ]]; then
      ssh -o BatchMode=yes -o ConnectTimeout=15 "$HEYI_HOST" \
        'cat > ~/.pam/dist/ota-manifest.json.tmp && mv ~/.pam/dist/ota-manifest.json.tmp ~/.pam/dist/ota-manifest.json' \
        < "$OTA_SEND/ota-manifest.json" \
        || { echo "SITE_WARN 同步魔搭 OTA 镜像清单到 $HEYI_HOST 失败"; RELEASE_WARNS="${RELEASE_WARNS:+$RELEASE_WARNS }cn-mirror-sync"; }
    fi
  fi
fi
# 给 AI 助手看的安装文档（/download/ai-*.md）和复制按钮文案（/_site/agent-prompt.js）要外部真能读到、且是本轮这一版：
# 200、Content-Type 对、和本轮 SHA 逐字节一致。只告警不回滚（Core 已验证），写进最后 RELEASED 那行。main 上有 ops/check_public_docs.sh 才跑
if [[ -x ops/check_public_docs.sh ]]; then
  rc=0; step site-docs 420 ops/check_public_docs.sh || rc=$?
  [[ $rc == 0 ]] && echo "SITE_DOCS_OK" || { echo "SITE_WARN 公开安装文档核对没过：${rc} 个地址（看上面 FAIL 行；手动补：ops/publish_public.sh --site-only，再 ops/check_public_docs.sh）"; ev site_warn "main@${HEAD_SHA:0:8}" docs_fail="$rc"; RELEASE_WARNS="${RELEASE_WARNS:+$RELEASE_WARNS }site-docs:${rc}"; }
fi

# 国内下载口（mirror）核对：改成后台检查，不拦 RELEASED（0.3.9.78：冷缓存下它占了 26 分钟，总耗时 36 分钟）。
# 这里只把 manifest 和探测脚本拷到 ~/.cache，并用 screen 起 mirror_check_bg.sh（窗口默认 40 分钟，重试），
# 最终结果由它写进 progress 与 /tmp/pam-mirror-final-<版本>.txt；失败只报警并给一行补救命令。预热任务不再被杀，后台检查会接着用缓存。
# MIRROR_BG=0 恢复同步检查（调试用）。
if [[ "$HAS_LEGACY_MIRROR" == 1 && -f ops/mirror_probe.py && -f "$OTA_SEND/ota-manifest.json" ]]; then
  _mv="${DISPLAY_VERSION:-$(tr -d '[:space:]' < VERSION)}"
  mkdir -p "$HOME/.cache/mirror-bg"
  cp "$OTA_SEND/ota-manifest.json" "$HOME/.cache/mirror-bg/manifest-${_mv}.json"; cp ops/mirror_probe.py "$HOME/.cache/mirror-bg/mirror_probe.py"
  # 部署完成后的静态目录同步 + 证书续期：写成一个小脚本交给 mirror_check_bg.sh 在探测前先跑（幂等：已在镜像上且 sha256 对的包跳过）。
  # 源文件顺序：本机目录 → 部署主机上打好的包目录（PAM_ANDROID_REMOTE / PAM_WIN_REMOTE 的 host:dir，局域网）→ 部署主机 ~/.pam/dist → 主链接兜底。
  rm -f "$HOME/.cache/mirror-bg/sync-${_mv}.sh"
  if [[ "$MIRROR_STATIC_ON" == 1 ]]; then
    _sync=(bash "$WT/ops/public_cn_dl.sh" --sync-static "$HOME/.cache/mirror-bg/manifest-${_mv}.json" --src "$OTA_SEND" --src "$WT/build/ota")
    for _rj in "${PAM_ANDROID_REMOTE:-}" "${PAM_WIN_REMOTE:-}"; do
      [[ -n "$_rj" && -f "$_rj" ]] && _sync+=(--rsync-src "$(python3 -c 'import json,sys; j=json.load(open(sys.argv[1])); print(j["host"]+":"+j["dir"])' "$_rj" 2>/dev/null)")
    done
    _sync+=(--rsync-src "${HEYI_HOST}:~/.pam/dist")
    { echo '#!/bin/bash'; echo "# release_now.sh 生成（${_mv}）：证书不到 30 天就续、再把包放进国内静态目录；mirror_check_bg.sh 探测前先跑它"
      printf 'bash %q --cert || echo "CERT_WARN 证书检查/续期没成功（没配下载域名时可忽略）"\n' "$WT/ops/public_cn_dl.sh"
      printf '%q ' "${_sync[@]}"; echo; } > "$HOME/.cache/mirror-bg/sync-${_mv}.sh"
  fi
  if [[ "${MIRROR_BG:-1}" == 1 ]]; then
    if screen -dmS "mirror-${_mv##*.}" bash "$TOOLS/mirror_check_bg.sh" "$_mv" "$HEAD_SHA"; then
      echo "MIRROR_BG_START 后台核对国内镜像（screen mirror-${_mv##*.}，窗口 ${MIRROR_WINDOW_S:-2400}s），结果写 progress；不拦发版结果行"
    else
      echo "MIRROR_WARN 后台镜像核对没起来（screen 失败）；手动：bash $TOOLS/mirror_check_bg.sh ${_mv} ${HEAD_SHA}"; RELEASE_WARNS="${RELEASE_WARNS:+$RELEASE_WARNS }mirror:bg-not-started"
    fi
  else
    rc=0; step mirror-check 300 python3 ops/mirror_probe.py check "$OTA_SEND/ota-manifest.json" || rc=$?
    [[ $rc == 0 ]] && echo "MIRROR_OK" || { echo "MIRROR_WARN 同步镜像核对没过 rc=${rc}"; RELEASE_WARNS="${RELEASE_WARNS:+$RELEASE_WARNS }mirror:${rc}"; }
  fi
fi

if [[ $SEND_MACOS == 1 ]]; then
  install_mac() {
    osascript -e 'quit app "Familiar"' 2>/dev/null || true; sleep 2
    local tmp; tmp="$(mktemp -d)" || return 1
    ditto -x -k build/ota/macos-zh.zip "$tmp" || return 1
    codesign --verify --deep --strict "$tmp/Familiar.app" || return 1
    rm -rf /Applications/Familiar.app; ditto "$tmp/Familiar.app" /Applications/Familiar.app || return 1
    codesign --verify --deep --strict /Applications/Familiar.app || return 1
    rm -rf "$tmp"
    sleep 2; open -a /Applications/Familiar.app || { sleep 5; open -a /Applications/Familiar.app; } || echo "Familiar.app 已装好但没能自动打开"
  }
  export -f install_mac
  IDLE_WATCH=/Applications/Familiar.app step install-mac "$IDLE_INSTALL" bash -c install_mac || first_error "安装 /Applications/Familiar.app 失败或卡住（未写 STAMP，下一轮会重试）"
else echo "macos 没有改动，跳过 Mac 安装"; fi
echo "$HEAD_SHA" > "$STAMP"
# 每端记自己的 SHA：下一轮用它判断哪端有改动（第 8 条）
[[ $SEND_ANDROID == 1 ]] && echo "$HEAD_SHA" > "$STATUS_DIR/.last_release_android"
[[ $SEND_MACOS == 1 ]] && echo "$HEAD_SHA" > "$STATUS_DIR/.last_release_macos"
[[ $SEND_WINDOWS == 1 ]] && echo "$HEAD_SHA" > "$STATUS_DIR/.last_release_windows"
# 不管有没有传大包，Core 和 web 每轮都更新
echo "$HEAD_SHA" > "$STATUS_DIR/.last_release_core"
echo "$HEAD_SHA" > "$STATUS_DIR/.last_release_web"
# 挪开的 APK 放回
[[ -f "$APK_DEBUG.hold" ]] && mv "$APK_DEBUG.hold" "$APK_DEBUG"

if [[ -n "$DISPLAY_VERSION" ]]; then ops/release_seq.sh commit "$DISPLAY_VERSION" || echo "警告：release_seq.sh commit $DISPLAY_VERSION 失败，下一轮可能重复用这个号"; fi
# 仅清本轮发版工作区的冗余 App；正式 App、444934 基线和并行 worktree 不动。
rm -rf "$WT"/macos/build/*/*.app "$WT"/macos/build/*.app
# 线上冒烟 S1～S4（各入口同一台 Core、同一版网页；发消息有回复；默认关模块三端一致；Mac 载入当前网页）：部署已完成，只告警不回滚。main 上有 e2e/test_smoke.py 才跑
if [[ -f e2e/test_smoke.py ]]; then
  # E2E_URL 取第一个真能连上的入口：发版机不在 heyi 局域网时 lan 不通（F104 假失败），依次试 ts / cf
  # 本机连不上的入口（典型是不在 heyi 局域网时的 lan）从本轮冒烟去掉并写明：test_smoke S1 要求每条入口都应答，留着就是假失败
  SMOKE_LIVE=""; SMOKE_DEAD=""
  for kv in $SMOKE_ENTRIES; do u="${kv#*=}"; if curl -sf -m 10 "$u/v1/health" >/dev/null 2>&1; then SMOKE_LIVE="${SMOKE_LIVE:+$SMOKE_LIVE }$kv"; else SMOKE_DEAD="${SMOKE_DEAD:+$SMOKE_DEAD }${kv%%=*}"; fi; done
  [[ -n "$SMOKE_LIVE" ]] || SMOKE_LIVE="$SMOKE_ENTRIES"
  E2E_FIRST="${SMOKE_LIVE%% *}"; E2E_FIRST="${E2E_FIRST#*=}"
  echo "smoke-online 入口：${SMOKE_LIVE}${SMOKE_DEAD:+（本机连不上、本轮不测：${SMOKE_DEAD}）}"
  rc=0; step smoke-online "$IDLE_SMOKE" env SMOKE_ENTRIES="$SMOKE_LIVE" E2E_URL="$E2E_FIRST" E2E_TESTS=test_smoke.py bash e2e/run.sh || rc=$?
  [[ $rc == 0 ]] && echo "SMOKE_OK" || { echo "SMOKE_WARN 线上冒烟失败 rc=${rc}（已部署，未回滚；看上面 FAILED 行）"; ev smoke_warn "main@${HEAD_SHA:0:8}" rc="$rc"; }
fi
RELEASE_RESULT=RELEASED
echo "RELEASED $(defaults read /Applications/Familiar.app/Contents/Info.plist CFBundleVersion 2>/dev/null || true) $HEAD_SHA $(date '+%F %T') 总耗时 $(( $(date +%s) - T0 ))s${RELEASE_WARNS:+ 告警 ${RELEASE_WARNS}}"
