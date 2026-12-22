#!/usr/bin/env bash
# 仓库唯一的测试入口（E-03）：ulimit -n 8192 + 并发默认 2 + 失败即汇总。
#
# 为什么有它：core 全量 pytest 用 `-n 4` 时在 macOS 上打出 102 个 OSError（Too many open files），
# 跑到 30 个失败就中断——每个 worker 都开 aiohttp 连接 + SQLite + 子进程，默认 fd 256 根本不够。
# 跑批/CI 以后都走这个入口，别再各写一套 `-n auto`：并发默认 2（可用 JOBS 覆盖），先抬 fd 上限。
#
# 用法：
#   scripts/test_all.sh                 # core 全量（默认）
#   scripts/test_all.sh core -k memory  # 只跑匹配的用例
#   scripts/test_all.sh e2e             # R21 端到端（走 e2e/run.sh，需要真模型 provider）
#   scripts/test_all.sh all             # 先 core 再 e2e
#   JOBS=0 scripts/test_all.sh core     # 串行（排查并发相关问题时）
#   ULIMIT_N=16384 scripts/test_all.sh  # 抬更高（默认 8192）
#
# 退出码：0 = 全通；非 0 = 有失败（等于 pytest / e2e 的退出码）。失败时最后打印失败用例清单与日志路径。
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
JOBS="${JOBS:-2}"
ULIMIT_N="${ULIMIT_N:-8192}"
PY="${PY:-$REPO/core/.venv/bin/python}"
LOG_DIR="$REPO/build/test-all"
mkdir -p "$LOG_DIR"
# 同一秒里并行跑多个业务层时日志不互相覆盖；PID 只影响日志名，不改变 pytest 行为。
STAMP="$(date +%Y%m%d-%H%M%S)-$$"

MODE="core"
if [ $# -gt 0 ]; then
  case "$1" in core|e2e|all) MODE="$1"; shift ;; esac
fi
ARGS=("$@")

# ── 自检：fd 上限（E-03 的根因）──
cur="$(ulimit -n 2>/dev/null || echo 0)"
case "$cur" in ''|*[!0-9]*) cur=0 ;; esac
if [ "$cur" -gt 0 ] && [ "$cur" -lt 4096 ]; then
  echo "⚠ ulimit -n=$cur < 4096：多 worker 并发会打满 fd（102 个 OSError、跑到一半中断就是这个）。" >&2
  echo "  本脚本会尝试抬到 ${ULIMIT_N}；抬不上就显式串行（JOBS=0）。" >&2
fi
if ! ulimit -n "$ULIMIT_N" 2>/dev/null; then
  echo "⚠ 抬 ulimit -n 到 $ULIMIT_N 失败（hard limit 卡住？），实际上限 $(ulimit -n 2>/dev/null || echo 未知)。" >&2
fi
now="$(ulimit -n 2>/dev/null || echo 0)"
echo "== 测试入口 $(date '+%F %T') =="
echo "  仓库 $REPO"
echo "  ulimit -n ${now}（目标 ${ULIMIT_N}） 并发 ${JOBS}（0 = 串行） 模式 $MODE"
if [ "$now" -gt 0 ] && [ "$now" -lt 4096 ]; then
  if [ "$JOBS" -gt 0 ]; then
    echo "  ⚠ fd 上限仍低于 4096：自动改串行，先把这一轮跑完（结果可比，只是慢）"
    JOBS=0
  fi
fi

rc_core=0
rc_e2e=0

run_core() {
  local log="$LOG_DIR/core-$STAMP.log"
  local args=(-q -p no:cacheprovider -rfE -rs --dist loadfile)
  # worktree 的 core/.venv 可能软链回另一个检出，editable 的 pam.pth 指向的是旧源码；
  # 必须把当前检出的 core/src 放最前，否则 pytest 跑的是别的树里的产品代码同时只读当前 tests。
  local src_path="$REPO/core/src${PYTHONPATH:+:$PYTHONPATH}"
  if [ "$JOBS" -gt 0 ]; then args+=(-n "$JOBS"); fi
  if [ ${#ARGS[@]} -gt 0 ]; then args+=("${ARGS[@]}"); fi
  echo "▶ core pytest（日志 ${log}）"
  ( cd "$REPO/core" && exec env PYTHONPATH="$src_path" "$PY" -m pytest "${args[@]}" ) 2>&1 | tee "$log"
  rc_core=${PIPESTATUS[0]}
  summarize core "$log" "$rc_core"
}

run_e2e() {
  local log="$LOG_DIR/e2e-$STAMP.log"
  echo "▶ e2e R21（日志 ${log}；起跑闸先验 provider，缺模型会 exit 2 并打印指引）"
  ( cd "$REPO" && exec bash e2e/run.sh "${ARGS[@]}" ) 2>&1 | tee "$log"
  rc_e2e=${PIPESTATUS[0]}
  summarize e2e "$log" "$rc_e2e"
}

summarize() {  # summarize <名字> <日志> <退出码>
  local name="$1" log="$2" rc="$3" n
  if [ "$rc" -eq 0 ]; then
    echo "✓ $name 全通"
    return 0
  fi
  echo "✗ $name 失败（rc=${rc}）"
  n="$(grep -cE '^(FAILED|ERROR) ' "$log" 2>/dev/null || true)"
  case "${n:-}" in ''|*[!0-9]*) n=0 ;; esac
  echo "  失败用例 $n 条："
  grep -E '^(FAILED|ERROR) ' "$log" 2>/dev/null | sed 's/ - .*//' | sort -u | head -100 | sed 's/^/    /'
  if [ "$n" -eq 0 ]; then
    echo "    （日志里没有 FAILED/ERROR 行：看最后 30 行）"
    tail -30 "$log" 2>/dev/null | sed 's/^/    /'
  fi
  echo "  完整日志：$log"
}

case "$MODE" in
  core) run_core ;;
  e2e)  run_e2e ;;
  all)  run_core; run_e2e ;;
  *) echo "未知模式：${MODE}（core|e2e|all）" >&2; exit 2 ;;
esac

if [ "$rc_core" -ne 0 ]; then exit "$rc_core"; fi
if [ "$rc_e2e" -ne 0 ]; then exit "$rc_e2e"; fi
exit 0
