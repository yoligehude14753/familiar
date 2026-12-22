#!/bin/bash
# 干什么：把当前工作区（git 跟踪的文件 + 未提交改动）同步到远端机（默认取主机 profile 的 PAM_BUILD_HOST，REMOTE_HOST 可覆盖），只用 CPU 跑 Core pytest 和 web 单测（+ web 构建），日志拉回本机。
#   11-06 MVP 收缩起默认只跑 MVP 范围（REMOTE_SCOPE=mvp）：后置模块的测试文件不跑；REMOTE_SCOPE=all 跑全量。
# 怎么跑：在仓库任一 worktree 里 ~/Documents/pam-muse-ref/tools/remote_test.sh [core] [web]   （不带参数 = core web）
#   例：REMOTE_PYTEST_ARGS="-k modules" remote_test.sh core    结果：最后一行 REMOTE_TEST PASS|FAIL <秒> <日志目录>，退出码 0/1
#   11-10 给合并闸门加的旋钮：REMOTE_PYTEST_FILES="tests/test_a.py tests/test_b.py" 只跑这些文件（worker 数不超过文件数，范围自动 all）；
#     REMOTE_WEB_BUILD=0 web 步骤只跑单测不构建；REMOTE_CHROME=<远端 headless chrome 路径> 给 web/test/chatLayout.test.ts（默认取 profile 的 PAM_REMOTE_CHROME）。
#   并发：远端目录按分支名分（~/pam-remote-test/<分支 slug>），闸门各槽位的 worktree 分支名不同（merge-gate、merge-gate-1…），互不覆盖；同一目录用 flock 互斥（撞上退出码 3）。
# 需要：ssh 能免密到 REMOTE_HOST、git、python3；远端有带 core/.venv 的检出（默认拿 profile 的 PAM_REMOTE_REPO，或 ~/pam-remote-test/* 里别的分支目录）当底（只读拷贝，不改它）；远端 ~/.local/bin/uv；node 路径取 profile 的 PAM_NODE_BIN。
#   不碰 GPU（CUDA_VISIBLE_DEVICES 置空），不碰远端在跑的 pam-core（测试只用临时数据目录和随机端口）。
# ssh 代理：默认尊重 ~/.ssh/config；确需强制直连（跳过 ProxyJump / ControlMaster）时设 PAM_SSH_DIRECT=1（才加 -o ProxyCommand=none -o ProxyJump=none）。
set -uo pipefail
[[ "${PAM_SSH_DIRECT:-}" == 1 ]] && _PAM_DIRECT="-o ProxyCommand=none -o ProxyJump=none" || _PAM_DIRECT=""
# 主机（PAM_BUILD_HOST）与远端路径（PAM_REMOTE_*）默认只有这一个来源；只拿 profile，不改本进程 PATH / ERR trap。
# 降级是既有契约：本脚本会被单文件拷到别处用（core/tests/test_ops_scripts.py 就是这么跑的），那时旁边没有 release_env.sh，
# 下面每一处都退回**迁移前的默认值**（老主机 / REMOTE_PATH 里的 $HOME/.local/bin 与旧 node 目录 / Playwright 的 chrome-headless-shell）。
# 带 legacy-default 标记的行就是这些降级值，不要当新硬编码删掉：删了单文件拷贝那条路就不通（uv、node 都在那些目录里）。
_release_env="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/release_env.sh"
if [[ -f "$_release_env" ]]; then
  PAM_ENV_PROFILE_ONLY=1 source "$_release_env"
else
  echo "· 旁边没有 release_env.sh（${_release_env}）：退回迁移前的默认主机与远端 PATH / chrome" >&2
fi

