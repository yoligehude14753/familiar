#!/usr/bin/env bash
# 用途：Core pytest 的唯一包装器。别再手敲裸 pytest。
#   ops/run_core_pytest.sh --quick-gate        日常 / 部署测试服：固定全仓契约守卫组 + PAM_TEST_LAT_SCALE=3
#   ops/run_core_pytest.sh --full              合 main / 重启生产前：独占全量（同样 PAM_TEST_LAT_SCALE=3）
#   ops/run_core_pytest.sh --quick-gate tests/test_memory.py   （额外目标/参数直接接在后面）
#
# 为什么必须走它（2026-12-14 三次全量失败已定性的三类根因，见 docs 报告）：
#   ② 多个 pytest 共用 /tmp/pytest-of-ai：后起的那个按「只留最近 3 个」删掉正在跑的 tmp → 2919 个 ERROR、没有 summary。
#      → 本脚本用 mktemp -d 分配短、随机、独占的 --basetemp=/tmp/pt-XXXXXXXX（跑完只删本次这个目录），并用 flock 保证同机同时只跑一轮。
#      → 必须短：xdist worker + 测试 tmpdir + Chromium org.chromium.Chromium.*/SingletonSocket 叠起来会超 Linux Unix socket 的 108 字节上限。
#   ③ 卡住 40 分钟以上没人发现：
#      → 强制 -o faulthandler_timeout=60（单个用例 60 秒不动就把调用栈打出来），并默认 1800 秒墙钟熔断（--wall-timeout 调）。
#   ① compaction 闸门自死锁（已在 14bb16bd 修）：
#      → 再加 --max-worker-restart=0：worker 崩了不静默重启，「重启后恰好过了」不会把这现象洗掉；
#        配合 -p no:cacheprovider，跑的是当前代码树的真实行为，不吃上一次的缓存。
#
# 判定（白名单见 ops/pytest-known-failures.txt，只减不增）：
#   只解析 pytest 最终 short test summary info 里的 FAILED / ERROR 节点（程序捕获日志里的 `ERROR    pam.x:...` 不算测试 ERROR）；
#   白名单外的 FAILED / 任何 ERROR → exit 1 并列出；
#   白名单内条目变绿（--full 才有意义）→ 打印「可以收紧白名单」，仍 exit 0（红的那几条已定性，不拦）。
#
# 退出码：0 通过（可能只有白名单内的红）；1 白名单外失败 / 出现 ERROR；2 用法错误或锁被占；
#         3 墙钟熔断，或日志里没有 summary（疑似被杀 / 起不来）。
#
# 例：
#   ops/run_core_pytest.sh --quick-gate                 # 6 个契约守卫文件，几十秒
#   ops/run_core_pytest.sh --full                       # 全量（-n 4，约 13 分钟）
#   ops/run_core_pytest.sh --full --jobs 8 --wall-timeout 2400
#   JOBS / PAM_TEST_LAT_SCALE 环境变量不生效，参数以本脚本的 --jobs / --lat-scale 为准
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
CORE="$REPO/core"
LOCK="${PAM_PYTEST_LOCK:-/tmp/heyi-core-pytest.lock}"
WHITELIST="$HERE/pytest-known-failures.txt"

# 固定全仓契约守卫组（agy 裁决）：日常改动面定向可以少跑，但这 6 个文件必须全绿。
GATE_FILES=(
  tests/test_config_table.py
  tests/test_app_wiring.py
  tests/test_contract_sync.py
  tests/test_admission_user_priority.py
  tests/test_task_gate.py
  tests/test_llm_kinds_wire.py
)

MODE=""
JOBS=4
LAT_SCALE=""
WALL=1800
KEEP_BASETEMP=0
EXTRA=()

