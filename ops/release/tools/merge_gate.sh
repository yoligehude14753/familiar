#!/bin/bash
# 干什么：Familiar 进 main 的唯一入口。把一条功能分支 rebase 到最新 origin/main，按改动路径选 verify_build 步骤和 Core pytest 范围，全过才推 main；失败不推，打印第一个错误退回原会话。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/merge_gate.sh <分支名> ["提交标题"]；只由合并会话调用。给了标题就 squash 成一个提交，不给就保留分支上的提交（rebase 后线性推）。
#         只验不推：DRY_RUN=1；手动指定构建步骤：STEPS="core web"。同一时间只跑一个（锁 /tmp/pam-merge-gate.lock）。
#         按路径选（git diff --name-only origin/main...HEAD）：构建步骤——web/、android/、macos/ 各加该端，core/ 加 web，跨端契约（CONTRACT_RE）和 ops/ 等未归类路径跑全部端；
#         Core pytest——只跑改到的模块的测试（同名 + 引用它的）+ 跨端契约测试（CORE_CONTRACT_TESTS）；core/catalog/inspiration 有改动才跑 41 个灵感包测试；
#         conftest/pyproject/uv.lock 或 GATE_PYTEST=all 跑全量（经 full_pytest.sh 放 daheng）。改了 web/ 另跑 web/test/run_all.sh 和本地冒烟 S1～S3（分支里有才跑）。1800 个的全量只在发版前跑一次（release_now.sh → full_pytest.sh）。手动 STEPS 只管构建步骤。
#         测试放远端构建机（11-10 起；主机由 PAM_BUILD_PROFILE 决定，默认 heyi）：按路径选的 Core pytest、全量 Core pytest、web 单测都经 remote_test.sh 同步到 PAM_BUILD_HOST 跑，日志拉回 $WT/build/verify/*.log；
#         远端目录按槽位分（~/pam-remote-test/merge-gate[-N]），多槽并发互不覆盖。回落规则：ssh 不通 / 同步断 / uv sync 或 npm ci 失败 / 超时 GATE_REMOTE_TIMEOUT（默认 1500s）——即远端上测试没跑起来
#         → 记 REMOTE_FALLBACK 后在本机跑同一组；远端跑了但失败 = 真失败，不回落。remote_test.sh 不跑的 7 个真浏览器用例若在本次文件里，本机补跑。GATE_TEST_WHERE=local 强制全本机。
# 需要：与 ops/verify_build.sh 相同（Android Studio jbr、SDK、uv、npm、macOS 构建）；ssh 免密到 PAM_BUILD_HOST；git 能 push origin。推 main 后调 release_kick.sh mark，10 分钟防抖后由 dev.yoli.familiar-release-kick 触发发版（:17 照旧兜底）。
set -euo pipefail
# 远端主机默认只有这一个来源；只拿 profile，不改本进程 PATH / ERR trap（本脚本自己管 PATH 与 set -e）。
# 降级：旁边没有 release_env.sh 时退回迁移前的默认主机（legacy-default），闸门照常能跑（set -e 下用 if，不用 &&）。
_release_env="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/release_env.sh"
if [[ -f "$_release_env" ]]; then PAM_ENV_PROFILE_ONLY=1 source "$_release_env"; fi

