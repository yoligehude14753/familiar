#!/bin/bash
# 干什么：本机端到端验兑换防爆破（relay/share/worker.js 的 ShareCodes，R-08）：wrangler dev 跑中继（:8797，状态放临时目录），
#         relay/share/e2e_ratelimit.py 分两段验「只限产生失败的来源、没有全局熔断」和「中继进程重启后计数不清零」，中间把 wrangler 整个杀掉用同一份状态目录重起。
# 怎么跑：bash relay/share/e2e_ratelimit.sh（任意目录）。不连线上，不部署。
# 需要：node/npx（wrangler@4）、uv（借 core 的 Python 环境：aiohttp + cryptography）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PORT=8797
RELAY="http://127.0.0.1:$PORT"
TMP="$(mktemp -d)"; PID=""
stop() { [ -n "$PID" ] && kill "$PID" 2>/dev/null || true; lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true; PID=""; }
trap 'stop; [ -n "${KEEP:-}" ] && echo "日志在 $TMP" || rm -rf "$TMP"' EXIT
start() {
  (cd "$ROOT/relay/share" && npx --yes wrangler@4 dev --port $PORT --ip 127.0.0.1 --persist-to "$TMP/state" > "$TMP/wrangler.$1.log" 2>&1) & PID=$!
  for i in $(seq 90); do curl -s -m 2 "$RELAY/share/health" >/dev/null 2>&1 && return 0; sleep 1; done
  echo "wrangler dev 没起来："; tail -30 "$TMP/wrangler.$1.log"; exit 1
}
fail() { echo "--- wrangler 日志（末 40 行）"; tail -40 "$TMP"/wrangler.*.log; exit 1; }
lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true
start 1
cd "$ROOT/core"
PYTHONUNBUFFERED=1 uv run python "$ROOT/relay/share/e2e_ratelimit.py" phase1 "$RELAY" "$TMP/owner" || fail
stop; sleep 2
echo "—— 中继进程已重启（同一份 storage）——"
start 2
PYTHONUNBUFFERED=1 uv run python "$ROOT/relay/share/e2e_ratelimit.py" phase2 "$RELAY" "$TMP/owner" || fail
echo "RATELIMIT E2E OK"
