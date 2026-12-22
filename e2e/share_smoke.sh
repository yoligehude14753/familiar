#!/usr/bin/env bash
# 干什么：共享算力冒烟：heyi 当分享方，本机 Mac 当接收方。heyi 上起一个临时分享方 Core（真 Strata，不跑调度器），
#   本机起一个临时接收方 Core（备用来源是本机假模型），经线上中继跑三种方式、指定的人、错口令、超限、踢人、分享方离线、撤销。
# 怎么跑：bash e2e/share_smoke.sh，结果在 e2e/logs/share-smoke-<时间>.md。子命令 owner-start / owner-stop 给 share_smoke.py 用。
# 需要：ssh heyi、heyi Strata :18099 loaded、uv。不动 heyi 的 pam-core，也不动本机 Familiar；跑完删掉两边的临时目录。
set -euo pipefail
RELAY=${SHARE_RELAY:-https://share.yoliyoli.uk}
OWNER_HOST=${OWNER_HOST:-heyi}
OWNER_PORT=${OWNER_PORT:-18946}   # heyi 上临时分享方 Core 端口，本机经 ssh -L 转过来
RX_PORT=${RX_PORT:-18947}         # 本机临时接收方 Core
MOCK_PORT=${MOCK_PORT:-18948}     # 本机假模型：接收方的备用来源（共享来源不可用时由它回答，回复以「测」开头）
SHARED_CAP=${SHARED_CAP:-3}       # 分享方 max_shared_concurrency（docs/compute-share-capacity.md 建议默认）
EXT_QUEUE_IP=10.10.100.46         # heyi 外部 H3 队列来源：30 分钟内登录过就不跑
REMOTE=/tmp/share-smoke           # heyi 上：src/ 代码，owner/ 数据目录
PY=/home/ai/personal-ai-muse/core/.venv/bin/python
OWNER_EGRESS=${OWNER_EGRESS:-}       # 分享方 [llm] egress_proxy（连中继走这个出口，不通回退直连；空 = 直连）
OWNER_UPSTREAM=${OWNER_UPSTREAM:-http://127.0.0.1:18099/v1}   # 分享方的上游模型（对照组在 daheng 上跑时指向转到 heyi Strata 的隧道）
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$HERE/.."
OWNER_SRC=${OWNER_SRC:-$ROOT/core/src}   # 分享方代码（可指向别的分支导出的 core/src）
RX_CORE=${RX_CORE:-$ROOT/core}            # 接收方 Core 目录（可指向别的分支导出的 core）

owner_start() {
  # ssh -f：前台运行命令，命令退到后台后 ssh 才返回（不会卡住）。nohup 让 Core 不收 SIGHUP，setsid 新会话避免继承 tty
  ssh -f "$OWNER_HOST" "cd $REMOTE && nohup setsid env PYTHONPATH=$REMOTE/src:\$PYTHONPATH $PY -m pam.cli --data-dir $REMOTE/owner serve --host 127.0.0.1 --port $OWNER_PORT --no-scheduler < /dev/null >> $REMOTE/owner.log 2>&1 & echo \$! > $REMOTE/owner.pid"
  sleep 2
  for _ in $(seq 1 60); do ssh "$OWNER_HOST" "curl -sf -m 3 http://127.0.0.1:$OWNER_PORT/v1/health" > /dev/null 2>&1 && return 0; sleep 1; done
  echo "分享方 Core 没起来："; ssh "$OWNER_HOST" "tail -20 $REMOTE/owner.log"; return 1
}
owner_stop() {
  # setsid 会再 fork 一次，owner.pid 里的 \$! 不是 Core 本身：按监听端口找真正的进程
  ssh "$OWNER_HOST" "P=\$(ss -ltnp 2>/dev/null | grep ':$OWNER_PORT ' | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2); [ -n \"\$P\" ] || { rm -f $REMOTE/owner.pid; exit 0; }; kill -INT \$P 2>/dev/null; for i in \$(seq 1 30); do kill -0 \$P 2>/dev/null || break; sleep 1; done; kill -9 \$P 2>/dev/null; rm -f $REMOTE/owner.pid; true"
}
case "${1:-run}" in owner-start) owner_start; exit;; owner-stop) owner_stop; exit;; esac