# ---- 参数 ----
BRANCH="${1:?用法: merge_gate.sh <分支名> [提交标题]}"
TITLE="${2:-}"
SRC_REPO="${SRC_REPO:-$HOME/Documents/personal-ai-muse}"
WT="${WT:-$HOME/Documents/pam-wt-merge-gate}"
GATE_BR="${GATE_BR:-merge-gate}"                       # worktree 里的本地分支名；两个槽位各用各的（同名分支不能在两个 worktree 同时检出）
STEPS="${STEPS:-}"                                   # 空 = 按改动路径选
# 跨端契约：Core 的 RPC 方法表、端↔Core 接口约定、模块注册表/契约文档。改到就跑全部端
CONTRACT_RE='^(core/src/pam/(rpc|[a-z_]+_rpc)\.py|core/src/pam/[a-z_]+/rpc\.py|core/src/pam/modules/REGISTRY\.toml|proto/|docs/design/modules\.md)'
# 跨端契约测试：每次合入都跑（模块注册表、端↔Core 接口约定、RPC 会话方法）
CORE_CONTRACT_TESTS="tests/test_modules.py tests/test_gateway.py tests/test_sessions_rpc.py tests/test_browser_explicit_routing.py"  # 最后一个：点名云电脑必须走 browser.browse（smoke 444565 W4；真模型那层是 cloudpc_probe.sh）；main 上还没有这个文件时自动跳过
# 只改某一端时加跑的 Core 测试：读该端源码做一致性检查的那些
CORE_FAST_web="tests/test_reactions_ui.py tests/test_avatar.py tests/test_inspiration_remote.py"
CORE_FAST_android="tests/test_settings_permissions.py tests/test_mobile_tools.py"
CORE_FAST_macos="tests/test_settings_permissions.py tests/test_computer_tools.py"
PYTEST_ARGS=(-q -x -p no:cacheprovider -n "${GATE_PYTEST_N:-auto}" --dist loadfile)   # 与 ops/verify_build.sh 一致；多槽并行时队列设 GATE_PYTEST_N=2，免得 10 个槽各开满核
# GATE_MODE=fast：只测不构建（11-06 用户定）——Core 只 compileall + 相关 pytest，web 只跑 web/test/run_all.sh；不构建 APK/.app/web dist、不跑本地冒烟。构建只在发版（release_now.sh）做
GATE_MODE="${GATE_MODE:-full}"
VERIFY_FULL_LOCK="${VERIFY_FULL_LOCK:-/tmp/pam-verify-full.lock}"   # 与 ops/verify_build.sh 的全量锁同一个
LOCK="${LOCK:-/tmp/pam-merge-gate.lock}"
LOG="${LOG:-$HOME/.pam/logs/merge-gate.log}"
TOOLS="$HOME/Documents/pam-muse-ref/tools"
# 测试放 daheng：GATE_TEST_WHERE=daheng|local；remote_test.sh 的旋钮由这里统一给（范围 all、web 只测不构建、headless chrome 路径见 remote_test.sh 默认值）
GATE_TEST_WHERE="${GATE_TEST_WHERE:-daheng}"
GATE_REMOTE_TIMEOUT="${GATE_REMOTE_TIMEOUT:-1500}"
export REMOTE_HOST="${GATE_REMOTE_HOST:-${PAM_BUILD_HOST:-ai@192.168.199.118}}" REMOTE_SCOPE=all REMOTE_WEB_BUILD=0 REMOTE_WORKERS="${GATE_REMOTE_WORKERS:-24}"   # 尾值 legacy-default
export PAM_TEST_LAT_SCALE="${PAM_TEST_LAT_SCALE:-4}"   # 本机负载常到 50+，计时断言按 4 倍放宽（测试自带的旋钮）
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Library/Android/sdk}"   # 闸门 worktree 没有 local.properties（不进 git）
TRAILER="Co-Authored-By: Claude Opus 5.5 (1M context) <noreply@anthropic.com>"

if [[ -z "${PAM_MERGE_LOCKED:-}" ]]; then
  export PAM_MERGE_LOCKED=1
  echo "等待合并锁 $LOCK …" >&2
  exec lockf "$LOCK" bash "$0" "$@"
fi

