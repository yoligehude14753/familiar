#!/usr/bin/env bash
# 用途：验证 run_core.sh 的「保持这台电脑常开」：Core 在跑就起 caffeinate -i -w <Core pid>；数据目录有 keep-awake-off 就停、删掉就重起；Core 退了它跟着退。
# 用法：bash macos/scripts/test_keep_awake.sh
# 依赖：bash。caffeinate 是桩（PAM_CAFFEINATE），不碰本机电源设置；「Core」是 sleep 进程。从 run_core.sh 里只取 keep_awake 函数来跑。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d /tmp/pam-keep-awake-XXXXXX)"
CORE_PID=""
cleanup() { [[ -z "$CORE_PID" ]] || kill "$CORE_PID" 2>/dev/null || true; pkill -f "$T/caffeinate" 2>/dev/null || true; rm -rf "$T"; }
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

# 桩：记下参数，像真 caffeinate -w 那样等那个 pid 退出
cat > "$T/caffeinate" <<EOF
#!/bin/bash
echo "\$*" >> "$T/calls"
while kill -0 "\${@: -1}" 2>/dev/null; do sleep 0.1; done
EOF
chmod +x "$T/caffeinate"
live() { pgrep -f "$T/caffeinate" >/dev/null; }
wait_for() { for _ in $(seq 40); do eval "$1" && return 0; sleep 0.1; done; return 1; }

# 只取 keep_awake 函数（run_core.sh 前面要装 Python，不跑）
sed -n '/^keep_awake() {/,/^}/p' "$ROOT/macos/scripts/run_core.sh" > "$T/fn.sh"
[[ -s "$T/fn.sh" ]] || fail "run_core.sh 里没有 keep_awake 函数"
CORE_HOME="$T/home"; mkdir -p "$CORE_HOME"
sleep 30 & CORE_PID=$!
( export CORE_HOME PAM_CAFFEINATE="$T/caffeinate" PAM_KEEP_AWAKE_POLL_S=0.2; source "$T/fn.sh"; keep_awake "$CORE_PID" ) &
WATCH=$!

wait_for live || fail "Core 在跑、没关开关：应该起 caffeinate"
grep -q -- "-i -w $CORE_PID" "$T/calls" || fail "参数应为 -i -w <Core pid>（不带 -d，屏幕可熄）：$(cat "$T/calls")"
echo 1 > "$CORE_HOME/keep-awake-off"
wait_for '! live' || fail "关掉开关后 caffeinate 应停"
rm "$CORE_HOME/keep-awake-off"
wait_for live || fail "重新打开后应重起 caffeinate"
[[ "$(wc -l < "$T/calls")" -eq 2 ]] || fail "开着时不该反复起：$(cat "$T/calls")"
kill "$CORE_PID"; CORE_PID=""
wait_for '! live' || fail "Core 退了 caffeinate 应跟着退"
wait_for "! kill -0 $WATCH 2>/dev/null" || fail "Core 退了看的循环也应退出"
echo "keep_awake 通过：开、关开关停、再开重起、Core 退出跟着退"