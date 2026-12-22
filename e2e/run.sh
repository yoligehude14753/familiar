#!/usr/bin/env bash
# R21 端到端验收：用临时 PAM_HOME 起 `pam serve`，等 /v1/health 就绪，跑 e2e/test_r21.py（两个 WS 端 macos + android），结束后停服务、删临时目录。
# 用法：e2e/run.sh [pytest 参数]      例：e2e/run.sh -k "tasks or ideas"；断点续跑：E2E_DIR=/tmp/pam-e2e-xxx e2e/run.sh --lf
# 冒烟：E2E_TESTS=test_smoke.py e2e/run.sh（见 test_smoke.py 头注释；本地模式先 cd web && npm run build，临时 Core 托管 web/dist）
# 需要：uv，以及一个**真的有模型**的来源（三选一：数据目录 config.toml 的 [[providers]] / PAM_DEV_PROVIDERS=1 的开发机隧道 /
#   已有核）。没有来源时起跑闸会打印指引并 exit 2 —— 2026-12-07 之前不验这一条，11 条端到端全 0 分还记成产品缺陷（E-02）。
#   注意：只存在 ~/.yoli/model-relay.token 不够，新目录 config.toml 仍是 providers = []，不会自动起 relay provider。
#   E2E_PORT 不给就由测试 Familiar 助手挑空闲口（避开线上口，给了线上口会拒绝）；E2E_KEEP=1 保留数据目录。
# 数据目录 / 端口 / 假地址 familiar.env / 删前记 host_id / 只清自己登记的：core/tests/support/temp_core.py（运行环境管理步 8）。
# 外部 Core：E2E_URL=http://host:port [E2E_PASS_FILE=口令文件，缺省空口令] e2e/run.sh —— 不起本地 serve，直接连；
#   测试端默认以 internal 身份登录，Core 只认本机发来的免口令 internal：不在 Core 机器上跑又没口令时加 E2E_SSH=<Core 机器>，经 ssh 隧道走它的回环；
#   测试按外部模式跑：不改动态 prompt、不读本地库、不跑云端浏览器，测完删本次建的定时任务并拒掉本次留下的待审批。
#   没给 E2E_URL 但给了 SMOKE_ENTRIES（"lan=http://… cf=https://…"，格式见 ops/entry_spec.py）时，E2E_URL 取第一条的地址。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
CORE="$HERE/../core"
if [ -z "${E2E_URL:-}" ] && [ -n "${SMOKE_ENTRIES:-}" ]; then
  E2E_URL="$(python3 "$HERE/../ops/entry_spec.py" --first-url "$SMOKE_ENTRIES")"
fi
TC=(python3 "$HERE/../core/tests/support/temp_core.py")
KEEP="${E2E_KEEP:-0}"
if [ -n "${E2E_DIR:-}" ]; then KEEP=1; fi
LOGS="$HERE/logs"; mkdir -p "$LOGS"
STAMP="$(date +%Y%m%d-%H%M%S)"
TESTS="${E2E_TESTS:-test_r21.py}"   # 跑哪个测试文件：test_r21.py（R21 验收）或 test_smoke.py（冒烟）
PROV_JSON="$LOGS/provenance-$STAMP.json"   # 起跑闸结论 → 结果 json 的 provenance（conftest 合并）

# 起跑闸（E-02）：在建目录、起服务之前先证明「有可用模型」。探不到就 exit 2，绝不静默降级成 0 分。
prov_gate() {
  local rc=0
  set +e
  uv run --quiet --project "$HERE" python "$HERE/provider_gate.py" --out "$PROV_JSON" "$@"
  rc=$?
  set -e
  if [ "$rc" -ne 0 ]; then exit "$rc"; fi
}

