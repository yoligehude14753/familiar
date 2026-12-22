#!/bin/bash
# 干什么：Web / 公开站点测试统一入口（node:test，不引入新框架）。
#   默认逐个 rolldown 打包 web/test/*.test.ts 后用 node --test 跑；site/test/*.test.mjs 直接 node --test。
#   每个文件独立临时目录、HOME/XDG/TMPDIR、env 与空闲端口；构建 / 收集 / 执行分层报错。
#   空模块、零用例、全跳过、全 cancelled 或全 todo 均不算通过；部分 skip 仅在 pass>0 且无
#   fail/cancelled/todo 时按真实数量计入。
# 怎么跑：
#   web/test/run_all.sh                         跑全部 web 单测（原行为）
#   web/test/run_all.sh modules client          按文件名/路径片段过滤（原行为）
#   web/test/run_all.sh --group annual          按业务组跑
#   web/test/run_all.sh --group first-screen --group people
#   web/test/run_all.sh --group site-worker     只跑站点 Worker 契约
#   web/test/run_all.sh --group rc6             年报 + 跨端静态契约 + 站点年报契约
#   web/test/run_all.sh --list                  列出可选文件
#   业务组：web / site / all / annual / first-screen / people / cross-platform / site-worker / rc6
#   退出码：0 全部通过；1 有失败/超时/零实际通过/全跳过等质量问题；2 收集或环境错误（含未知业务组、未选中任何文件）。
# 需要：web/node_modules（web 单测）；node、python3（端口提示）；不连 Core，不跑 Gradle。
set -uo pipefail
WEB="$(cd "$(dirname "$0")/.." && pwd)"
ROOT="$(dirname "$WEB")"

usage() {
  cat <<'EOF'
用法：web/test/run_all.sh [--group 组名]... [--list] [文件名片段...]
组名：web site all annual first-screen people cross-platform site-worker rc6
  --list  列出选中的测试文件（不运行）
  -h      显示本帮助
EOF
}

