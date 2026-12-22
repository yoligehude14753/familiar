#!/bin/bash
# Familiar「用自己的机器当 Core」端到端联调脚本
# 怎么跑：bash e2e/own_machine/run.sh [中继端口，默认 18888]
#   RELAY_SECRET=xxx bash e2e/own_machine/run.sh   # 指定密钥（否则随机生成）
#   KEEP=1 bash e2e/own_machine/run.sh              # 保留临时目录（看日志）
# 需要：node/npx（wrangler ≥4）、uv（core/）
# 依赖分支还未合入时，对应步骤会打 SKIP 并说明原因，其余步骤照常运行。

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
RELAY_PORT="${1:-18888}"
RELAY_BASE="http://127.0.0.1:${RELAY_PORT}"
SECRET="${RELAY_SECRET:-$(openssl rand -hex 32)}"
PLATFORM_TOKEN="e2e-join-key-$$"  # 测试用口令，仓库里没有真实口令
CORE_PORT="${CORE_PORT:-18820}"  # install_core.sh 的默认端口

# ── 临时目录 + 清理 ─────────────────────────────────────────────────────────────
TMP="$(mktemp -d)"
PIDS=()
SKIP_REASONS=()
RESULTS=()

_stop_wrangler() {  # 停掉 `wrangler dev --port <端口> --ip 127.0.0.1` 的整条进程链
  pkill -f -- "wrangler@4 dev --port $1 --ip 127.0.0.1" 2>/dev/null || true   # npm exec
  pkill -f -- "wrangler dev --port $1 --ip 127.0.0.1" 2>/dev/null || true     # wrangler + node 监督进程
  pkill -f -- "socket-addr=entry=127.0.0.1:$1 " 2>/dev/null || true           # workerd
}

_cleanup() {
  set +e  # 清理里 lsof 找不到进程会返回 1，不能让 set -e 半路退出
  [[ -s "${TMP}/core/pam-serve.pid" ]] && kill "$(cat "${TMP}/core/pam-serve.pid")" 2>/dev/null || true
  for pid in "${PIDS[@]}"; do
    kill "$pid" 2>/dev/null || true
  done
  # wrangler dev 是 npm exec → wrangler → node 监督进程 → workerd 一串，杀子 shell 带不走它们，
  # 只杀 workerd 又会被 node 监督进程重新拉起：按命令行把本脚本起的这两个端口的整条链都停掉（只匹配本脚本的端口）
  _stop_wrangler "${RELAY_PORT}"; _stop_wrangler "$((RELAY_PORT + 1))"
  # 杀掉占端口的残留进程，最后 -9
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    left="$(lsof -tiTCP:"${RELAY_PORT}" -sTCP:LISTEN 2>/dev/null; lsof -tiTCP:"$((RELAY_PORT + 1))" -sTCP:LISTEN 2>/dev/null; lsof -tiTCP:"${CORE_PORT}" -sTCP:LISTEN 2>/dev/null || true)"
    [[ -z "$left" ]] && break
    echo "$left" | xargs kill 2>/dev/null || true
    sleep 0.5
  done
  [[ -n "${left:-}" ]] && echo "$left" | xargs kill -9 2>/dev/null || true
  rm -f "$ROOT/relay/.dev.vars"
  if [[ -n "${KEEP:-}" ]]; then
    echo "日志目录：$TMP"
  else
    rm -rf "$TMP"
  fi
}
trap _cleanup EXIT

_pass() { local m="$1${2:+  （$2）}"; echo "  ✓ $m"; RESULTS+=("✓ $m"); }
_fail() { local m="$1${2:+  （$2）}"; echo "  ✗ $m"; RESULTS+=("✗ $m"); EXIT_CODE=1; }
_skip() { echo "  ⊘ SKIP $1  （原因：$2）"; RESULTS+=("⊘ SKIP $1"); SKIP_REASONS+=("$2"); }
EXIT_CODE=0

echo "════════════════════════════════════════════════════════════"
echo " Familiar own-machine E2E  relay=${RELAY_BASE}"
echo "════════════════════════════════════════════════════════════"

# ── 1. 启动本地 wrangler dev ────────────────────────────────────────────────────
echo
echo "── 1. 启动本地中继（wrangler dev :${RELAY_PORT}）"

