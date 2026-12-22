#!/bin/bash
# 干什么：本机跑通「用我自己的机器」：wrangler dev 跑中继（:8797，worker 默认取 claude/own-machine-relay 分支的 relay/worker.js）→ web 客户端 POST /join 拿码 →
#   本脚本扮演安装脚本：用这个码 POST /register、把 relay_token 写进临时 Core 的配置、起 pam serve（助手挑的空闲口）→ 客户端 /wait 拿到 host_id → 存自选入口 → 经中继连上、调 core.status。
#   登录一步待定：中继不转 HTTP，新机器经中继第一次登录还没有路；这里客户端在本机 POST 临时 Core 的 /v1/auth/login 拿令牌。
# 怎么跑：bash web/test/own_machine_e2e.sh（仓库根）；WORKER=<worker.js 路径> 换中继实现；KEEP=1 保留日志。
# 临时 Core 的数据目录 / 端口 / 假地址 familiar.env / 删前记 host_id / 只清自己登记的：core/tests/support/temp_core.py（运行环境管理步 8）；本脚本的中继是本机 wrangler dev（回环），Core 只带回环地址。
# 需要：web/node_modules、npx（wrangler@4）、uv（core）、openssl。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PORT=8797; RELAY="http://127.0.0.1:$PORT"
TC=(python3 "$ROOT/core/tests/support/temp_core.py")
eval "$("${TC[@]}" new --prefix pam-own-machine- --shell --owner-pid $$)"   # TC_HOME = Core 数据目录（同时放日志、中继副本、加入码），TC_PORT = Core 口
TMP="$TC_HOME"; CORE_PORT="$TC_PORT"; PIDS=()
trap 'kill "${PIDS[@]}" 2>/dev/null || true; lsof -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true; if [ -n "${KEEP:-}" ]; then echo "日志在 $TMP"; "${TC[@]}" down "$TMP" --keep; else "${TC[@]}" down "$TMP" || echo "没删：$TMP"; fi' EXIT
SECRET="$(openssl rand -hex 32)"

mkdir -p "$TMP/relay"
if [ -n "${WORKER:-}" ]; then cp "$WORKER" "$TMP/relay/worker.js"; else git -C "$ROOT" show claude/own-machine-relay:relay/worker.js > "$TMP/relay/worker.js"; fi
cp "$ROOT/relay/wrangler.jsonc" "$TMP/relay/"
printf 'RELAY_SECRET=%s\n' "$SECRET" > "$TMP/relay/.dev.vars"
(cd "$TMP/relay" && npx --yes wrangler@4 dev --port $PORT --ip 127.0.0.1 > "$TMP/wrangler.log" 2>&1) & PIDS+=($!)
for i in $(seq 60); do curl -s -m 2 "$RELAY/" >/dev/null 2>&1 && break; sleep 1; done
curl -sf "$RELAY/" >/dev/null || { echo "wrangler dev 没起来"; tail -20 "$TMP/wrangler.log"; exit 1; }

# 客户端（真 web 代码）：后台跑，先写出加入码再等
"$ROOT/web/node_modules/.bin/rolldown" "$ROOT/web/test/own_machine_e2e.ts" --file "$TMP/client.mjs" --platform node --format esm --module-types .css=empty > "$TMP/build.log" 2>&1
node "$TMP/client.mjs" "$RELAY" "$TMP/code" "http://127.0.0.1:$CORE_PORT" > "$TMP/client.log" 2>&1 & CLIENT=$!
for i in $(seq 40); do [ -s "$TMP/code" ] && break; sleep 0.5; done
CODE="$(cat "$TMP/code")"; echo "加入码 $CODE"

# 安装脚本那一侧：建 Core 数据目录、拿 host_id + 公钥、持码注册、写中继配置、起 Core
cd "$ROOT/core"
export PAM_HOME="$TMP"
uv run pam --help >/dev/null
read -r HOST_ID PUB < <(uv run python -c 'import os;from pam.conf.config import load_config;from pam.identity.keys import Keys;k=Keys(load_config(os.environ["PAM_HOME"]).data_dir);print(k.host_id,k.pub_b64)')
REG="$(curl -sf -X POST "$RELAY/register?code=$CODE" -H 'content-type: application/json' -d "{\"host_id\":\"$HOST_ID\",\"pubkey\":\"$PUB\"}")"
echo "register → $REG"
python3 -c 'import json,sys;print(json.loads(sys.argv[1])["relay_token"])' "$REG" > "$TMP/token"
python3 - "$PAM_HOME/config.toml" "$RELAY" "$TMP/token" <<'PY'
import sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text()
s = s.replace('relay_url = ""', f'relay_url = "{sys.argv[2]}"', 1).replace('relay_token_file = ""', f'relay_token_file = "{sys.argv[3]}"', 1)
p.write_text(s)
PY
"${TC[@]}" check "$TMP"   # 带真地址的不许起
uv run pam serve --host 127.0.0.1 --port $CORE_PORT > "$TMP/core.log" 2>&1 & PIDS+=($!)
"${TC[@]}" proc "$TMP" "${PIDS[-1]}"

wait $CLIENT && ok=1 || ok=0
cat "$TMP/client.log"
grep "中继" "$TMP/core.log" | tail -2 || true
[ $ok = 1 ] && grep -q OWN_MACHINE_E2E_OK "$TMP/client.log" && echo "E2E OK" || { echo "E2E FAIL"; KEEP=1; exit 1; }