mkdir -p "$(dirname "$LOG")"
note() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }
ev() { PAM_EVENT_SOURCE="${PAM_EVENT_SOURCE:-merge_gate}" bash "$HOME/Documents/pam-muse-ref/tools/dev_event.sh" "$@"; }
fail() { note "REJECTED ${BRANCH}：$*"; ev gate_end "$BRANCH" result=REJECTED reason="$*"; exit 1; }
skip() { note "SKIP ${BRANCH}：$*"; ev gate_end "$BRANCH" result=SKIP reason="$*"; exit 0; }
# gate_remote <core|web> <日志名>：在 daheng 跑 remote_test.sh <步骤>，把远端那一步的日志拉到 build/verify/<日志名>.log（现有报错文案引用的位置）。
# 返回 0 = 通过；1 = daheng 上跑了但失败（真失败，不回落）；2 = 没跑起来（ssh 不通、同步断、uv sync/npm ci 失败、超时、GATE_TEST_WHERE=local）→ 调用方回落本机
gate_remote() {
  local step="$1" tlog="$2" rl="build/verify/remote-$1.log" rc=0 last="" rdir="" why=""
  [[ "$GATE_TEST_WHERE" == local ]] && return 2
  "$TOOLS/with_timeout.sh" "$GATE_REMOTE_TIMEOUT" bash "$TOOLS/remote_test.sh" "$step" > "$rl" 2>&1 || rc=$?
  last="$(grep -a '^REMOTE_TEST ' "$rl" | tail -1 || true)"; rdir="$(awk '{print $4}' <<< "$last")"
  if [[ -n "$rdir" && -s "$rdir/$tlog.log" ]]; then
    cp "$rdir/$tlog.log" "build/verify/$tlog.log"
    [[ $rc == 0 ]] && return 0
    return 1
  fi
  why="$(grep -a -m1 -E 'REMOTE_TEST FAIL|^FAIL |不通|同步断|超过 [0-9]+s|已有一次在跑' "$rl" | head -c 200 || true)"
  note "REMOTE_FALLBACK ${BRANCH}：daheng 上 ${step} 没跑起来（退出码 ${rc}：${why:-$(tail -1 "$rl" | head -c 200)}），回落本机（远端日志 ${WT}/${rl}）"
  return 2
}
# set -e 在 fail 之外退出时记下出错的命令和行号，不再只有「退出码 1」
trap 'rc=$?; note "ERR ${BRANCH}：第 ${LINENO} 行 \`${BASH_COMMAND}\` 退出码 $rc"' ERR
# SIGTERM/SIGINT：外部 kill 或 Ctrl-C → 记录 + 退出 75（临时错误，放回队列）
trap 'note "SIGTERM ${BRANCH}：进程被终止（PPID=$(ps -o ppid= -p $$)），放回队列"; ev gate_end "$BRANCH" result=RETRY reason=SIGTERM; exit 75' TERM
trap 'note "SIGINT ${BRANCH}：用户中断"; ev gate_end "$BRANCH" result=RETRY reason=SIGINT; exit 75' INT

cd "$SRC_REPO"
# GATE_BASE=local（~/.pam/gate.env）：基准是本机 refs/heads/main，不连 GitHub；通过后 update-ref CAS 更新本机 main，origin 由 main_sync.sh 后台推。默认 origin = 旧行为
GATE_BASE="${GATE_BASE:-origin}"
gh_fetch() {  # GitHub 常断（SSL_ERROR_SYSCALL / reset）：重试 4 次（5/15/30s 间隔），都失败算临时错误 exit 75，队列放回重排，不算退回
  local ok=0 w; for w in 0 5 15 30; do sleep $w; if lockf -t 300 /tmp/pam-gate-fetch.lock "$HOME/Documents/pam-muse-ref/tools/with_timeout.sh" 120 git fetch -q origin "$@" 2>&1 | grep -vE '^(warning:|and remove|Automatic cleanup|$)' >&2; [[ ${PIPESTATUS[0]} == 0 ]]; then ok=1; break; fi; done
  [[ $ok == 1 ]] || { note "RETRY ${BRANCH}：fetch origin 失败（网络），放回队列"; ev gate_end "$BRANCH" result=RETRY reason=fetch; exit 75; }
}
if [[ "$GATE_BASE" == local ]]; then
  # 分支本来就在本机（各会话 worktree 共用这个 .git）；本机没有才去 origin 取这一条
  git rev-parse -q --verify "refs/heads/$BRANCH" >/dev/null || gh_fetch "+refs/heads/$BRANCH:refs/remotes/origin/$BRANCH"
  BASE="$(git rev-parse refs/heads/main)"
else
  gh_fetch; BASE=origin/main
fi
# 分支可以只在本地（worktree 里）也可以在 origin
if git rev-parse -q --verify "refs/heads/$BRANCH" >/dev/null; then SRC="refs/heads/$BRANCH"
elif git rev-parse -q --verify "refs/remotes/origin/$BRANCH" >/dev/null; then SRC="refs/remotes/origin/$BRANCH"
else fail "找不到分支"; fi
AHEAD=$(git rev-list --count "$BASE..$SRC")
ev gate_start "$BRANCH"
[[ "$AHEAD" -gt 0 ]] || skip "没有 main 以外的提交"