if [ -n "${E2E_URL:-}" ]; then
  curl -sf -m 15 "$E2E_URL/v1/health" > /dev/null || { echo "外部 Core 不可达：$E2E_URL"; exit 1; }
  if [ -z "${E2E_PASS_FILE:-}" ]; then E2E_PASS_FILE="$(mktemp /tmp/pam-e2e-pass-XXXXXX)"; trap 'rm -f "$E2E_PASS_FILE"' EXIT; fi
  echo "外部 Core：$E2E_URL $(date '+%F %T')"
  prov_gate --external --url "$E2E_URL" --pass-file "$E2E_PASS_FILE"
  export E2E_URL E2E_PASS_FILE E2E_EXTERNAL=1 E2E_CORE="$CORE" E2E_RESULTS="$LOGS/results-$STAMP.json" E2E_PROVENANCE="$PROV_JSON"
  set +e
  uv run --quiet --project "$HERE" pytest "$HERE/$TESTS" -v -s --durations=0 "$@" 2>&1 | tee "$LOGS/pytest-$STAMP.log"
  RC=${PIPESTATUS[0]}
  echo "结果：$E2E_RESULTS  日志：$LOGS/pytest-$STAMP.log"
  exit "$RC"
fi
prov_gate   # 本地模式：用 E2E_DIR 的 config.toml 或 PAM_DEV_PROVIDERS=1 探；探不到在这里就停
NEW=("${TC[@]}" new --prefix pam-e2e- --shell --owner-pid $$)
[ -n "${E2E_PORT:-}" ] && NEW+=(--port "$E2E_PORT")
[ -n "${E2E_DIR:-}" ] && NEW+=(--home "$E2E_DIR")
eval "$("${NEW[@]}")"   # TC_HOME（数据目录，里面已有假地址 familiar.env）、TC_PORT
E2E_DIR="$TC_HOME"; PORT="$TC_PORT"
PAM=(uv run --quiet --project "$CORE" pam --data-dir "$E2E_DIR")
SERVE_PID=""

cleanup() {
  if [ -n "$SERVE_PID" ] && kill -0 "$SERVE_PID" 2>/dev/null; then
    kill -INT "$SERVE_PID" 2>/dev/null || true
    for _ in $(seq 1 40); do kill -0 "$SERVE_PID" 2>/dev/null || break; sleep 1; done
    kill -9 "$SERVE_PID" 2>/dev/null || true
  fi
  [ -f "$E2E_DIR/serve.log" ] && cp "$E2E_DIR/serve.log" "$LOGS/serve-$STAMP.log"
  if [ "$KEEP" = "1" ]; then "${TC[@]}" down "$E2E_DIR" --keep; else "${TC[@]}" down "$E2E_DIR" || echo "没删：$E2E_DIR"; fi   # 删前记 host_id，只删自己登记的
}
trap cleanup EXIT

if curl -s -o /dev/null "http://127.0.0.1:$PORT/v1/health"; then echo "端口 $PORT 已被占用，换 E2E_PORT"; exit 2; fi
echo "E2E_DIR=$E2E_DIR PORT=$PORT $(date '+%F %T')"
"${PAM[@]}" init > /dev/null
# 仅临时测试进程允许本机登录，客户端使用同一数据目录的 core.json 证明身份。
"${TC[@]}" check "$E2E_DIR"   # 带真地址的不许起
PAM__AUTH__AUTO_LOGIN=true "${PAM[@]}" serve --host 127.0.0.1 --port "$PORT" >> "$E2E_DIR/serve.log" 2>&1 &
SERVE_PID=$!
"${TC[@]}" proc "$E2E_DIR" "$SERVE_PID"
for _ in $(seq 1 100); do curl -sf "http://127.0.0.1:$PORT/v1/health" > /dev/null && break; sleep 0.3; done
curl -sf "http://127.0.0.1:$PORT/v1/health" > /dev/null || { echo "pam serve 没起来："; tail -20 "$E2E_DIR/serve.log"; exit 1; }
echo "health ok"

export E2E_URL="http://127.0.0.1:$PORT" E2E_PASS_FILE="" E2E_DATA_DIR="$E2E_DIR" E2E_CORE="$CORE" E2E_RESULTS="$LOGS/results-$STAMP.json" E2E_PROVENANCE="$PROV_JSON"
set +e
uv run --quiet --project "$HERE" pytest "$HERE/$TESTS" -v -s --durations=0 "$@" 2>&1 | tee "$LOGS/pytest-$STAMP.log"
RC=${PIPESTATUS[0]}
set -e
echo "结果：$E2E_RESULTS  日志：$LOGS/pytest-$STAMP.log  serve：$LOGS/serve-$STAMP.log"
exit "$RC"