# 先杀可能残留的旧进程（中继和 Core 端口都清，保证幂等）
_stop_wrangler "${RELAY_PORT}"; _stop_wrangler "$((RELAY_PORT + 1))"; sleep 1
lsof -tiTCP:"${RELAY_PORT}" -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true
lsof -tiTCP:"${CORE_PORT}" -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true

# .dev.vars 写入本地；relay/.gitignore 里忽略它（本脚本不改 .gitignore，见 README）
cat > "$ROOT/relay/.dev.vars" <<VARS
RELAY_SECRET=${SECRET}
PLATFORM_TOKEN=${PLATFORM_TOKEN}
VARS

(cd "$ROOT/relay" && npx --yes wrangler@4 dev \
  --port "${RELAY_PORT}" \
  --ip 127.0.0.1 \
  > "$TMP/wrangler.log" 2>&1) &
PIDS+=($!)

echo "  等待中继就绪..."
for i in $(seq 60); do
  if curl -sf -m 2 "${RELAY_BASE}/" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
if ! curl -sf -m 2 "${RELAY_BASE}/" >/dev/null 2>&1; then
  echo "  中继启动超时，查看 $TMP/wrangler.log"
  cat "$TMP/wrangler.log" | tail -20
  exit 1
fi
_pass "中继就绪 ${RELAY_BASE}"

# ── 2. App：POST /join → 拿接入码 ───────────────────────────────────────────────
echo
echo "── 2. App 调 /join 获取接入码"
JOIN_RESP="$(curl -sf -m 10 -X POST "${RELAY_BASE}/join" -H "X-Platform-Token: ${PLATFORM_TOKEN}")" \
  || { _fail "/join 请求失败"; exit 1; }
JOIN_CODE="$(echo "$JOIN_RESP" | python3 -c 'import sys,json; print(json.load(sys.stdin)["code"])')"
_pass "/join 成功，code=${JOIN_CODE}"

# ── 3. 用户在机器上执行 install_core.sh --join 码 ──────────────────────────────
# 协议（core-install fb34e199）：stdin 两行（sudo 密码、claim），stdout 每步 STEP:start|done|fail:<id>，
# id 依次 preflight download install detect register start，detect 步另有一行 DETECT_RESULT:<base64 JSON>
echo
echo "── 3. install_core.sh --join ${JOIN_CODE} --secrets-stdin --no-systemd（数据目录 mktemp）"
CORE_DATA="$TMP/core"
CLAIM="$(openssl rand -hex 16)"
INSTALL_ARGS=(--join "$JOIN_CODE" --secrets-stdin --local-src "$ROOT" --data-dir "$CORE_DATA"
              --relay-url "$RELAY_BASE" --port "$CORE_PORT" --node-id own-e2e --no-systemd)
set +e
printf '\n%s\n' "$CLAIM" | PAM_SKIP_BROWSER=1 bash "$ROOT/core/scripts/install_core.sh" "${INSTALL_ARGS[@]}" \
  >"$TMP/install.out" 2>"$TMP/install.err"
INSTALL_RC=$?
set -e
[[ -s "$CORE_DATA/pam-serve.pid" ]] && PIDS+=("$(cat "$CORE_DATA/pam-serve.pid")")
if [[ $INSTALL_RC -eq 0 ]]; then
  _pass "install_core.sh 退出 0（注册 + claim + 启动 + health）"
else
  _fail "install_core.sh 退出 ${INSTALL_RC}" "$(grep -m1 '^STEP:fail' "$TMP/install.out" || tail -1 "$TMP/install.err")"
fi
# 进度协议：每个 id 都有 start 和 done、顺序对、没有 fail
WANT_STEPS="preflight download install detect register start"
GOT_DONE="$(grep -o '^STEP:done:[a-z]*' "$TMP/install.out" | cut -d: -f3 | tr '\n' ' ' | sed 's/ $//')"
if [[ "$GOT_DONE" == "$WANT_STEPS" ]] && ! grep -q '^STEP:fail' "$TMP/install.out"; then
  _pass "STEP 协议：6 步按序 start/done，无 fail"
else
  _fail "STEP 协议不对" "done 顺序=[${GOT_DONE}]，应为 [${WANT_STEPS}]"