# 专用 worktree，复用构建缓存；每次从基准 main 重置
[[ -d "$WT" ]] || git worktree add -q --detach "$WT" "$BASE"
cd "$WT"
git rebase --abort 2>/dev/null || true
git reset -q --hard && git clean -qfd -e build -e node_modules -e .venv -e .gradle
git checkout -q --no-track -B "$GATE_BR" "$SRC"
note "START ${BRANCH}（${AHEAD} 个提交，基于 $(git rev-parse --short "$BASE")）"

if [[ -n "$TITLE" ]]; then
  # 给了标题 = squash：按最终结果和 main 合一次（分支里有 merge 提交时逐个 rebase 会假冲突）
  git checkout -q -f --no-track -B "$GATE_BR" "$BASE"
  git merge -q --squash "$SRC" >/dev/null 2>&1 || { git merge --abort 2>/dev/null || true; git reset -q --hard; fail "和 main 有冲突，原会话先 rebase 解决"; }
  git diff --cached --quiet && skip "与 main 无差别"
  git commit -q -m "$TITLE" -m "分支 ${BRANCH}，经 merge_gate 验证。" -m "$TRAILER"
else
  git rebase -q "$BASE" >/dev/null 2>&1 || { git rebase --abort 2>/dev/null || true; fail "rebase 到 main 有冲突，原会话先 rebase 解决"; }
fi

# 防回退：分支把 main 历史里删过的文件加回来 → 拒收（旧分支带回旧实现，见 module-governance-11-05 §一.5）
ADDED="$(git diff --name-only --diff-filter=A "$BASE" HEAD)"
if [[ -n "$ADDED" ]]; then
  REVIVED="$(git log "$BASE" --since=2026-10-01 --diff-filter=D --name-only --format= | sort -u | grep -Fx -f <(printf '%s\n' "$ADDED") || true)"
  [[ -z "$REVIVED" || "${ALLOW_REVIVE:-}" == 1 ]] || fail "会加回 main 已删除的文件（旧实现回退），确认是有意恢复再用 ALLOW_REVIVE=1：$(echo "$REVIVED" | head -5 | tr '\n' ' ')"
fi
# 测试不得写死灵感包状态：新增行里出现 publish_state == "字面状态" 就拒收，用 tests/inspiration_state.py::assert_state_consistent
if git diff "$BASE" HEAD -- 'core/tests/' | grep -E '^\+' | grep -qE "publish_state[\"']?\]?\)? *[=!]= *[\"'](blocked|showcase|published|package_ready|retired)[\"']"; then
  fail "测试新增了写死灵感包状态的断言，改用 assert_state_consistent"
fi

