#!/bin/bash
# 干什么：本机端到端验共享算力中继：wrangler dev 跑 relay/share/worker.js（:8798，状态放临时目录），
#         relay/share/e2e.py 起假模型上游 + 分享方 / 接收方（ref_client 当两台 Core），跑「上线 → 兑换 → 流式 → 超限 429 → 撤销 → 错口令限速」等全部断言；跑完全部停掉。
# 怎么跑：bash relay/share/e2e_local.sh（任意目录）；bash relay/share/e2e_local.sh core 再加一轮「真分享方 Core（compute_share 模块）连这个中继」
#         （relay/share/test_core_relay.py，CORE_DIR=<有 compute_share 的 core 目录>，缺省本仓库 core）；RELAY=<地址> 时跳过 wrangler dev，直接验那个中继（线上验收用，限速计数会留在那边 10 分钟）。
#         UPSTREAM=<OpenAI 兼容 base_url>（可加 UPSTREAM_KEY）时分享方转给真模型而不是假上游（用量断言按假上游写，真模型下会在用量那步失败，属预期）。
# 需要：node/npx（wrangler@4）、uv（借 core 的 Python 环境：aiohttp + cryptography）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PORT=8798
RELAY="${RELAY:-http://127.0.0.1:$PORT}"
TMP="$(mktemp -d)"; PIDS=()
trap 'kill "${PIDS[@]}" 2>/dev/null || true; lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true; [ -n "${KEEP:-}" ] && echo "日志在 $TMP" || rm -rf "$TMP"' EXIT
if [[ "$RELAY" == "http://127.0.0.1:$PORT" ]]; then
  lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true
  (cd "$ROOT/relay/share" && npx --yes wrangler@4 dev --port $PORT --ip 127.0.0.1 --persist-to "$TMP/state" > "$TMP/wrangler.log" 2>&1) & PIDS+=($!)
  for i in $(seq 90); do curl -s -m 2 "$RELAY/share/health" >/dev/null 2>&1 && break; sleep 1; done
  curl -s -m 2 "$RELAY/share/health" >/dev/null || { echo "wrangler dev 没起来："; tail -30 "$TMP/wrangler.log"; exit 1; }
fi
fail() { [[ -f "$TMP/wrangler.log" ]] && { echo "--- wrangler 日志（末 40 行）"; tail -40 "$TMP/wrangler.log"; }; exit 1; }
cd "$ROOT/core"
uv run python "$ROOT/relay/share/e2e.py" "$RELAY" || fail
if [[ "${1:-}" == "core" ]]; then
  CORE_DIR="${CORE_DIR:-$ROOT/core}"
  [[ -d "$CORE_DIR/src/pam/compute_share" ]] || { echo "$CORE_DIR 里没有 compute_share 模块"; exit 1; }
  cp "$ROOT/relay/share/test_core_relay.py" "$CORE_DIR/tests/_share_core_relay_test.py"
  trap 'rm -f "$CORE_DIR/tests/_share_core_relay_test.py"; kill "${PIDS[@]}" 2>/dev/null || true; lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true; rm -rf "$TMP"' EXIT
  (cd "$CORE_DIR" && SHARE_RELAY="$RELAY" SHARE_REF="$ROOT/relay/share" uv run pytest -q -p no:cacheprovider tests/_share_core_relay_test.py) || fail
  echo "真分享方 Core ↔ 中继 OK"
fi
echo "SHARE E2E OK"