fi
for id in $WANT_STEPS; do
  grep -qx "STEP:start:${id}" "$TMP/install.out" || _fail "STEP 缺 start:${id}"
done
BAD_LINES="$(grep '^STEP:' "$TMP/install.out" | LC_ALL=C grep -v '^STEP:\(start\|done\):[a-z]*$' | LC_ALL=C grep -v '^STEP:fail:[a-z]*:' || true)"
[[ -z "$BAD_LINES" ]] && _pass "STEP 行格式全部合规" || _fail "STEP 行格式不合规" "$(echo "$BAD_LINES" | head -1)"
DET_B64="$(grep -m1 '^DETECT_RESULT:' "$TMP/install.out" | cut -d: -f2-)"
if [[ -z "$DET_B64" ]]; then
  _fail "stdout 没有 DETECT_RESULT 行"
elif DET_KEYS="$(echo "$DET_B64" | base64 -d 2>/dev/null | python3 -c 'import sys,json; d=json.load(sys.stdin); print(",".join(sorted(d)) if isinstance(d,dict) else "")' 2>/dev/null)" && [[ -n "$DET_KEYS" ]]; then
  _pass "DETECT_RESULT 是合法 base64 JSON" "键=${DET_KEYS}"
else
  _fail "DETECT_RESULT 解不出 JSON 对象"
fi
# 明文 claim 不能出现在任何输出里
if grep -qF "$CLAIM" "$TMP/install.out" "$TMP/install.err" 2>/dev/null; then _fail "install 输出里出现明文 claim"; else _pass "install stdout/stderr 里没有明文 claim"; fi
[[ $INSTALL_RC -eq 0 ]] || { echo "  install 失败，后续步骤依赖 Core，停在这里；日志：$TMP/install.out / install.err"; KEEP=1; exit 1; }

HOST_ID="$(cd "$ROOT/core" && uv run pam --data-dir "$CORE_DATA" host-id 2>/dev/null | tail -1)"
HOST_JSON="$(cd "$ROOT/core" && uv run pam --data-dir "$CORE_DATA" host-id --json 2>/dev/null | tail -1)"
CORE_PUB_B64="$(echo "$HOST_JSON" | python3 -c 'import sys,json; print(json.load(sys.stdin)["pubkey"])' 2>/dev/null || true)"
J_HOST="$(echo "$HOST_JSON" | python3 -c 'import sys,json; print(json.load(sys.stdin)["host_id"])' 2>/dev/null || true)"
[[ -n "$CORE_PUB_B64" && "$J_HOST" == "$HOST_ID" ]] && _pass "pam host-id --json 给出 pubkey，host_id 一致" "${HOST_ID}" \
  || _fail "pam host-id --json 不对" "${HOST_JSON:0:120}"

# ── 4. 反例：同一个码第二次 /register 应返回 409 ───────────────────────────────
echo
echo "── 4. 反例：重复 /register 应返回 409"
HTTP_409="$(curl -s -o /dev/null -w "%{http_code}" -m 5 -X POST "${RELAY_BASE}/register?code=${JOIN_CODE}" \
  -H "Content-Type: application/json" -d "{\"host_id\":\"${HOST_ID}\",\"pubkey\":\"${CORE_PUB_B64}\"}")"
[[ "$HTTP_409" == "409" ]] && _pass "重复注册返回 409" || _fail "重复注册应为 409，实际 ${HTTP_409}"

# ── 5. 反例：过期码（另起一个 JOIN_TTL_SEC=3 的中继，不影响主中继上的配对）──────
echo
echo "── 5. 反例：过期码"
if ! grep -q "JOIN_TTL_SEC" "$ROOT/relay/worker.js"; then
  _skip "过期码返回 410" "这份 relay/worker.js 不读 env.JOIN_TTL_SEC，TTL 调不短"