usage() { awk 'NR > 1 { if (/^set /) exit; sub(/^# ?/, ""); print }' "$0"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --quick-gate) MODE=quick; shift ;;
    --full) MODE=full; shift ;;
    --jobs) JOBS="${2:?--jobs 需要数字（0 = 串行）}"; shift 2 ;;
    --jobs=*) JOBS="${1#*=}"; shift ;;
    --lat-scale) LAT_SCALE="${2:?--lat-scale 需要数字}"; shift 2 ;;
    --lat-scale=*) LAT_SCALE="${1#*=}"; shift ;;
    --wall-timeout) WALL="${2:?--wall-timeout 需要秒数（0 = 不熔断）}"; shift 2 ;;
    --wall-timeout=*) WALL="${1#*=}"; shift ;;
    --lock) LOCK="${2:?--lock 需要路径}"; shift 2 ;;
    --whitelist) WHITELIST="${2:?--whitelist 需要路径}"; shift 2 ;;
    --keep-basetemp) KEEP_BASETEMP=1; shift ;;
    -h|--help) usage; exit 0 ;;
    --) shift; EXTRA+=("$@"); break ;;
    *) EXTRA+=("$1"); shift ;;
  esac
done

case "$MODE" in
  quick|full) ;;
  "") echo "✗ 必须指定 --quick-gate 或 --full（--help 看用法）" >&2; exit 2 ;;
esac
case "$JOBS" in ''|*[!0-9]*) echo "✗ --jobs 要非负整数：${JOBS}" >&2; exit 2 ;; esac
case "$WALL" in ''|*[!0-9]*) echo "✗ --wall-timeout 要非负整数：${WALL}" >&2; exit 2 ;; esac
[ -x "$CORE/.venv/bin/python" ] || [ -n "${PY:-}" ] || {
  echo "✗ 没有 $CORE/.venv/bin/python：先 cd $CORE && ~/.local/bin/uv sync --frozen（或用 PY=<解释器> 指定）" >&2; exit 2; }

# ── 1. 同机同时只跑一轮：拿不到锁就明说，别去跟别人抢 /tmp ──
exec 9>>"$LOCK" || { echo "✗ 打不开锁文件 ${LOCK}（同一台机器只许跑一轮，这一轮没启动）" >&2; exit 2; }
if ! flock -n 9; then
  HOLDER="$(tail -1 "$LOCK" 2>/dev/null | tr -d '\r')"
  echo "✗ 已有全量在跑：锁 $LOCK 被占用（${HOLDER:-持有者没留信息，可能是老进程}）。" >&2
  echo "  同一台机器同时只跑一轮（两个 pytest 会互相剪 /tmp/pytest-of-ai，跑出几千个 ERROR）。等它结束再跑；" >&2
  echo "  看进度：tail -f \"\$(ls -t $REPO/build/verify/pytest-*.log 2>/dev/null | head -1)\"" >&2
  exit 2
fi
STAMP="$(date +%Y%m%d-%H%M%S)"
printf 'pytest-%s pid=%s host=%s start=%s\n' "$MODE" "$$" "$(hostname 2>/dev/null || echo '?')" "$(date -Is)" >"$LOCK"

# ── 2. fd 上限（E-03）：多 worker 每人开 aiohttp + SQLite + 子进程，默认 1024 会打出 OSError ──
ULIMIT_N="${ULIMIT_N:-8192}"
ulimit -n "$ULIMIT_N" 2>/dev/null || true
FD_NOW="$(ulimit -n 2>/dev/null || echo 0)"
case "$FD_NOW" in ''|*[!0-9]*) FD_NOW=0 ;; esac
if [ "$FD_NOW" -gt 0 ] && [ "$FD_NOW" -lt 4096 ] && [ "$JOBS" -gt 0 ]; then
  echo "⚠ ulimit -n=$FD_NOW < 4096：抬不上去，本轮自动串行（慢，但不会再出 OSError）" >&2
  JOBS=0
fi

# ── 3. 独立短 basetemp + 日志 ──
# 短、随机、独占：pytest 会在其下再叠 popen-gwN/tmpdirNNN/org.chromium.Chromium.XXXXXX/SingletonSocket，
# 旧的长路径（/tmp/pytest-core-<模式>-<pid>-<时间戳>）会超 Unix socket 108 字节上限。
BASE="$(mktemp -d /tmp/pt-XXXXXXXX)" || {
  echo "✗ mktemp 创建 basetemp 失败（/tmp 不可写？）" >&2
  exit 2
}
case "$BASE" in
  /tmp/pt-????????) ;;
  *) echo "✗ mktemp 返回了意外路径：${BASE}（拒绝继续）" >&2; exit 2 ;;