LIST=0
GROUP_ARGS=""
FILTERS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --group)
      [ $# -ge 2 ] || { echo "FAIL [collect] --group 缺少组名" >&2; exit 2; }
      GROUP_ARGS="$GROUP_ARGS ${2//,/ }"
      shift 2
      ;;
    --group=*)
      v="${1#--group=}"
      GROUP_ARGS="$GROUP_ARGS ${v//,/ }"
      shift
      ;;
    --list)
      LIST=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    --)
      shift
      while [ $# -gt 0 ]; do
        FILTERS[${#FILTERS[@]}]="$1"
        shift
      done
      ;;
    -*)
      echo "FAIL [collect] 未知参数：$1" >&2
      usage >&2
      exit 2
      ;;
    *)
      FILTERS[${#FILTERS[@]}]="$1"
      shift
      ;;
  esac
done

SEL_IDS=()
SEL_FILES=()
SEL_KINDS=()

is_selected() {
  local needle="$1" i=0
  while [ $i -lt ${#SEL_IDS[@]} ]; do
    [ "${SEL_IDS[$i]}" = "$needle" ] && return 0
    i=$((i + 1))
  done
  return 1
}

add_test() { # id  repo-relative-path  kind
  local id="$1" rel="$2" kind="$3"
  if ! is_selected "$id"; then
    SEL_IDS[${#SEL_IDS[@]}]="$id"
    SEL_FILES[${#SEL_FILES[@]}]="$rel"
    SEL_KINDS[${#SEL_KINDS[@]}]="$kind"
  fi
}

add_web_glob() {
  local f base id
  for f in "$WEB"/test/*.test.ts; do
    [ -f "$f" ] || continue
    base="$(basename "$f")"
    id="${base%.test.ts}"
    add_test "$id" "web/test/$base" web
  done
}

add_site_glob() {
  local f base id
  for f in "$ROOT"/site/test/*.test.mjs; do
    [ -f "$f" ] || continue
    base="$(basename "$f")"
    id="site/${base%.test.mjs}"
    add_test "$id" "site/test/$base" site
  done
}

select_group() {
  local g="$1"
  case "$g" in
    web|web-all)
      add_web_glob
      ;;
    site|site-all)
      add_site_glob
      ;;
    all)
      add_web_glob
      add_site_glob
      ;;
    annual)
      add_test annualReportShare web/test/annualReportShare.test.ts web
      add_test annualReportViewerProtocol web/test/annualReportViewerProtocol.test.ts web
      add_test rc6AnnualContract web/test/rc6AnnualContract.test.ts web
      add_test widgetCards web/test/widgetCards.test.ts web
      add_test site/rc6AnnualContract site/test/rc6AnnualContract.test.mjs site
      add_test site/worker site/test/worker.test.mjs site
      ;;
    first-screen)
      add_test firstScreen web/test/firstScreen.test.ts web
      ;;
    people)
      add_test peopleGroups web/test/peopleGroups.test.ts web
      ;;
    cross-platform)
      add_test rc6AnnualContract web/test/rc6AnnualContract.test.ts web
      add_test rc6CrossPlatformContract web/test/rc6CrossPlatformContract.test.ts web
      add_test site/rc6AnnualContract site/test/rc6AnnualContract.test.mjs site
      ;;
    site-worker)
      add_test site/worker site/test/worker.test.mjs site
      add_test site/rc6AnnualContract site/test/rc6AnnualContract.test.mjs site
      ;;
    rc6)
      add_test rc6AnnualContract web/test/rc6AnnualContract.test.ts web
      add_test rc6CrossPlatformContract web/test/rc6CrossPlatformContract.test.ts web
      add_test site/rc6AnnualContract site/test/rc6AnnualContract.test.mjs site
      ;;
    *)
      echo "FAIL [collect] 未知业务组：$g" >&2
      usage >&2
      exit 2
      ;;
  esac
}

if [ -n "$GROUP_ARGS" ]; then
  # 先把组名读入位置参数，再逐个选；位置参数原本就是命令行参数，筛选条件已存进 FILTERS。
  set -- $GROUP_ARGS
  for g in "$@"; do
    select_group "$g"
  done
else
  add_web_glob
fi

# 位置参数过滤：匹配 id 或相对路径任意片段。
if [ ${#FILTERS[@]} -gt 0 ]; then
  KEEP_IDS=()
  KEEP_FILES=()
  KEEP_KINDS=()
  i=0
  while [ $i -lt ${#SEL_IDS[@]} ]; do
    hit=0
    j=0
    while [ $j -lt ${#FILTERS[@]} ]; do
      k="${FILTERS[$j]}"
      case "${SEL_IDS[$i]}" in *"$k"*) hit=1 ;; esac
      case "${SEL_FILES[$i]}" in *"$k"*) hit=1 ;; esac
      j=$((j + 1))
    done
    if [ "$hit" = 1 ]; then
      KEEP_IDS[${#KEEP_IDS[@]}]="${SEL_IDS[$i]}"
      KEEP_FILES[${#KEEP_FILES[@]}]="${SEL_FILES[$i]}"
      KEEP_KINDS[${#KEEP_KINDS[@]}]="${SEL_KINDS[$i]}"
    fi
    i=$((i + 1))
  done
  if [ ${#KEEP_IDS[@]} -gt 0 ]; then
    SEL_IDS=("${KEEP_IDS[@]}")
    SEL_FILES=("${KEEP_FILES[@]}")
    SEL_KINDS=("${KEEP_KINDS[@]}")
  else
    SEL_IDS=()
    SEL_FILES=()
    SEL_KINDS=()
  fi
fi

if [ "$LIST" = 1 ]; then
  echo "业务组：web site all annual first-screen people cross-platform site-worker rc6"
  i=0
  while [ $i -lt ${#SEL_IDS[@]} ]; do
    printf '%-10s %-34s %s\n' "${SEL_KINDS[$i]}" "${SEL_IDS[$i]}" "${SEL_FILES[$i]}"
    i=$((i + 1))
  done
  exit 0
fi

if [ ${#SEL_IDS[@]} -eq 0 ]; then
  echo "FAIL [collect] 没有匹配到任何测试文件（组：${GROUP_ARGS:-web}；过滤：${FILTERS[*]:-无}）" >&2
  exit 2
fi

MISSING=0
HAS_WEB=0
i=0
while [ $i -lt ${#SEL_IDS[@]} ]; do
  if [ ! -s "$ROOT/${SEL_FILES[$i]}" ]; then
    echo "FAIL [collect] 测试文件缺失或为空：${SEL_FILES[$i]}" >&2
    MISSING=$((MISSING + 1))
  fi
  [ "${SEL_KINDS[$i]}" = web ] && HAS_WEB=1
  i=$((i + 1))
done
[ "$MISSING" -eq 0 ] || exit 2

NODE_BIN="${NODE_BIN:-$(command -v node || true)}"
if [ -z "$NODE_BIN" ] || [ ! -x "$NODE_BIN" ]; then
  echo "FAIL [env] 找不到可执行 node" >&2
  exit 2
fi
NODE_DIR="$(cd "$(dirname "$NODE_BIN")" && pwd)"
NODE_BIN="$NODE_DIR/$(basename "$NODE_BIN")"
RD="$WEB/node_modules/.bin/rolldown"
if [ "$HAS_WEB" = 1 ] && [ ! -x "$RD" ]; then
  echo "FAIL [env] 缺 web/node_modules（先 cd web && npm ci）" >&2
  exit 2
fi

TMP_PARENT="${WEB_TEST_TMPDIR:-${TMPDIR:-/tmp}}"
mkdir -p "$TMP_PARENT" 2>/dev/null || { echo "FAIL [env] 无法创建临时目录父级：$TMP_PARENT" >&2; exit 2; }
[ "$TMP_PARENT" = / ] || TMP_PARENT="${TMP_PARENT%/}"
TMP="$(mktemp -d "$TMP_PARENT/pam-webtest-XXXXXX")" || { echo "FAIL [env] mktemp 失败" >&2; exit 2; }
cleanup() {
  if [ "${WEB_TEST_KEEP_TMP:-0}" = 1 ]; then
    echo "保留临时目录：$TMP"
  else
    rm -rf "$TMP"
  fi
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# 跨平台超时包装（macOS 没有 timeout 命令）：到点先 SIGTERM，5s 后 SIGKILL，固定返回 124。
cat > "$TMP/timeout.cjs" <<'EOF'
const { spawn } = require('node:child_process')
const ms = Number(process.argv[2])
const cmd = process.argv[3]
const args = process.argv.slice(4)
if (!Number.isFinite(ms) || ms <= 0 || !cmd) {
  console.error('timeout wrapper: invalid arguments')
  process.exit(2)
}
const child = spawn(cmd, args, { stdio: 'inherit', detached: true })
let fired = false
function killTree(sig) {
  try { process.kill(-child.pid, sig) } catch { try { child.kill(sig) } catch {} }
}
const timer = setTimeout(() => {
  fired = true
  killTree('SIGTERM')
  const hard = setTimeout(() => killTree('SIGKILL'), 5000)
  hard.unref()
}, ms)
child.on('error', (e) => { console.error(e.message); process.exit(127) })
child.on('exit', (code) => {
  clearTimeout(timer)
  process.exit(fired ? 124 : (code == null ? 1 : code))
})
EOF

# 单个文件的墙钟上限（秒）：死循环不能拖死整条流水线。
WEB_TEST_TIMEOUT="${WEB_TEST_TIMEOUT:-180}"
case "$WEB_TEST_TIMEOUT" in
  ''|*[!0-9]*) echo "FAIL [env] WEB_TEST_TIMEOUT 需为正整数秒：$WEB_TEST_TIMEOUT" >&2; exit 2 ;;
esac
[ "$WEB_TEST_TIMEOUT" -gt 0 ] || { echo "FAIL [env] WEB_TEST_TIMEOUT 需大于 0" >&2; exit 2; }

TEST_PATH="$NODE_DIR:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
TEST_PYTHON_EXE="${PYTHON:-$(command -v python3 || true)}"
TEST_LOCALE=""
for loc in C.UTF-8 en_US.UTF-8 zh_CN.UTF-8; do
  if command -v locale >/dev/null 2>&1 && locale -a 2>/dev/null | grep -F -x "$loc" >/dev/null 2>&1; then
    TEST_LOCALE="$loc"
    break
  fi
done
[ -n "$TEST_LOCALE" ] || TEST_LOCALE=C
TEST_TZ="${WEB_TEST_TZ:-${TZ:-UTC}}"

free_port() {
  if [ -n "$TEST_PYTHON_EXE" ]; then
    "$TEST_PYTHON_EXE" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()' 2>/dev/null || true
  fi
}

metric() { # TAP log, key
  # 只认顶层汇总行（行首 "# key "），不要误吃子测试正文里的缩进注释。
  awk -v prefix="# $2 " 'index($0, prefix) == 1 { v = $3 } END { print v + 0 }' "$1"
}

run_isolated() { # cwd, target, log, case_id, safe_name
  local cwd="$1" target="$2" log="$3" case_id="$4" safe_name="$5"
  local case_dir="$TMP/cases/${case_id}_${safe_name}"
  mkdir -p "$case_dir/tmp" "$case_dir/home" "$case_dir/cache" "$case_dir/config" "$case_dir/data"
  local port
  port="$(free_port)"
  [ -n "$port" ] || port=0
  local E=(
    env -i
    "PATH=$TEST_PATH"
    "HOME=$case_dir/home"
    "TMPDIR=$case_dir/tmp"
    "TMP=$case_dir/tmp"
    "TEMP=$case_dir/tmp"
    "XDG_CACHE_HOME=$case_dir/cache"
    "XDG_CONFIG_HOME=$case_dir/config"
    "XDG_DATA_HOME=$case_dir/data"
    "LANG=$TEST_LOCALE"
    "LC_ALL=$TEST_LOCALE"
    "TZ=$TEST_TZ"
    "PORT=$port"
    "WEB_TEST_PORT=$port"
    "PAM_TEST_PORT=$port"
    "WEB_TEST_CASE=$case_id"
    "WEB_TEST_TMP=$case_dir/tmp"
  )
  [ -n "$TEST_PYTHON_EXE" ] && E[${#E[@]}]="PYTHON=$TEST_PYTHON_EXE"
  [ -n "${CHROME:-}" ] && E[${#E[@]}]="CHROME=$CHROME"
  (
    cd "$cwd" && exec "$NODE_BIN" "$TMP/timeout.cjs" "$((WEB_TEST_TIMEOUT * 1000))" \
      "${E[@]}" "$NODE_BIN" --test --test-reporter=tap --test-force-exit --test-timeout=60000 "$target"
  ) > "$log" 2>&1
}

FAILS=0
TOTAL_TESTS=0
TOTAL_PASS=0
TOTAL_FAIL=0
TOTAL_SKIP=0
TOTAL_CANCELLED=0
TOTAL_TODO=0
N=${#SEL_IDS[@]}
i=0
while [ $i -lt $N ]; do
  id="${SEL_IDS[$i]}"
  rel="${SEL_FILES[$i]}"
  kind="${SEL_KINDS[$i]}"
  file="$ROOT/$rel"
  safe_name="$(printf '%s' "$id" | tr '/ ' '__')"
  case_dir="$TMP/cases/$(printf '%06d' "$i")_$safe_name"
  mkdir -p "$case_dir/tmp" "$case_dir/home" "$case_dir/cache" "$case_dir/config" "$case_dir/data"
  log="$case_dir/test.log"
  target="$file"
  cwd="$ROOT"
  t0="$(date +%s)"

  if [ "$kind" = web ]; then
    name="${id}"
    how="$(grep -m1 '怎么跑' "$file" || true)"
    fmt=esm
    ext=mjs
    case "$how" in
      *"--format cjs"*) fmt=cjs; ext=cjs ;;
    esac
    cwd="$WEB"
    case "$how" in
      *"web/test/$name.test.ts"*) cwd="$ROOT" ;;
    esac
    out="$case_dir/$safe_name.test.$ext"
    build_log="$case_dir/build.log"
    if ! (
      cd "$case_dir" && exec env -i "PATH=$TEST_PATH" "HOME=$case_dir/home" "TMPDIR=$case_dir/tmp" \
        "TMP=$case_dir/tmp" "TEMP=$case_dir/tmp" "LANG=$TEST_LOCALE" "LC_ALL=$TEST_LOCALE" "TZ=$TEST_TZ" \
        "$NODE_BIN" "$RD" "$file" --file "$out" --inlineDynamicImports --platform node --format "$fmt" --module-types .css=empty
    ) > "$build_log" 2>&1; then
      echo "FAIL [build] ${id}（rolldown 打包失败）"
      tail -15 "$build_log"
      FAILS=$((FAILS + 1))
      i=$((i + 1))
      continue
    fi
    if [ ! -s "$out" ]; then
      echo "FAIL [build] ${id}（打包产物为空）"
      FAILS=$((FAILS + 1))
      i=$((i + 1))
      continue
    fi
    target="$out"
  fi

  run_isolated "$cwd" "$target" "$log" "$(printf '%06d' "$i")" "$safe_name"
  rc=$?
  dur=$(( $(date +%s) - t0 ))
  tests="$(metric "$log" tests)"
  pass="$(metric "$log" pass)"
  fail="$(metric "$log" fail)"
  skipped="$(metric "$log" skipped)"
  cancelled="$(metric "$log" cancelled)"
  todo="$(metric "$log" todo)"
  # Node 24 对没有任何 test() 的模块/加载失败的模块会报一条以文件路径命名的“文件级测试”；那不算收集到用例。
  target_real="$("${TEST_PYTHON_EXE:-python3}" -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$target" 2>/dev/null || true)"
  [ -n "$target_real" ] || target_real="$target"
  if [ "$tests" -eq 1 ] && awk -v t="$target_real" '$0 == "# Subtest: " t { found = 1 } END { exit found ? 0 : 1 }' "$log"; then
    tests=0
    pass=0
    fail=0
    skipped=0
    cancelled=0
    todo=0
  fi

  accounted=$((pass + fail + skipped + cancelled + todo))
  if [ "$rc" = 124 ]; then
    echo "FAIL [timeout] ${id}（超过 ${WEB_TEST_TIMEOUT}s，已终止）"
    tail -12 "$log"
    FAILS=$((FAILS + 1))
  elif [ "$rc" -ne 0 ]; then
    if [ "$tests" -eq 0 ]; then
      echo "FAIL [collect] ${id}（测试未能加载/收集到任何用例，exit=${rc}）"
      tail -25 "$log"
      FAILS=$((FAILS + 1))
    else
      echo "FAIL [test] ${id}（tests=${tests} pass=${pass} fail=${fail} skipped=${skipped} cancelled=${cancelled} todo=${todo}，exit=${rc}）"
      grep -E '^not ok|^[[:space:]]+not ok|AssertionError|Error:|expected:|actual:|error:' "$log" | head -20 || tail -20 "$log"
      FAILS=$((FAILS + 1))
    fi
  elif [ "$tests" -eq 0 ]; then
    echo "FAIL [collect] ${id}（收集到 0 个测试；空测试文件不算通过）"
    tail -20 "$log"
    FAILS=$((FAILS + 1))
  elif [ "$fail" -ne 0 ] || [ "$cancelled" -ne 0 ] || [ "$todo" -ne 0 ] \
      || [ "$pass" -eq 0 ] || [ "$accounted" -ne "$tests" ]; then
    if [ "$pass" -eq 0 ] && [ "$fail" -eq 0 ] && [ "$cancelled" -eq 0 ] && [ "$todo" -eq 0 ] \
        && [ "$skipped" -gt 0 ]; then
      reason="全部跳过，pass=0"
    elif [ "$accounted" -ne "$tests" ]; then
      reason="TAP 汇总不一致（tests=${tests}，分项合计=${accounted}）"
    else
      reason="pass=${pass} fail=${fail} cancelled=${cancelled} todo=${todo}，没有零失败的真实执行"
    fi
    echo "FAIL [quality] ${id}（tests=${tests} pass=${pass} fail=${fail} skipped=${skipped} cancelled=${cancelled} todo=${todo}，${reason}）"
    tail -20 "$log"
    FAILS=$((FAILS + 1))
  else
    echo "OK   ${id}（tests=${tests} pass=${pass} fail=${fail} skipped=${skipped} cancelled=${cancelled} todo=${todo}，${dur}s）"
  fi

  TOTAL_TESTS=$((TOTAL_TESTS + tests))
  TOTAL_PASS=$((TOTAL_PASS + pass))
  TOTAL_FAIL=$((TOTAL_FAIL + fail))
  TOTAL_SKIP=$((TOTAL_SKIP + skipped))
  TOTAL_CANCELLED=$((TOTAL_CANCELLED + cancelled))
  TOTAL_TODO=$((TOTAL_TODO + todo))
  i=$((i + 1))
done

echo "汇总：收集文件 ${N}，执行用例 tests=${TOTAL_TESTS} pass=${TOTAL_PASS} fail=${TOTAL_FAIL} skipped=${TOTAL_SKIP} cancelled=${TOTAL_CANCELLED} todo=${TOTAL_TODO}，失败文件 ${FAILS}"
[ "$FAILS" -eq 0 ] || exit 1
exit 0