# 前置：分享方 Strata 在线（外部队列 10.10.100.46 不检查，用户确认 heyi 不会清净）
for p in $RX_PORT $MOCK_PORT $OWNER_PORT; do ! lsof -iTCP:$p -sTCP:LISTEN > /dev/null 2>&1 || { echo "本机端口 $p 被占用"; exit 2; }; done
ssh "$OWNER_HOST" "! ss -ltn | grep -q ':$OWNER_PORT '" || { echo "$OWNER_HOST 端口 $OWNER_PORT 被占用"; exit 2; }

STAMP=$(date +%Y%m%d-%H%M%S); mkdir -p "$HERE/logs"; OUT="$HERE/logs/share-smoke-$STAMP.md"
RX=$(mktemp -d /tmp/share-smoke-rx-XXXXXX); PIDS=()
cleanup() {
  for p in "${PIDS[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null || true; done
  owner_stop || true
  ssh "$OWNER_HOST" "cp $REMOTE/owner.log /tmp/share-smoke-owner-$STAMP.log 2>/dev/null; rm -rf $REMOTE" || true
  cp "$RX/serve.log" "$HERE/logs/share-smoke-rx-$STAMP.log" 2>/dev/null || true
  rm -rf "$RX"
}
trap cleanup EXIT

echo "[1/4] $OWNER_HOST 临时分享方 Core（代码 = 本分支 core/src）"
ssh "$OWNER_HOST" "rm -rf $REMOTE && mkdir -p $REMOTE/owner"
rsync -a --exclude __pycache__ "$OWNER_SRC/" "$OWNER_HOST:$REMOTE/src/"
ssh "$OWNER_HOST" "cat > $REMOTE/owner/config.toml" <<EOF
[[providers]]
name = "strata-local"
base_url = "$OWNER_UPSTREAM"
models = ["*"]
$([ -n "$OWNER_EGRESS" ] && printf '[llm]\negress_proxy = "%s"\n' "$OWNER_EGRESS")
[compute_share]
relay_url = "$RELAY"
max_shared_concurrency = $SHARED_CAP
[modules]
compute_share = true
EOF
owner_start
ssh -o ControlPath=none -o ExitOnForwardFailure=yes -N -L "$OWNER_PORT:127.0.0.1:$OWNER_PORT" "$OWNER_HOST" & PIDS+=($!)

echo "[2/4] 本机假模型 + 临时接收方 Core"
(cd "$RX_CORE" && exec uv run --quiet python scripts/mock_llm.py --port "$MOCK_PORT" --ttft-ms 100 --token-ms 5 --tokens 20 > "$RX/mock.log" 2>&1) & PIDS+=($!)
cat > "$RX/config.toml" <<EOF
[[providers]]
name = "mock-fallback"
base_url = "http://127.0.0.1:$MOCK_PORT/v1"
models = ["*"]
[relay]
max_retries = 0
[compute_share]
relay_url = "$RELAY"
[modules]
share_receive = true
EOF
(cd "$RX_CORE" && exec uv run --quiet pam --data-dir "$RX" serve --host 127.0.0.1 --port "$RX_PORT" --no-scheduler > "$RX/serve.log" 2>&1) & PIDS+=($!)
for _ in $(seq 1 60); do curl -sf -m 2 "http://127.0.0.1:$RX_PORT/v1/health" > /dev/null && curl -sf -m 2 "http://127.0.0.1:$OWNER_PORT/v1/health" > /dev/null && break; sleep 1; done

echo "[3/4] 跑用例"
set +e
(cd "$RX_CORE" && uv run --quiet python "$HERE/share_smoke.py" --owner "http://127.0.0.1:$OWNER_PORT" --rx "http://127.0.0.1:$RX_PORT" \
  --rx-dir "$RX" --relay "$RELAY" --ctl "$HERE/share_smoke.sh" --out "$OUT")
RC=$?
set -e
echo "[4/4] 结果：${OUT}（退出码 ${RC}）"
exit $RC