REMOTE_HOST="${REMOTE_HOST:-${PAM_BUILD_HOST:-ai@192.168.199.118}}"            # 默认取主机 profile；显式给 REMOTE_HOST 仍然优先；尾值是 legacy-default
# 构建机直连：不走 ~/.ssh/config 的 ControlMaster/ProxyJump（full_pytest.sh 已 export -f 同名 ssh 函数时沿用它的）
if [[ "$REMOTE_HOST" == "${PAM_BUILD_HOST:-ai@192.168.199.118}" ]] && ! declare -F ssh >/dev/null; then   # 尾值 legacy-default：迁移前就是比这一台
  PAM_SSH_OPTIONS="${PAM_SSH_OPTIONS:--o BatchMode=yes -o ConnectTimeout=15 -o ControlMaster=no -o ControlPath=none $_PAM_DIRECT}"
  export RSYNC_RSH="/usr/bin/ssh $PAM_SSH_OPTIONS"
  ssh() { command /usr/bin/ssh $PAM_SSH_OPTIONS "$@"; }
fi
REPO="${REPO:-$(git rev-parse --show-toplevel 2>/dev/null)}"
BRANCH="$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || echo detached)"
# 游离 HEAD（发版 worktree、合并员的校验 worktree 等）原来都落到同一个远端目录 HEAD：互相抢锁（「同一分支已有一次在跑」）、还会把不同提交的文件同步到一起。改成按 worktree 目录名分开。
if [ "$BRANCH" = "HEAD" ] || [ "$BRANCH" = "detached" ]; then BRANCH="detached-$(basename "$REPO")"; fi
SLUG="$(printf %s "$BRANCH" | tr -c 'A-Za-z0-9._-' '-' | cut -c1-60)"
REMOTE_ROOT="${REMOTE_ROOT:-pam-remote-test}"                 # 相对远端 ~；每个分支一个目录，不与线上的 ~/personal-ai-muse 共用
REMOTE_DIR="${REMOTE_DIR:-$REMOTE_ROOT/$SLUG}"
# node：路径取 profile 的 PAM_NODE_BIN（heyi 上是 /usr/bin 的 v22，daheng 时是 tools/node/bin 的 v24）。不用 nvm 的 v25：它自带实验性 localStorage 全局，web/test/env-stub.ts 的 ??= 桩不生效，chatOps/client 等 4 个单测假失败（11-06 实测）
REMOTE_PATH="${REMOTE_PATH:-${PAM_REMOTE_HOME:+$PAM_REMOTE_HOME/.local/bin:$PAM_NODE_BIN:/usr/bin:/usr/local/bin:/bin}}"
_LEGACY_REMOTE_PATH='$HOME/.local/bin:$HOME/pam-android-build/tools/node/bin:/usr/bin:/usr/local/bin:/bin'   # legacy-default：迁移前的 REMOTE_PATH（单引号，$HOME 留到远端展开）
REMOTE_PATH="${REMOTE_PATH:-$_LEGACY_REMOTE_PATH}"
REMOTE_WORKERS="${REMOTE_WORKERS:-24}"                        # 128 核，同机还有别的任务和多个闸门槽位并发，每次只用 24 个 worker + nice 10
# 只跑指定测试文件（core/ 下相对路径，空格分隔）：合并闸门按改动路径选文件；worker 数不超过文件数（--dist loadfile 按文件分，多了白开）
REMOTE_PYTEST_FILES="${REMOTE_PYTEST_FILES:-}"
if [ -n "$REMOTE_PYTEST_FILES" ]; then nf=$(wc -w <<< "$REMOTE_PYTEST_FILES" | tr -d ' '); [ "$nf" -lt "$REMOTE_WORKERS" ] && REMOTE_WORKERS=$nf; REMOTE_SCOPE=all; fi
REMOTE_WEB_TESTS="${REMOTE_WEB_TESTS:-}"   # 只跑这些 web 单测（名字不带 .test.ts，空格分隔）；空 = 全部
REMOTE_WEB_BUILD="${REMOTE_WEB_BUILD:-1}"                     # 0 = web 步骤只跑单测，不 npm run build（闸门 fast 模式）
_LEGACY_REMOTE_CHROME='$HOME/.cache/ms-playwright/chromium_headless_shell-1248/chrome-headless-shell-linux64/chrome-headless-shell'   # legacy-default：迁移前的默认（$HOME 留到远端展开）
REMOTE_CHROME="${REMOTE_CHROME:-${PAM_REMOTE_CHROME:-$_LEGACY_REMOTE_CHROME}}"   # web/test/chatLayout.test.ts 读 CHROME；默认取 profile
REMOTE_NPM_REGISTRY="${REMOTE_NPM_REGISTRY:-https://registry.npmmirror.com}"
# 要真浏览器（Playwright 自带 chromium + x11vnc）的 7 个用例：heyi 没装 x11vnc，默认不选；这几个由 full_pytest.sh 在本机补跑（云电脑是 MVP 核心，不能丢）
REMOTE_DESELECT="${REMOTE_DESELECT:-tests/test_browser.py::test_runtime_playwright_local tests/test_browser.py::test_runtime_playwright_example_com tests/test_browser.py::test_browse_end_to_end_real_browser tests/test_inspiration_productivity_a_172.py::test_browser_live_updates_invalid_input_and_safe_text tests/test_browser_runtime.py::test_program_clicks_from_rgba_frame_and_cleans_runner tests/test_browser_runtime.py::test_program_infinite_loop_times_out_and_browser_still_works tests/test_browser_runtime.py::test_auto_view_reports_snapshot_failure_and_returns_text}"
# 每个分支一个固定的 pytest 临时目录（--basetemp 每次开跑会先清空它）：不然 /tmp/pytest-of-ai 里每次留一份约 10 GB，11-15 实测留了 24 份、构建机根盘一度 92%（运维报告 磁盘与远程测试洁净 A.5）。
# 跑完由远端脚本的 trap 删（pytest 成功、或脚本被中断就删；失败留现场，全机只留最近 1 份），不再依赖「脚本走到最后一行」；11-20 起 ops/tmp_clean.py 的每小时定时器兜底。
# 路径用校验和而不是分支名：分支名最长 60 字符，加上 popen-gwNN/测试名，unix socket 路径会超 108 字节。
REMOTE_PYTEST_TMP="/tmp/pamt-$(printf %s "$SLUG" | cksum | cut -d' ' -f1)"
# 清理函数的规范副本在 ops/lib/basetemp_guard.sh（测试校验这里与它逐字相同）；内联是因为本脚本会被单文件拷到 ~/Documents/pam-muse-ref/tools 使用
IFS= read -r -d '' PAMT_GUARD <<'GUARD_EOF'
# >>> basetemp-guard（规范副本：ops/lib/basetemp_guard.sh；remote_test.sh 和 release/merger/daheng/run_core.sh 里各内联一份，core/tests/test_ops_scripts.py 校验三份逐字相同）
# 测试用的 pytest --basetemp 跑完必须删掉，否则每跑一次全量在 daheng 的 /tmp 留 15–17 GB（11-20 盘点：每天净增约 95 GB）。
# PAMT_TMP 只给单测改 /tmp 的位置，线上不设。
# 用法：先 `trap 'pamt_finish "$BT" "${PT_RC:-}"' EXIT; trap 'PT_RC=intr; exit 143' HUP INT TERM`，pytest 跑完把它的退出码放进 PT_RC。
# 只删自己这次指定的路径，且必须在白名单前缀之下：/tmp/pamt-* /tmp/pt-* ~/pam-remote-test/<本次>/build/bt；成功或被中断立刻删，失败留现场（全机只留最近 1 份，其余带标记的同类目录删掉）。
pamt_safe() {
  case "$1" in *..*|*[[:space:]]*|"") return 1 ;; esac
  case "$1" in "${PAMT_TMP:-/tmp}"/pamt-?*|"${PAMT_TMP:-/tmp}"/pt-?*|"$HOME"/pam-remote-test/?*/build/bt|"$HOME"/pam-remote-test/?*/build/bt/?*) return 0 ;; esac
  return 1
}
pamt_finish() {
  local bt="$1" rc="${2:-}" d
  pamt_safe "$bt" || { echo "basetemp 不在白名单前缀下，不清理：$bt" >&2; return 0; }
  [ -d "$bt" ] || return 0
  case "$rc" in
    0|intr) rm -rf -- "$bt" ;;
    *) touch "$bt/.pam-keep-fail"
       for d in "${PAMT_TMP:-/tmp}"/pamt-* "${PAMT_TMP:-/tmp}"/pt-*; do [ "$d" != "$bt" ] && [ -f "$d/.pam-keep-fail" ] && pamt_safe "$d" && rm -rf -- "$d"; done ;;
  esac
  return 0
}
# <<< basetemp-guard
GUARD_EOF
REMOTE_PYTEST_ARGS="${REMOTE_PYTEST_ARGS:--q -rA -p no:cacheprovider --basetemp=$REMOTE_PYTEST_TMP -n $REMOTE_WORKERS --dist loadfile $(for t in $REMOTE_DESELECT; do printf -- '--deselect %s ' "$t"; done)}"
# MVP 范围（pam-muse-ref 记忆 familiar-mvp-scope，11-06）：后置模块的 Core 测试文件和 web 单测不跑。加回一个模块 = 从这里删掉它那几项
REMOTE_SCOPE="${REMOTE_SCOPE:-mvp}"
MVP_SKIP_CORE="${MVP_SKIP_CORE:-test_inspiration*.py test_feed_*.py test_ideas_prompts.py test_pipelines.py test_pipeline_quality.py test_diary.py test_relationships.py test_skills.py test_search.py
  test_companion_*.py test_memory_companion.py test_proactive_companion.py test_restraint.py test_persona_undo.py test_voice.py test_computer_tools.py test_clipboard_tool.py
  test_desktop_hybrid.py test_hybrid_sessions.py test_bots_groups.py test_comm.py test_workflows.py test_s1_workflow.py test_mail_tool.py test_calendar_tool.py
  test_mobile_tools.py test_contacts_tool.py test_compute_share.py test_share_receive.py test_share_e2e_relay.py test_ha.py test_ha_public.py test_ha_lock.py}"