else
  TTL_PORT=$((RELAY_PORT + 1)); TTL_BASE="http://127.0.0.1:${TTL_PORT}"
  (cd "$ROOT/relay" && npx --yes wrangler@4 dev --port "${TTL_PORT}" --ip 127.0.0.1 \
     --persist-to "$TMP/relay-ttl-state" --var JOIN_TTL_SEC:3 --var "RELAY_SECRET:${SECRET}" \
     > "$TMP/wrangler-ttl.log" 2>&1) &
  PIDS+=($!)
  for i in $(seq 60); do curl -sf -m 2 "${TTL_BASE}/" >/dev/null 2>&1 && break; sleep 1; done
  T_RESP="$(curl -sf -m 10 -X POST "${TTL_BASE}/join" -H "X-Platform-Token: ${PLATFORM_TOKEN}" || true)"
  T_CODE="$(echo "$T_RESP" | python3 -c 'import sys,json; print(json.load(sys.stdin)["code"])' 2>/dev/null || true)"
  T_EXP="$(echo "$T_RESP" | python3 -c 'import sys,json; print(json.load(sys.stdin)["expires_in"])' 2>/dev/null || true)"
  if [[ -z "$T_CODE" ]]; then
    _fail "过期码：短 TTL 中继 /join 失败" "看 $TMP/wrangler-ttl.log"
  else
    [[ "$T_EXP" == "3" ]] && _pass "短 TTL 中继 /join expires_in=3" || _fail "短 TTL 中继 expires_in 应为 3" "实际 ${T_EXP}"
    sleep 5
    T_REG="$(curl -s -o /dev/null -w '%{http_code}' -m 5 -X POST "${TTL_BASE}/register?code=${T_CODE}" \
      -H "Content-Type: application/json" -d "{\"host_id\":\"${HOST_ID}\",\"pubkey\":\"${CORE_PUB_B64}\"}")"
    [[ "$T_REG" == "410" ]] && _pass "过期码 /register 返回 410" || _fail "过期码 /register 应为 410" "实际 ${T_REG}"
  fi
  _stop_wrangler "${TTL_PORT}"  # 用完就停，不等 trap
fi

# ── 6. Core 连上中继 ────────────────────────────────────────────────────────────
echo
echo "── 6. Core 经中继在线"
CORE_UP=0
for i in $(seq 40); do
  [[ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 "${RELAY_BASE}/h/${HOST_ID}/v1/health")" == "200" ]] && { CORE_UP=1; break; }
  sleep 0.5
done
[[ $CORE_UP -eq 1 ]] && _pass "中继 /h/${HOST_ID}/v1/health 200（Core 已连上）" \
  || _fail "Core 没连上中继" "看 $CORE_DATA/logs/serve.out"

# ── 7. Python 客户端：/wait + Noise 握手 ──────────────────────────────────────
echo
echo "── 7. Python 客户端（/wait + Noise 握手 + 校验）"

cd "$ROOT/core"
set +e  # client 失败也要走到汇总
uv run python -I "$ROOT/e2e/own_machine/client.py" \
  --relay "${RELAY_BASE}" \
  --code "${JOIN_CODE}" \
  --host-id "${HOST_ID}" \
  --core-pub "${CORE_PUB_B64}" \
  --claim "${CLAIM}" \
  --core-port "${CORE_PORT}" \
  --data-dir "${CORE_DATA}" \
  --core-skip="$( [[ $CORE_UP -eq 0 ]] && echo 1 || echo 0 )" \
  2>&1 | tee "$TMP/client.log"
CLIENT_EXIT="${PIPESTATUS[0]}"
set -e

# 把 client.py 的结果行汇入总结
while IFS= read -r line; do
  if [[ "$line" == "  ✓"* || "$line" == "  ✗"* || "$line" == "  ⊘"* ]]; then
    RESULTS+=("${line:2}")
  fi
done < "$TMP/client.log"
[[ $CLIENT_EXIT -ne 0 ]] && EXIT_CODE=1

# ── 汇总 ────────────────────────────────────────────────────────────────────────
echo
echo "════════════════════════════════════════════════════════════"
echo " 结果汇总"
echo "════════════════════════════════════════════════════════════"
for r in "${RESULTS[@]}"; do
  echo "  $r"
done
if [[ ${#SKIP_REASONS[@]} -gt 0 ]]; then
  echo
  echo " 跳过原因："
  for sr in "${SKIP_REASONS[@]}"; do
    echo "  • $sr"
  done
fi
echo
if [[ $EXIT_CODE -eq 0 ]]; then
  [[ ${#SKIP_REASONS[@]} -gt 0 ]] && echo " E2E OK（有 ${#SKIP_REASONS[@]} 项 SKIP）" || echo " E2E OK（全部通过）"
else
  echo " E2E FAILED"
fi
exit $EXIT_CODE