esac
LOG_DIR="$REPO/build/verify"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/pytest-${MODE}-${STAMP}.log"
cleanup() {
  trap - EXIT
  if [ "$KEEP_BASETEMP" = 1 ]; then
    echo "  basetemp 保留（--keep-basetemp）：$BASE"
  else
    # 只删本次 mktemp 分配且匹配预期形式的目录；绝不按 /tmp/pt-* 泛化删除。
    case "${BASE:-}" in
      /tmp/pt-????????)
        if [ -d "$BASE" ] && [ ! -L "$BASE" ]; then
          rm -rf -- "$BASE"
        else
          echo "⚠ basetemp 不是普通目录（已被清理或替换），跳过：$BASE" >&2
        fi
        ;;
      *)
        echo "⚠ basetemp 路径不符合本次 mktemp 预期，拒绝清理：${BASE:-<空>}" >&2
        ;;
    esac
  fi
  printf '' >"$LOCK" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# ── 4. 组参数 ──
PY="${PY:-$CORE/.venv/bin/python}"
# worktree 的 .venv 可能软链回集成检出，editable 的 pam.pth 指不到当前源码树；
# 始终把本次检出的 core/src 放最前，确保 pytest 跑当前产品代码（tests 本来就取自当前 core/）。
export PYTHONPATH="$CORE/src${PYTHONPATH:+:$PYTHONPATH}"
ARGS=(-q -rfE -p no:cacheprovider --max-worker-restart=0
      -o faulthandler_timeout=60 --basetemp="$BASE")
if [ "$JOBS" -gt 0 ]; then ARGS+=(-n "$JOBS" --dist loadfile); fi

if [ "$MODE" = quick ]; then
  TARGETS=("${GATE_FILES[@]}")
else
  TARGETS=(tests)
fi
# 两种模式都默认放宽到 3（agy 裁决：这台机常年有别的负载，时延断言按 1 算会偶发红）；--lat-scale 覆盖
export PAM_TEST_LAT_SCALE="${LAT_SCALE:-3}"