MVP_SKIP_WEB="${MVP_SKIP_WEB:-inspiration}"   # web/test/<名字>.test.ts
if [ "$REMOTE_SCOPE" = mvp ]; then
  REMOTE_PYTEST_ARGS="$REMOTE_PYTEST_ARGS $(for g in $MVP_SKIP_CORE; do printf -- '--ignore-glob=tests/%s ' "$g"; done)"
else MVP_SKIP_WEB=""; fi
REMOTE_LAT_SCALE="${REMOTE_LAT_SCALE:-3}"                      # 并行负载下时延断言放宽倍数（同 verify_build.sh）
REMOTE_UV_INDEX="${REMOTE_UV_INDEX:-https://mirrors.aliyun.com/pypi/simple/}"  # 远端直连 pypi.org 下包会卡住，走镜像
LOCAL_LOGS="${LOCAL_LOGS:-$HOME/.pam/logs/remote-test}"
STEPS=("$@"); [ ${#STEPS[@]} -gt 0 ] || STEPS=(core web)

[ -n "$REPO" ] || { echo "不在 git 仓库里"; exit 2; }
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$LOCAL_LOGS/$SLUG-$STAMP"; mkdir -p "$OUT"
T0=$(date +%s)
echo "分支 $BRANCH @ $(git -C "$REPO" rev-parse --short HEAD) → $REMOTE_HOST:~/$REMOTE_DIR  步骤：${STEPS[*]}  范围：$REMOTE_SCOPE"

# 1. 同步：整仓 318 MB（灵感媒体占 220 MB），Mac 不在局域网时只能走 Tailscale（11-05 实测 11～20 KB/s），所以只传差异：
#    a. 远端目录第一次用时，在远端本机从 ${REMOTE_SEED}（远端部署着的那份，含灵感媒体和 core/.venv）拷一份当底，不经网络，只读不改；
#       .venv 也拷：有了底 uv sync 只补 pytest 这些开发依赖；拷来后 core-venv-fix 把 bin/ 的 shebang 改指本目录；
#    b. 清单 = git 跟踪的文件（含未提交改动、没被忽略的新文件）。清单压缩后发过去，远端删掉不在清单里的文件和删完后留下的空目录（保留 .venv / node_modules / build），
#       回传每个文件的 sha1；本机只把 sha1 不同或远端没有的文件打成 tar.gz 传过去。
REMOTE_SEED="${REMOTE_SEED:-}"   # 空 = 远端 ~/$REMOTE_ROOT 下最近同步过的分支目录，没有就用 profile 的 PAM_REMOTE_REPO
_SEED_DEFAULT="${PAM_REMOTE_REPO:-~/personal-ai-muse}"   # legacy-default：迁移前的兜底是远端旧仓（裸写进远端脚本，靠远端展开 ~）
BATCH_KB="${BATCH_KB:-3000}"     # 每批传多少 KB；链路断了重跑本脚本，已传完的批次按 sha1 自动跳过
# 测试不读的目录不传（截图、设计稿、.kiro 规格、原型；docs/ 和 diary/ 测试要读，不能排除），按正则排除；改了测试开始读它们时从这里删掉对应项
SYNC_EXCLUDE="${SYNC_EXCLUDE:-^(\.kiro/|design/|prototype/|[^/]+/screenshots/|android/app/src/main/res/(drawable|mipmap)[^/]*/.*\.(png|webp)$)}"
LIST="$OUT/files.txt"
(cd "$REPO" && git ls-files -z --cached --others --exclude-standard | \
  SYNC_EXCLUDE="$SYNC_EXCLUDE" python3 -c 'import os,re,sys; x=re.compile(os.environ["SYNC_EXCLUDE"]); sys.stdout.write("".join(p+"\n" for p in sys.stdin.read().split("\0") if p and os.path.isfile(p) and not x.search(p)))') > "$LIST"
SUMS_PY='import hashlib,os,shutil,sys
keep=set(l for l in sys.stdin.read().split("\n") if l)
skip={".venv","node_modules","build",".git","__pycache__",".pytest_cache"}
for root,dirs,files in os.walk("."):
    dirs[:]=[d for d in dirs if d not in skip]
    for f in files:
        p=os.path.relpath(os.path.join(root,f))
        if p not in keep: os.remove(p)
        else: print(hashlib.sha1(open(p,"rb").read()).hexdigest(), p)
# 11-15：删完文件后留下的空目录（和只剩 __pycache__ 的目录）也要清：别的分支遗留的 core/src/pam/seeds/skills/<名字>/ 删光文件后成了空目录，
# 测试按目录名枚举技能种子（test_skill_page 抛 KeyError: amap），文件级清理看不见它们。skip 里的目录（.venv / node_modules / build 等）不进、不删。
alld=[]
for root,dirs,files in os.walk("."):
    dirs[:]=[d for d in dirs if d not in skip]
    alld.extend(os.path.join(root,d) for d in dirs)
for d in reversed(alld):   # 先子后父
    try:
        if not [e for e in os.listdir(d) if e!="__pycache__"]: shutil.rmtree(d,ignore_errors=True)
    except OSError: pass'
gzip -c "$LIST" | ssh -o ConnectTimeout=10 "$REMOTE_HOST" "set -e; if [ ! -d ~/$REMOTE_DIR/core ]; then mkdir -p ~/$REMOTE_DIR;
    seed=\"$REMOTE_SEED\"; [ -n \"\$seed\" ] || seed=\$(ls -td ~/$REMOTE_ROOT/*/core 2>/dev/null | grep -v \"/$SLUG/core\" | head -1 | xargs -r dirname); [ -n \"\$seed\" ] || seed=$_SEED_DEFAULT
    [ -n \"\$seed\" ] || { echo \"没有可拷的底：REMOTE_SEED、同机别的分支目录、profile 的 PAM_REMOTE_REPO 都没有\" >&2; exit 4; }
    case \"\$seed\" in /*) ;; *) seed=~/\$seed ;; esac; echo \"拷底：\$seed\" >&2
    rsync -a --exclude=/web/node_modules --exclude=build --exclude=.pam --exclude=.remote_files.txt --exclude=__pycache__ \"\$seed/\" ~/$REMOTE_DIR/; fi
    cd ~/$REMOTE_DIR && gunzip -c | python3 -c '$SUMS_PY' | gzip -c" 2>"$OUT/sync.log" | gunzip -c > "$OUT/remote_sums.txt" \
  || { tail -5 "$OUT/sync.log"; echo "REMOTE_TEST FAIL $(( $(date +%s)-T0 ))s ssh 不通或拷底失败"; exit 1; }
(cd "$REPO" && python3 - "$LIST" "$OUT/remote_sums.txt" > "$OUT/changed.txt" <<'PY'
import hashlib, sys
remote = dict(reversed(l.split(" ", 1)) for l in open(sys.argv[2]).read().splitlines() if " " in l)
for p in open(sys.argv[1]).read().splitlines():
    if remote.get(p) != hashlib.sha1(open(p, "rb").read()).hexdigest():
        print(p)
PY
)
NCH=$(wc -l < "$OUT/changed.txt" | tr -d ' ')
echo "要传 $NCH 个文件（$(cd "$REPO" && tr '\n' '\0' < "$OUT/changed.txt" | xargs -0 du -ck 2>/dev/null | tail -1 | cut -f1) KB）"
# 分批：按累计大小切成若干批，每批一条 ssh；某批失败重试 2 次，仍失败就退出（重跑脚本从未传完的文件继续）
(cd "$REPO" && python3 - "$OUT/changed.txt" "$BATCH_KB" "$OUT/batch" <<'PY'
import os, sys
paths, lim, pre = open(sys.argv[1]).read().splitlines(), int(sys.argv[2]) * 1000, sys.argv[3]
batches, cur, size = [], [], 0
for p in paths:
    cur.append(p); size += os.path.getsize(p)
    if size >= lim: batches.append(cur); cur, size = [], 0
if cur: batches.append(cur)
for i, b in enumerate(batches): open(f"{pre}.{i:04d}", "w").write("\n".join(b) + "\n")
PY
)
for b in "$OUT"/batch.*; do
  [ -f "$b" ] || continue
  for try in 1 2 3; do
    (cd "$REPO" && COPYFILE_DISABLE=1 tar -czf - -T "$b") | \
      ssh -o ConnectTimeout=15 -o ServerAliveInterval=15 "$REMOTE_HOST" "cd ~/$REMOTE_DIR && tar -xzf - 2>&1 | grep -v 'unknown extended header' ; true" >> "$OUT/sync.log" 2>&1 && break
    [ $try = 3 ] && { echo "REMOTE_TEST FAIL $(( $(date +%s)-T0 ))s 同步断在 $(basename "$b")，重跑本脚本会从这里接着传"; exit 1; }
    sleep 5
  done
  echo "  已传 $(basename "$b") $(( $(date +%s)-T0 ))s"
done
echo "同步完成 $(( $(date +%s)-T0 ))s"

# 2. 远端跑：同目录加锁，避免同一分支两次并发；nice 降优先级；日志写在远端 build/remote/
STEPS_STR="${STEPS[*]}"
IFS= read -r -d '' REMOTE_SCRIPT <<EOF   # 不用 $(cat <<EOF)：bash 在命令替换里解析 case 的 ;; 会报语法错
set -uo pipefail
export PATH="$REMOTE_PATH" CUDA_VISIBLE_DEVICES="" PAM_TEST_LAT_SCALE="$REMOTE_LAT_SCALE" UV_LINK_MODE=copy UV_INDEX_URL="$REMOTE_UV_INDEX"
export CHROME="$REMOTE_CHROME" npm_config_registry="$REMOTE_NPM_REGISTRY"
cd ~/$REMOTE_DIR && mkdir -p build/remote
exec 9>build/remote.lock; flock -n 9 || { echo "同一分支已有一次在跑"; exit 3; }
rm -f build/remote/*.log
RC=0
step() { local n=\$1; shift; local t=\$(date +%s); if "\$@" > build/remote/\$n.log 2>&1; then echo "OK   \$n \$(( \$(date +%s)-t ))s"; STEP_RC=0; else echo "FAIL \$n \$(( \$(date +%s)-t ))s"; tail -30 build/remote/\$n.log; RC=1; STEP_RC=1; fi; }
$PAMT_GUARD
for s in $STEPS_STR; do case \$s in
  core)
    # 拷来的 .venv 里 bin/ 脚本 shebang 写死底目录的解释器：改指本目录（幂等）
    step core-venv-fix bash -c 'cd core/.venv/bin 2>/dev/null || exit 0; me=\$(cd .. && pwd); for f in *; do [ -f "\$f" ] && head -c2 "\$f" | grep -q "#!" && sed -i "1s|^#!.*/core/\\.venv/bin/python|#!\$me/bin/python|" "\$f"; done; true'
    step core-sync bash -c 'cd core && uv sync --quiet --frozen'
    BT="$REMOTE_PYTEST_TMP"; PT_RC=""; trap 'pamt_finish "\$BT" "\${PT_RC:-}"' EXIT; trap 'PT_RC=intr; exit 143' HUP INT TERM
    # 用 python -m pytest：.venv 是从别的分支目录拷来的底，bin/pytest 的 shebang 还指着那个目录的解释器和旧 pam（11-06 因此 57 个假失败）
    step core-pytest bash -c "ulimit -n 65536 2>/dev/null; cd core && nice -n 10 uv run --frozen python -m pytest $REMOTE_PYTEST_ARGS $REMOTE_PYTEST_FILES"
    # 无论成败：trap 在脚本退出（含 ssh 断开、被 kill）时按 pytest 的退出码清 basetemp；成功立即删，失败只留最近 1 份现场
    PT_RC=\$STEP_RC ;;
  web)
    # node_modules 按 package-lock 哈希缓存；本目录没有时先找同机别的分支目录里同哈希的整份拷过来（本地 cp 几秒），都没有才 npm ci
    step web-npm-ci bash -c 'cd web && h=\$(sha256sum package-lock.json | cut -c1-16); [ -f node_modules/.lock-\$h ] && exit 0
      src=\$(ls -d ~/$REMOTE_ROOT/*/web/node_modules/.lock-\$h 2>/dev/null | head -1)
      if [ -n "\$src" ]; then rm -rf node_modules && cp -a "\$(dirname "\$src")" node_modules && echo "node_modules 拷自 \$src"; else rm -rf node_modules && npm ci --no-audit --no-fund && touch node_modules/.lock-\$h; fi'
    if [ -f web/test/run_all.sh ]; then
      wt=\$(cd web/test && ls *.test.ts | sed 's/\\.test\\.ts\$//' | grep -vxE "${MVP_SKIP_WEB:-__none__}" | { if [ -n "$REMOTE_WEB_TESTS" ]; then grep -xE "$(tr ' ' '|' <<< "$REMOTE_WEB_TESTS")"; else cat; fi; } | tr '\\n' ' ')
      step web-unit bash web/test/run_all.sh \$wt
    else echo "SKIP web-unit（分支里没有 web/test/run_all.sh）"; fi
    [ "$REMOTE_WEB_BUILD" = 0 ] || step web-build bash -c 'cd web && nice -n 10 npm run -s build' ;;
  *) echo "未知步骤 \$s"; RC=2 ;;
esac; done
exit \$RC
EOF
ssh "$REMOTE_HOST" "bash -s" <<<"$REMOTE_SCRIPT" 2>&1 | tee "$OUT/summary.log"
RC=${PIPESTATUS[0]}

# 3. 拉回远端日志
rsync -a "$REMOTE_HOST:$REMOTE_DIR/build/remote/" "$OUT/" > /dev/null 2>&1
grep -hE '^[0-9]+ (passed|failed)|passed|failed' "$OUT/core-pytest.log" 2>/dev/null | tail -1
SECS=$(( $(date +%s)-T0 ))
[ "$RC" = 0 ] && echo "REMOTE_TEST PASS ${SECS}s $OUT" || echo "REMOTE_TEST FAIL ${SECS}s $OUT"
exit $([ "$RC" = 0 ] && echo 0 || echo 1)