# ---- 按改动路径定步骤和 Core pytest 范围（用户 11-05 晚定：合入只跑相关模块 + 跨端契约测试，全量只在发版前跑一次） ----
# PYT：测试文件列表（core/ 下相对路径），ALL = 全量；GATE_PYTEST=all 手动要求全量
CHANGED="$(git diff --name-only "$BASE"...HEAD)"
# 预检（只扫本分支改动的 .sh）：$VAR 紧跟全角字符在 bash 3.2 下会 unbound（11-06 16:20 发版崩过）。
# 只扫改动文件，不扫固定的工具目录——否则工具本身一改就全线阻塞（11-09 08:21 asr-android-961461 被误拒）。
B32_FILES=(); while IFS= read -r f; do [[ -f "$f" ]] && B32_FILES+=("$f"); done < <(git diff --name-only --diff-filter=ACMR "$BASE"...HEAD -- '*.sh')
if [[ ${#B32_FILES[@]} -gt 0 ]]; then
  bash "$HOME/Documents/pam-muse-ref/tools/check_bash32_vars.sh" "${B32_FILES[@]}" >&2 || fail "改动的脚本里有 bash 3.2 不兼容写法（\$VAR 后紧跟全角字符），改成 \${VAR}"
fi
PYT=""; WHY=""
add_pyt() { [[ "$PYT" == ALL ]] || PYT="$PYT $*"; }
# 改到 core/src/pam 下的模块：同名测试 + 引用这个模块的测试
add_related() {
  local f="$1" rel mod base pkg
  rel="${f#core/src/}"; rel="${rel%.py}"; rel="${rel%/__init__}"
  mod="$(echo "$rel" | tr '/' '.')"; base="${rel##*/}"; pkg="${mod%.*}"
  add_pyt $(cd core && { ls tests/test_${base}*.py 2>/dev/null; grep -lE "${mod//./[.]}([^a-zA-Z0-9_]|\$)" tests/*.py; grep -lE "from ${pkg//./[.]} import .*[^a-zA-Z0-9_]${base}([^a-zA-Z0-9_]|\$)" tests/*.py; } 2>/dev/null | sort -u)
}
want=" "; want() { local x; for x in "$@"; do [[ "$want" == *" $x "* ]] || want="$want$x "; done; }
while IFS= read -r f; do
  [[ -z "$f" ]] && continue
  if [[ "$f" =~ $CONTRACT_RE ]]; then want android macos core web; WHY="跨端契约 $f"; [[ "$f" == core/src/* ]] && add_related "$f"; continue; fi
  case "$f" in
    web/*)      want core web; add_pyt $CORE_FAST_web ;;
    android/*)  want core android; add_pyt $CORE_FAST_android ;;
    macos/*)    want core macos; add_pyt $CORE_FAST_macos ;;
    core/catalog/inspiration/*|core/tests/inspiration_state.py) want core; add_pyt 'tests/test_inspiration*.py' ;;
    core/tests/conftest.py|core/pyproject.toml|core/uv.lock) want core web; PYT=ALL; WHY="测试夹具/依赖 $f" ;;
    core/tests/*.py) want core; add_pyt "${f#core/}" ;;
    core/src/pam/*.py) want core web; add_related "$f" ;;
    core/src/pam/*) want core web; d="${f#core/src/pam/}"; add_pyt $(cd core && grep -lF "${d%%/*}" tests/*.py 2>/dev/null) ;;
    core/*|diary/*) want core web ;;
    *.md|docs/*|_notes/*|design/*|.kiro/*|prototype/*) want core ;;
    *)          want android macos core web; WHY="${WHY:-未归类路径 $f}" ;;
  esac
done <<< "$CHANGED"
[[ "${GATE_PYTEST:-}" == all ]] && { PYT=ALL; WHY="GATE_PYTEST=all"; }
[[ "$PYT" == ALL ]] || add_pyt $CORE_CONTRACT_TESTS        # 跨端契约测试每次都跑
# MVP 核心集-甲（e2e/mvp/core_a.toml 登记的测试文件 + 清单守卫）每次都跑；分支里还没有清单时跳过（用户 11-10 定）
if [[ "$PYT" != ALL && -f e2e/mvp/core_a.toml ]]; then
  add_pyt tests/test_mvp_core_manifest.py $(python3 -c 'import tomllib;print(" ".join(sorted({n.split("::")[0] for it in tomllib.load(open("e2e/mvp/core_a.toml","rb"))["item"] for n in it.get("tests",[])})))' 2>/dev/null)
fi
if [[ -n "$STEPS" ]]; then WHY="手动 STEPS${WHY:+；$WHY}"
else STEPS=""; for x in android macos core web; do [[ "$want" == *" $x "* ]] && STEPS="$STEPS $x"; done; STEPS="${STEPS# }"; [[ -n "$STEPS" ]] || STEPS=core; fi
: "${WHY:=按路径（$(echo "$CHANGED" | grep -c .) 个文件）}"
# 测试文件去重；通配展开在 core/ 下做（空列表也不炸）
if [[ "$PYT" != ALL && -n "$PYT" ]]; then PYT="$(cd core && for t in $PYT; do [[ -e "$t" ]] && echo "$t" || true; done | sort -u | tr '\n' ' ' || true)"; fi
N_PYT=$(wc -w <<< "$PYT" | tr -d ' ')
ev gate_steps "$BRANCH" steps="$STEPS" pytest="$([[ "$PYT" == ALL ]] && echo ALL || echo "$N_PYT files")"
note "STEPS ${BRANCH}：${STEPS}$([[ "$GATE_MODE" == fast ]] && echo "（fast：只测不构建）")；Core pytest：$([[ "$PYT" == ALL ]] && echo 全量 || { [[ $N_PYT -gt 8 ]] && echo "${N_PYT} 个测试文件" || echo "${PYT:-无}"; })（${WHY}）"

# 构建和 compileall 走 verify_build --quick；pytest 按上面的范围单独跑
# shellcheck disable=SC2086
# Android/macOS 构建和发版的 build-ota 共用一把锁（F107：两边 Gradle/swiftc 同时跑会偶发编译失败、卡死）
BUILD_LOCK=/tmp/pam-heavy-build.lock
if [[ "$GATE_MODE" == fast ]]; then VB=(bash ops/verify_build.sh); VB_STEPS=core   # --quick core = 只 compileall
elif [[ " $STEPS " == *" android "* || " $STEPS " == *" macos "* ]]; then lockf -s -t 0 "$BUILD_LOCK" true || echo "· 等重构建锁 ${BUILD_LOCK}（发版在构建）…"; VB=(lockf "$BUILD_LOCK" bash ops/verify_build.sh); else VB=(bash ops/verify_build.sh); fi
VB_STEPS="${VB_STEPS:-$STEPS}"
"${VB[@]}" --quick $VB_STEPS || fail "verify_build 未通过（日志 $WT/build/verify/）"
if [[ "$PYT" == ALL ]]; then
  # 全量：走 full_pytest.sh（daheng-cf 远端约 60 秒，不通再本机加锁跑；真浏览器用例本机补跑；同 SHA 通过过就跳过）
  t0=$SECONDS; echo "▶ core-pytest: 全量（full_pytest.sh）"
  PASSED="$HOME/Documents/pam-muse-ref/status/.full_pytest_gate" FULL_PYTEST_WHERE="$([[ "$GATE_TEST_WHERE" == local ]] && echo local || true)" bash "$TOOLS/full_pytest.sh" "$WT" \
    || fail "Core 全量 pytest 未通过（日志 $WT/build/verify/core-pytest-full.log）：$(grep -am1 -E '^(FAILED|ERROR) tests/' build/verify/core-pytest-full.log || tail -1 build/verify/core-pytest-full.log)"
  echo "✓ core-pytest 全量（$((SECONDS - t0))s）"
elif [[ -n "$PYT" ]]; then
  # shellcheck disable=SC2086
  PYT_FILES=($PYT)
  t0=$SECONDS; echo "▶ core-pytest@daheng: ${PYT_FILES[*]}"
  PYT_RC=0; PYT_WHERE=daheng
  REMOTE_PYTEST_FILES="${PYT_FILES[*]}" gate_remote core core-pytest || PYT_RC=$?
  if [[ $PYT_RC == 2 ]]; then
    PYT_WHERE=本机; PYT_RC=0; echo "▶ core-pytest@本机（回落）: ${PYT_FILES[*]}"
    # 和全量 verify_build 共用一把锁：本机同时只跑一个重的 Core pytest
    if [[ "$GATE_MODE" == fast ]]; then PL=(); else PL=(lockf "$VERIFY_FULL_LOCK"); lockf -s -t 0 "$VERIFY_FULL_LOCK" true || echo "· 等全量 verify_build 锁 ${VERIFY_FULL_LOCK} …"; fi
    (cd core && ${PL[@]+"${PL[@]}"} uv run pytest "${PYTEST_ARGS[@]}" "${PYT_FILES[@]}") > build/verify/core-pytest.log 2>&1 \
      || PYT_RC=$?
  elif [[ $PYT_RC == 0 ]]; then
    # remote_test.sh 不选的真浏览器用例（REMOTE_DESELECT，名单与 full_pytest.sh 同源）：属于本次文件的在本机补跑
    DESEL=""; for t in $(sed -n 's/^REMOTE_DESELECT="\${REMOTE_DESELECT:-\(.*\)}"$/\1/p' "$TOOLS/remote_test.sh"); do [[ " ${PYT_FILES[*]} " == *" ${t%%::*} "* ]] && DESEL="$DESEL $t"; done
    if [[ -n "$DESEL" ]]; then
      echo "· 本机补跑真浏览器用例 $(wc -w <<< "$DESEL" | tr -d ' ') 个"
      # shellcheck disable=SC2086
      (cd core && uv run pytest -q -p no:cacheprovider $DESEL) >> build/verify/core-pytest.log 2>&1 || PYT_RC=1
    fi
  fi
  if [[ ${PYT_RC:-0} != 0 ]]; then
    FAIL_IDS="$(grep -aE '^(FAILED|ERROR) tests/' build/verify/core-pytest.log 2>/dev/null | awk '{print $2}' | sort -u || true)"
    NFAIL=$(wc -l <<< "$FAIL_IDS" | tr -d ' ')
    if [[ -n "$FAIL_IDS" && $NFAIL -le 5 ]]; then
      note "FLAKY_RERUN ${BRANCH}：$NFAIL 个失败，本机单独重跑：$(tr '\n' ' ' <<< "$FAIL_IDS")"
      # shellcheck disable=SC2086
      if (cd core && uv run pytest -q -p no:cacheprovider $FAIL_IDS) >> build/verify/core-pytest.log 2>&1; then
        note "FLAKY_OK ${BRANCH}：重跑通过，不拦合入"
        { echo "$(date '+%F %T') ${BRANCH}"; echo "$FAIL_IDS"; } >> "$HOME/.pam/logs/flaky-tests.log"
        PYT_RC=0
      fi
    fi
    [[ ${PYT_RC} == 0 ]] || { grep -m1 -nE '(FAILED|Error|^E  )' build/verify/core-pytest.log >&2 || tail -20 build/verify/core-pytest.log >&2; fail "Core pytest 未通过（@${PYT_WHERE}，日志 $WT/build/verify/core-pytest.log）：$(grep -am1 -E '^(FAILED|ERROR) tests/' build/verify/core-pytest.log || tail -1 build/verify/core-pytest.log)"; }
  fi
  echo "✓ core-pytest@${PYT_WHERE}（$((SECONDS - t0))s）：$(grep -aE '[0-9]+ (passed|failed)' build/verify/core-pytest.log | tail -1 || tail -1 build/verify/core-pytest.log)"
fi
# web 单测：改了 web/ 就跑（11-06 DEFAULT_OFF 漏项就是 web 单测没进闸门）；分支里还没有 run_all.sh 时跳过
if [[ " $STEPS " == *" web "* && -f web/test/run_all.sh ]]; then
  # 先去 daheng（同步 web/、node_modules 按 package-lock 哈希缓存、chatLayout 用远端 headless chrome）；没跑起来才在本机 npm ci + run_all.sh
  t0=$SECONDS; echo "▶ web-unit@daheng: web/test/run_all.sh"
  WEB_RC=0; WEB_WHERE=daheng
  gate_remote web web-unit || WEB_RC=$?
  if [[ $WEB_RC == 2 ]]; then
    WEB_WHERE=本机; WEB_RC=0; echo "▶ web-unit@本机（回落）: web/test/run_all.sh"
    LOCKH="$(shasum -a 256 web/package-lock.json | cut -c1-16)"
    if [[ "$(cat web/node_modules/.gate-lockhash 2>/dev/null)" != "$LOCKH" ]]; then
      echo "▶ web npm ci（package-lock 变了）"; (cd web && npm ci --silent --no-audit --no-fund) > build/verify/web-npm.log 2>&1 || fail "web npm ci 失败（日志 $WT/build/verify/web-npm.log）"
      echo "$LOCKH" > web/node_modules/.gate-lockhash
    fi
    bash web/test/run_all.sh > build/verify/web-unit.log 2>&1 || WEB_RC=1
  fi
  [[ $WEB_RC == 0 ]] || fail "web 单测未通过（@${WEB_WHERE}，日志 $WT/build/verify/web-unit.log）：$(grep -am1 '^FAIL' build/verify/web-unit.log || tail -1 build/verify/web-unit.log)"
  echo "✓ web-unit@${WEB_WHERE}（$((SECONDS - t0))s）：$(tail -1 build/verify/web-unit.log)"
fi
# 本地冒烟 S1～S3（临时 Core 托管 web/dist，约 15 秒）：verify_build 刚构建过 web/dist；分支里还没有 e2e/test_smoke.py 时跳过
if [[ "$GATE_MODE" != fast && " $STEPS " == *" web "* && -f e2e/test_smoke.py && -d web/dist ]]; then
  t0=$SECONDS; echo "▶ smoke: E2E_TESTS=test_smoke.py e2e/run.sh"
  E2E_TESTS=test_smoke.py bash e2e/run.sh > build/verify/smoke.log 2>&1 || fail "本地冒烟未通过（日志 $WT/build/verify/smoke.log）：$(grep -m1 -E '^(FAILED|ERROR) ' build/verify/smoke.log || tail -1 build/verify/smoke.log)"
  echo "✓ smoke（$((SECONDS - t0))s）：$(tail -1 build/verify/smoke.log)"
fi

if [[ "${DRY_RUN:-}" == 1 ]]; then note "DRY_RUN_OK ${BRANCH} $(git rev-parse --short HEAD)"; ev gate_end "$BRANCH" result=DRY_RUN_OK; exit 0; fi

# main 在验证期间动了：只要不冲突就再 rebase 一次直接推（新进的提交已各自过过闸门）
if [[ "$GATE_BASE" == local ]]; then
  # 本机 main：update-ref 带旧值（CAS），10 个槽不会互相覆盖；main 被别的槽先推进了就 rebase 到新 main 再试（新进的提交已各自过过闸门）
  for i in $(seq 1 30); do
    if git update-ref -m "merge_gate ${BRANCH}" refs/heads/main HEAD "$BASE" 2>/dev/null; then note "MERGED ${BRANCH} → main $(git rev-parse --short HEAD)（本机，origin 由 main_sync 后台同步）"
      ev gate_end "$BRANCH" result=MERGED; ev merged "$BRANCH" sha="$(git rev-parse HEAD)"; break; fi
    [[ $i == 30 ]] && { note "RETRY ${BRANCH}：本机 main 连续 30 次 CAS 失败，放回队列"; exit 75; }
    BASE="$(git rev-parse refs/heads/main)"
    git rebase -q "$BASE" >/dev/null 2>&1 || { git rebase --abort 2>/dev/null || true; fail "验证期间 main 有冲突的新提交，原会话先 rebase 解决"; }
  done
else
for i in 1 2 3 4 5 6 7 8; do
  if PAM_MERGE_GATE=1 PAM_SKIP_PREPUSH=1 git push -q origin HEAD:main; then note "MERGED ${BRANCH} → main $(git rev-parse --short HEAD)"
    ev gate_end "$BRANCH" result=MERGED; ev merged "$BRANCH" sha="$(git rev-parse HEAD)"
    # 11-06 起改固定批次发版（12:00/17:00/23:00，见 status/release-schedule.md），合入不再触发防抖发版
    # bash "$HOME/Documents/pam-muse-ref/tools/release_kick.sh" mark "$BRANCH" || true   # 10 分钟防抖后发版（dev.yoli.familiar-release-kick）
    break; fi
  [[ $i == 8 ]] && fail "push main 连续失败"
  sleep $(( RANDOM % 8 ))   # 多个槽同时推：错开
  lockf -t 300 /tmp/pam-gate-fetch.lock "$HOME/Documents/pam-muse-ref/tools/with_timeout.sh" 120 git fetch -q origin || { sleep 15; continue; }   # 网络断：等一下再推，不误报冲突
  git rebase -q origin/main >/dev/null 2>&1 || { git rebase --abort 2>/dev/null || true; fail "验证期间 main 有冲突的新提交，重新排队"; }
done
fi

# 有 PR 就关掉并指向 main 上的提交；失败不影响合并结果
PR=$(gh pr list --head "$BRANCH" --state open --json number -q '.[0].number' 2>/dev/null || true)
[[ -n "$PR" ]] && gh pr close "$PR" -c "已经 merge_gate 验证并进 main：$(git rev-parse HEAD)" >/dev/null 2>&1 || true