PYTEST=("$PY" -m pytest "${ARGS[@]}" "${TARGETS[@]}")
[ ${#EXTRA[@]} -gt 0 ] && PYTEST+=("${EXTRA[@]}")
if [ "$WALL" -gt 0 ] && command -v timeout >/dev/null 2>&1; then
  RUN=(timeout -k 30 "$WALL" "${PYTEST[@]}")
else
  RUN=("${PYTEST[@]}")
  [ "$WALL" -gt 0 ] && echo "⚠ 没有 timeout 命令：本轮没有墙钟熔断" >&2
fi

echo "== Core pytest $(date '+%F %T')  模式=${MODE}  并发=${JOBS}$([ "$JOBS" = 0 ] && echo '（串行）')"
echo "   仓库 $CORE"
echo "   basetemp $BASE   （独立目录，跑完删）
   墙钟熔断 ${WALL}s   faulthandler 60s   max-worker-restart=0   lat_scale=${PAM_TEST_LAT_SCALE:-（未设）}"
echo "   目标 ${TARGETS[*]}${EXTRA[*]:+  额外 ${EXTRA[*]}}"
echo "   日志 $LOG"
echo "   锁 ${LOCK}（持有中 pid=$$）"
echo

( cd "$CORE" && exec "${RUN[@]}" ) 2>&1 | tee "$LOG"
rc="${PIPESTATUS[0]}"

# ── 5. 白名单差集校验 ──
WL=()
if [ -f "$WHITELIST" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%%#*}"
    line="$(printf '%s' "$line" | tr -d '[:space:]')"
    [ -n "$line" ] && WL+=("$line")
  done <"$WHITELIST"
else
  echo "⚠ 白名单文件不存在：${WHITELIST}（按空白名单处理）" >&2
fi

FAIL_IDS=()
ERROR_IDS=()
# 只取 pytest 最终的 short test summary info 区域。被测程序捕获日志里的
# `ERROR    pam.browser:manager.py:428 ...` 不是测试节点 ERROR，不能扫全日志。
SUMMARY_BODY="$(awk '
  /^=+ short test summary info =+$/ { in_summary=1; body=""; next }
  in_summary {
    if (/^=+ .+ =+$/) { in_summary=0; next }
    body = body $0 "\n"
  }
  END { printf "%s", body }
' "$LOG" 2>/dev/null)"
while IFS= read -r line; do
  [ -n "$line" ] || continue
  kind="${line%% *}"
  rest="${line#* }"
  node="${rest%% *}"
  case "$kind" in
    FAILED) FAIL_IDS+=("$node") ;;
    ERROR) ERROR_IDS+=("$node") ;;
  esac
done < <(printf '%s\n' "$SUMMARY_BODY" | grep -aE '^(FAILED|ERROR) ' | sed 's/ - .*$//' | awk '!seen[$0]++')

SUMMARY="$(grep -aE '^[0-9]+ (passed|failed|error|skipped|no tests ran)' "$LOG" 2>/dev/null | tail -1)"

echo
echo "── 结果 ──────────────────────────────────────────────"
echo "   pytest rc=${rc}${SUMMARY:+   $SUMMARY}"

if [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; then
  echo "✗ 墙钟熔断：${WALL}s 到了被 kill（先 SIGTERM 后 30 秒 SIGKILL）。卡住的栈在日志里搜 'Timeout' / 'faulthandler'：" >&2
  grep -aE 'Timeout \(0:[0-9]{2}:[0-9]{2}\)|Thread 0x|File "' "$LOG" 2>/dev/null | head -20 | sed 's/^/   /' >&2
  echo "   日志：$LOG" >&2
  exit 3
fi
if [ ${#FAIL_IDS[@]} -eq 0 ] && [ ${#ERROR_IDS[@]} -eq 0 ] && [ "$rc" -ne 0 ]; then
  echo "✗ rc=${rc} 但日志里没有 FAILED/ERROR 行（没有 summary：疑似被杀、采集起不来、或 tmp 被别的进程剪了）" >&2
  tail -25 "$LOG" 2>/dev/null | sed 's/^/   /' >&2
  echo "   日志：$LOG" >&2
  exit 3
fi

outside=()
for id in "${FAIL_IDS[@]}"; do
  hit=0
  for w in "${WL[@]}"; do [ "$w" = "$id" ] && { hit=1; break; }; done
  [ "$hit" = 0 ] && outside+=("$id")
done
outside_err=()
for id in "${ERROR_IDS[@]}"; do
  hit=0
  for w in "${WL[@]}"; do [ "$w" = "$id" ] && { hit=1; break; }; done
  [ "$hit" = 0 ] && outside_err+=("$id")
done

echo "   FAILED ${#FAIL_IDS[@]} 条 / ERROR ${#ERROR_IDS[@]} 条 / 白名单 ${#WL[@]} 条"

if [ ${#ERROR_IDS[@]} -gt 0 ]; then
  echo "✗ 有 ERROR：ERROR 一律不拦（不是已定性的红，是闸门/采集/夹具坏了）" >&2
  printf '   ERROR %s\n' "${ERROR_IDS[@]}" | head -40 >&2
  echo "   日志：$LOG" >&2
  exit 1
fi
if [ ${#outside[@]} -gt 0 ]; then
  echo "✗ 白名单外 FAILED ${#outside[@]} 条（不许新增；定性后要么修，要么单独评审再登记）：" >&2
  printf '   FAILED %s\n' "${outside[@]}" | head -40 >&2
  echo "   白名单：$WHITELIST" >&2
  echo "   日志：$LOG" >&2
  exit 1
fi

# 到这里：没有 ERROR，FAILED 全在白名单内（或没有 FAILED）。
if [ ${#WL[@]} -gt 0 ] && [ "$MODE" = full ]; then
  green=()
  for w in "${WL[@]}"; do
    hit=0
    for id in "${FAIL_IDS[@]}"; do [ "$id" = "$w" ] && { hit=1; break; }; done
    [ "$hit" = 0 ] && green+=("$w")
  done
  if [ ${#green[@]} -gt 0 ]; then
    echo "ℹ 可以收紧白名单：下面 ${#green[@]} 条已不红，从 $WHITELIST 删掉（只减不增）："
    printf '   %s\n' "${green[@]}"
  fi
fi

if [ "$rc" -eq 0 ] && [ ${#FAIL_IDS[@]} -eq 0 ]; then
  echo "✓ 全绿"
elif [ "$rc" -ne 0 ]; then
  echo "✓ 只有白名单内 ${#FAIL_IDS[@]} 条红（已定性，不拦）："
  printf '   FAILED %s\n' "${FAIL_IDS[@]}"
fi
echo "   日志：$LOG"
exit 0
