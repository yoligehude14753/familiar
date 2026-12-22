#!/bin/bash
# 干什么：测试 relay 配对端点（/join、/register、/wait）：正常流程 + 错误用例（host_id 不匹配、已认领、码过期、CORS）
# RELAY_PORT=<端口> 换 wrangler dev 的端口（默认 8799；别人也在这台机上跑中继测试时错开）。
# 怎么跑：bash relay/e2e_pairing.sh（在仓库根目录）
# 需要：node/npx（wrangler）、uv（core，用于生成合法 host_id+pubkey）
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${RELAY_PORT:-8799}"
RELAY="http://127.0.0.1:${PORT}"
TMP="$(mktemp -d)"; PIDS=()
trap 'rm -f "$ROOT/relay/.dev.vars"; kill "${PIDS[@]}" 2>/dev/null || true; lsof -tiTCP:${PORT} -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true; [ -n "${KEEP:-}" ] && echo "日志在 $TMP" || rm -rf "$TMP"' EXIT

# 引导页行为断言（6b2b / 25b 用）：把页面里内联的 <script> 抠出来，用 stub 的 document / location 真跑一遍。
# 只跑页面自己的代码、不在这里重写一遍逻辑：页面改了，这里验的就是改过之后的行为。
# 用法：node "$TMP/join_stub.js" <页面 html> <location.hash> <期望 scheme>；成功打印深链与被擦的 hash，失败退出 1
cat > "$TMP/join_stub.js" <<'NODE'
const fs = require('fs')
const vm = require('vm')

const [file, hash, scheme] = process.argv.slice(2)
if (!file || !hash || !scheme) { console.error('用法：node join_stub.js <页面> <hash> <scheme>'); process.exit(2) }
const html = fs.readFileSync(file, 'utf8')
const code = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]).find((s) => s.includes('location.hash'))
if (!code) { console.error('FAIL 页面里没有读 location.hash 的内联脚本'); process.exit(1) }

const want = scheme + '://join#AbC_-123'
const els = {}
const el = (id) => ({ id, hidden: false, value: '', disabled: false, className: '', addEventListener() {}, select() {}, setSelectionRange() {} })
const document = { getElementById: (id) => (els[id] = els[id] || el(id)), execCommand: () => true }
const location = { hash, pathname: '/h/abcdefghijklmnop', search: '' }
const replaced = []
const history = { replaceState: (...args) => { replaced.push(args); location.hash = '' } }
vm.runInNewContext(code, { document, location, history, navigator: { userAgent: '' }, setTimeout, JSON, console })

const bad = []
const check = (ok, msg) => { if (!ok) bad.push(msg) }
check(!!els.open && els.open.href === want, `#open.href = ${els.open && els.open.href}，期望 ${want}`)
check(!!els.link && els.link.value === want, `#link.value = ${els.link && els.link.value}，期望 ${want}`)
check(!!els.hint && els.hint.hidden === true, '#hint 没被隐藏')
check(!!els.copy && els.copy.disabled === false, '#copy 仍是 disabled')
check(replaced.length === 1, `history.replaceState 调用 ${replaced.length} 次，期望 1 次`)
check(!!replaced[0] && replaced[0][2] === '/h/abcdefghijklmnop', `replaceState 的 URL = ${replaced[0] && replaced[0][2]}，期望 /h/abcdefghijklmnop（不带 hash）`)
if (bad.length) { console.error(`FAIL ${hash}：` + bad.join('；')); process.exit(1) }
console.log(`  深链 ${want}；#open.href = #link = 深链；#hint 隐藏；hash 被擦（replaceState → ${replaced[0][2]}）`)
NODE

# 先生成 5 对合法 host_id + pubkey（第 3 对写进 RESERVED_HOSTS 预占，模拟 heyi）
cd "$ROOT/core"
keypair() { PAM_HOME="$TMP/$1" uv run python -c 'import os;from pam.conf.config import load_config;from pam.identity.keys import Keys;k=Keys(load_config(os.environ["PAM_HOME"]).data_dir);print(k.host_id, k.pub_b64)'; }
uv run pam --help >/dev/null
read HOST_ID PUBKEY < <(keypair core1)
read HOST_ID2 PUBKEY2 < <(keypair core2)
read HOST_ID3 PUBKEY3 < <(keypair core3)
read HOST_ID4 PUBKEY4 < <(keypair core4)
read HOST_ID5 PUBKEY5 < <(keypair core5)
read HOST_ID6 PUBKEY6 < <(keypair core6)
echo "host_id: $HOST_ID / $HOST_ID2 / 预占 $HOST_ID3 / $HOST_ID4"
RESERVED="$HOST_ID3"

SECRET="${RELAY_SECRET:-$(openssl rand -hex 32)}"
# start_relay <.dev.vars 内容>：(重)起 wrangler dev，等 / 返回 "familiar relay" 再往下
JOIN_KEY="e2e-join-key-$$"  # 测试用口令，每次不同；仓库里没有真实口令
start_relay() {
  [ "${#PIDS[@]}" -gt 0 ] && kill "${PIDS[@]}" 2>/dev/null || true; PIDS=()
  lsof -tiTCP:${PORT} -sTCP:LISTEN 2>/dev/null | xargs kill 2>/dev/null || true; sleep 1
  # SITE_URL：引导页的下载入口（生产由 ops/deploy_relay.sh 的 --var SITE_URL 给；这里给个假站点，让 6b2 的断言能跑）
  printf '%s\nSITE_URL=%s\n' "$1" "${SITE_URL_TEST:-https://site.example.test}" > "$ROOT/relay/.dev.vars"
  (cd "$ROOT/relay" && npx --yes wrangler@4 dev --port ${PORT} --ip 127.0.0.1 --persist-to "$TMP/state" > "$TMP/wrangler.log" 2>&1) & PIDS+=($!)
  for i in $(seq 60); do
    curl -s -m 2 "$RELAY/" 2>/dev/null | grep -q "familiar relay" && { echo "wrangler dev 已启动"; return; }
    [ "$i" = 60 ] && { echo "wrangler dev 60 秒未就绪"; cat "$TMP/wrangler.log"; exit 1; }
    sleep 1
  done
}
# JOIN_TTL=6 让过期用例几秒内可测；JOIN_TEST_HOOKS=1 开手动触发清理的测试钩子
start_relay "$(printf 'RELAY_SECRET=%s\nPLATFORM_TOKEN=%s\nJOIN_TTL=6\nJOIN_TEST_HOOKS=1\nRESERVED_HOSTS=%s\n' "$SECRET" "$JOIN_KEY" "$RESERVED")"

PASS=0
# check <名称> <期望状态码> <实际状态码> [期望出现在响应里的子串]
check() {
  local name="$1" want="$2" got="$3" body="${4:-}" sub="${5:-}"
  if [[ "$got" == "$want" ]] && [[ -z "$sub" || "$body" == *"$sub"* ]]; then
    echo "PASS $name  status=$got  $body"; PASS=$((PASS+1))
  else
    echo "FAIL $name  want=$want${sub:+ 含\"$sub\"}  got=$got  $body"; exit 1
  fi
}
# req <方法> <路径> [curl 其余参数...]：把响应体放进 ${B}，状态码放进 $S
req() { local m="$1" path="$2"; shift 2; local out; out=$(curl -s -X "$m" "$RELAY$path" -w $'\n%{http_code}' "$@"); B="${out%$'\n'*}"; S="${out##*$'\n'}"; }
join() { req POST /join -H "X-Platform-Token: $JOIN_KEY"; echo "$B" | jq -r .code; }

# 1. OPTIONS 预检：检查 CORS 响应头
H=$(curl -s -o /dev/null -D - -X OPTIONS "$RELAY/join" -H "Origin: https://example.com" -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: X-Platform-Token" | tr -d '\r')
S=$(echo "$H" | head -1 | awk '{print $2}')
check "1 OPTIONS 预检" 200 "$S" "$(echo "$H" | grep -i '^access-control-allow-' | tr '\n' ' ')" "X-Platform-Token"

# 2. /join 正常
req POST /join -H "X-Platform-Token: $JOIN_KEY"; CODE=$(echo "$B" | jq -r .code)
check "2 /join 正常" 200 "$S" "$B" '"expires_in":6'
[[ "$CODE" =~ ^J-[0-9a-f]{8}$ ]] || { echo "FAIL 码格式 $CODE"; exit 1; }
# 普通响应也要带 CORS 头
# D6：白名单内的壳内页 Origin 必须原样回显（不再回 ACAO: *），白名单外的源一个 ACAO 都不给
JOIN_HDRS=$(curl -s -D - -o /dev/null -X POST "$RELAY/join" -H "X-Platform-Token: $JOIN_KEY" -H "Origin: app://familiar")
echo "$JOIN_HDRS" | grep -qi '^access-control-allow-origin: app://familiar' && echo "PASS 2b /join 对壳内页 Origin 回显 CORS 头" && PASS=$((PASS+1)) || { echo "FAIL 2b /join 没回显白名单 Origin"; exit 1; }
echo "$JOIN_HDRS" | grep -qi '^access-control-allow-origin: \*' && { echo "FAIL 2b2 /join 仍在回 ACAO: *"; exit 1; } || { echo "PASS 2b2 /join 不再回 ACAO: *"; PASS=$((PASS+1)); }
curl -s -D - -o /dev/null -X POST "$RELAY/join" -H "X-Platform-Token: $JOIN_KEY" -H "Origin: https://evil.example" | grep -qi '^access-control-allow-origin:' && { echo "FAIL 2b3 白名单外 Origin 也拿到了 ACAO"; exit 1; } || { echo "PASS 2b3 白名单外 Origin 无 ACAO"; PASS=$((PASS+1)); }

# 3. /join 无 token
req POST /join; check "3 /join 无 token" 403 "$S" "$B"

# 4. host_id 与 pubkey 不匹配
req POST "/register?code=$CODE" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID\",\"pubkey\":\"$PUBKEY2\"}"
check "4 host_id 与公钥不匹配" 400 "$S" "$B" "mismatch"

# 5. 正常注册，token 必须等于 HMAC(RELAY_SECRET, host_id)
req POST "/register?code=$CODE" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID\",\"pubkey\":\"$PUBKEY\"}"
check "5 /register 正常" 200 "$S" "$B" "relay_token"
# D5：v2. 前缀 + 域分隔（'relay-token|v2|' + host_id），旧格式 hex 仍被 tokenOk 兼容
WANT_TOKEN="v2.$(printf %s "relay-token|v2|$HOST_ID" | openssl dgst -sha256 -hmac "$SECRET" -hex | awk '{print $NF}')"
[[ "$(echo "$B" | jq -r .relay_token)" == "$WANT_TOKEN" ]] && echo "PASS 5b relay_token = v2. + HMAC(RELAY_SECRET, 'relay-token|v2|' + host_id)" && PASS=$((PASS+1)) || { echo "FAIL 5b relay_token 不对"; exit 1; }

# 6. /wait ready，带 host_id + core_pub
req GET "/wait?code=$CODE"
check "6 /wait ready" 200 "$S" "$B" "\"core_pub\":\"$PUBKEY\""
[[ "$(echo "$B" | jq -r .host_id)" == "$HOST_ID" ]] || { echo "FAIL 6 host_id 不符"; exit 1; }

# 6b–6d. /h/<host_id> 是「历史 /h/<id>#join= 链接与手改地址」的兜底页（正常扫码走 familiar:// 深链，web_link 严格排除中继）：
# 浏览器发的普通 GET（# 之后不发到服务器）要回 200 引导页，而不是以前的裸 404 not found。
# 这一页只认 16 位 host_id 的普通 GET，WS / v1/noise / v1/health 一字不动。
# checkhtml <名称> <期望状态码> <实际状态码> <响应体> <必须含的子串…>：失败打印整页，成功只打 title（HTML 太长）
checkhtml() {
  local name="$1" want="$2" got="$3" body="$4" s; shift 4
  if [[ "$got" != "$want" ]]; then echo "FAIL $name  want=$want  got=$got"; printf '%s\n' "$body"; exit 1; fi
  for s in "$@"; do
    [[ "$body" == *"$s"* ]] || { echo "FAIL $name 缺 \"$s\""; printf '%s\n' "$body"; exit 1; }
  done
  echo "PASS $name  status=$got  $(printf '%s' "$body" | grep -o '<title>[^<]*</title>' || echo '(无 title)')"; PASS=$((PASS+1))
}
req GET "/h/$HOST_ID" -H "Accept: text/html"
checkhtml "6b /h/<host_id> Accept html 回引导页" 200 "$S" "$B" "在 Familiar 中打开" "Open in Familiar" "扫码" "复制加入链接"
checkhtml "6b2 引导页双语 + 下载入口 + 本地拼深链（字面量，辅助）" 200 "$S" "$B" "Copy join link" "/download" "location.hash" "://join#" 'data-scheme="familiar"'
# 6b2b. 上面的字面量 grep 只证明「这些字在页面里」，不证明页面真能拼出深链（6b/6b2 保留作辅助）。
# 真断言：把页面内联 <script> 抠出来，node 用 stub document / location.hash 跑一遍，断 #open 的 href 和 #link 的值
# 都是 familiar://join#AbC_-123、#hint 被隐藏、拼完 hash 被 replaceState 擦掉（地址栏不留加入码）。
# 6b2c/6b2d 顺带验历史的两种写法：带 base64 padding（==）、后面还跟着别的片段（&from=x），都要拼出同一条深链。
printf '%s' "$B" > "$TMP/join_page.html"
node "$TMP/join_stub.js" "$TMP/join_page.html" '#join=AbC_-123' familiar && echo "PASS 6b2b 内联脚本真拼出 familiar://join#AbC_-123 并擦掉 hash" && PASS=$((PASS+1)) || { echo "FAIL 6b2b 引导页内联脚本没拼出深链"; exit 1; }
node "$TMP/join_stub.js" "$TMP/join_page.html" '#join=AbC_-123==' familiar && echo "PASS 6b2c 带 base64 padding 的 hash 照样拼出深链" && PASS=$((PASS+1)) || { echo "FAIL 6b2c padding 的 hash 没拼出深链"; exit 1; }
node "$TMP/join_stub.js" "$TMP/join_page.html" '#join=AbC_-123&from=x' familiar && echo "PASS 6b2d hash 后面跟别的片段照样拼出深链" && PASS=$((PASS+1)) || { echo "FAIL 6b2d 带后缀的 hash 没拼出深链"; exit 1; }
# 6b3. 引导页零旧品牌。旧名/别名的唯一来源是本仓库的两张数据表
# （core/src/pam/data/pre_rename_identity.json 与 ops/ci/brand_aliases.json）：
# 脚本里再写一份字面量，check_brand 会把它当成白名单外的旧名残留而判红（旧名只许出现在数据表里）。
BRANDS="$(
  cd "$ROOT/core" && uv run python - "$ROOT" <<'PY'
import json, pathlib, sys

root = pathlib.Path(sys.argv[1])
ident = json.loads((root / "core/src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))
tokens = set()
for key in ("windows_product_names", "url_schemes", "share_code_prefixes"):
    tokens.update(ident.get(key) or [])
for app in ident.get("mac_app_names") or []:  # 去掉 .app 后缀，只留产品名
    tokens.add(app[:-4] if app.endswith(".app") else app)
for entry in json.loads((root / "ops/ci/brand_aliases.json").read_text(encoding="utf-8"))["aliases"]:
    tokens.add(entry["text"])
print("\n".join(sorted(t for t in tokens if t.strip())))
PY
)"
while IFS= read -r brand; do
  [ -n "$brand" ] || continue
  if printf '%s' "$B" | grep -qiF -- "$brand"; then echo "FAIL 6b3 引导页出现旧品牌 $brand"; exit 1; fi
done <<< "$BRANDS"
echo "PASS 6b3 引导页零旧品牌（$(printf '%s\n' "$BRANDS" | grep -c .) 条：旧名取自 pre_rename_identity.json，别名取自 brand_aliases.json）"; PASS=$((PASS+1))
# 6b4. 尾部斜杠同样给引导页：状态码 + content-type + 正文一起断言。
# 只比 content-type 会把「404 页也回 text/html」当成通过（原来就是这么假绿的）。
RES=$(curl -s -o "$TMP/6b4.html" -w '%{http_code} %{content_type}' -H "Accept: text/html" "$RELAY/h/$HOST_ID/")
if [[ "$RES" == "200 text/html"* ]] && grep -q 'data-scheme=' "$TMP/6b4.html"; then
  echo "PASS 6b4 /h/<host_id>/ 尾部斜杠 ${RES}，正文含 data-scheme="; PASS=$((PASS+1))
else
  echo "FAIL 6b4 尾部斜杠 want=\"200 text/html*\" 且正文含 data-scheme=，got=\"$RES\""; sed -n 1,10p "$TMP/6b4.html"; exit 1
fi
# 既有路由行为不变：这台 host 没有 Core 连着 → /v1/health 仍 503 host_offline；/v1/noise 没带 Upgrade 仍 426
req GET "/h/$HOST_ID/v1/health"; check "6c /h/<host_id>/v1/health 行为不变" 503 "$S" "$B" "host_offline"
req GET "/h/$HOST_ID/v1/noise"; check "6d /h/<host_id>/v1/noise 未升级仍 426" 426 "$S" "$B" "expected websocket"

# 7. 同一码再用
req POST "/register?code=$CODE" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID2\",\"pubkey\":\"$PUBKEY2\"}"
check "7 码已用过" 409 "$S" "$B" "already used"

# 8. host_id 已被认领（新码）
C2=$(join)
req POST "/register?code=$C2" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID\",\"pubkey\":\"$PUBKEY\"}"
check "8 host_id 已被认领" 409 "$S" "$B" "already claimed"

# 9. RESERVED_HOSTS 预占的 host_id（公钥匹配也不行）
req POST "/register?code=$C2" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID3\",\"pubkey\":\"$PUBKEY3\"}"
check "9 预占 host_id 被拒" 409 "$S" "$B" "already claimed"
req POST "/register?code=$C2" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID2\",\"pubkey\":\"$PUBKEY2\"}"
check "9b 未认领 host_id 可注册" 200 "$S" "$B" "relay_token"

# 10. 不存在的码
req GET "/wait?code=J-deadbeef"; check "10 /wait 不存在的码" 404 "$S" "$B"
req POST "/register?code=J-ffffffff" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID2\",\"pubkey\":\"$PUBKEY2\"}"
check "11 /register 不存在的码" 404 "$S" "$B"

# 12/13. 码过期（TTL=6 秒）：/wait 回 410 并删记录，之后再查是 404
C3=$(join); sleep 7
req GET "/wait?code=$C3"; check "12 /wait 过期码" 410 "$S" "$B" "expired"
req GET "/wait?code=$C3"; check "13 过期记录已删" 404 "$S" "$B"
C4=$(join); sleep 7
req POST "/register?code=$C4" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID4\",\"pubkey\":\"$PUBKEY4\"}"
check "14 /register 过期码" 410 "$S" "$B" "expired"

# 15. /wait 未注册时长轮询到超时回 pending（TTL 6 秒内会先过期，所以这条只验证轮询期间不提前返回：3 秒后断开）
C5=$(join)
T0=$(date +%s); curl -s -m 3 "$RELAY/wait?code=$C5" >/dev/null || true; T1=$(date +%s)
(( T1 - T0 >= 3 )) && echo "PASS 15 /wait 未注册时挂起不提前返回" && PASS=$((PASS+1)) || { echo "FAIL 15 /wait 提前返回"; exit 1; }

# 16. 定时清理：/join 写入时设好 alarm；手动跑一次 alarm，过期码被删（/wait 回 404 而不是 410），新码留着
C6=$(join); sleep 7; C7=$(join)
req POST /__test__/sweep
check "16 手动触发 alarm" 200 "$S" "$B" '"alarm_was_set":true'
BEFORE=$(echo "$B" | jq .before); AFTER=$(echo "$B" | jq .after); NEXT=$(echo "$B" | jq .next_alarm)
(( AFTER < BEFORE )) && [[ "$NEXT" != null ]] && echo "PASS 16b 清理掉 $((BEFORE-AFTER)) 条，剩 $AFTER 条，下一次 alarm=$NEXT" && PASS=$((PASS+1)) || { echo "FAIL 16b before=$BEFORE after=$AFTER next=$NEXT"; exit 1; }
req GET "/wait?code=$C6"; check "16c 过期码已被 alarm 删除" 404 "$S" "$B" "not_found"
req POST "/register?code=$C7" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID5\",\"pubkey\":\"$PUBKEY5\"}"
check "16d 未过期的码没被误删" 200 "$S" "$B" "relay_token"
[[ "$(echo "$B" | jq -r .relay_url)" == "$RELAY" ]] && echo "PASS 16e /register 回的 relay_url 是中继自己的地址（不写死域名）" && PASS=$((PASS+1)) || { echo "FAIL 16e $B"; exit 1; }
# 17. 全部过期后再清理一次：没有剩余记录，alarm 撤掉
sleep 7; req POST /__test__/sweep
check "17 全过期后清理" 200 "$S" "$B" '"after":0'
[[ "$(echo "$B" | jq .next_alarm)" == null ]] && echo "PASS 17b 无剩余记录，alarm 已撤" && PASS=$((PASS+1)) || { echo "FAIL 17b $B"; exit 1; }

# 18. 不配 RELAY_SECRET 重起：/register 回 500，响应里没有 relay_token；测试钩子线上默认关
start_relay "$(printf 'PLATFORM_TOKEN=%s\n' "$JOIN_KEY")"
C8=$(join)
req POST "/register?code=$C8" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID4\",\"pubkey\":\"$PUBKEY4\"}"
check "18 缺 RELAY_SECRET" 500 "$S" "$B"
[[ "$B" != *relay_token* ]] && echo "PASS 18b 响应不含 relay_token" && PASS=$((PASS+1)) || { echo "FAIL 18b $B"; exit 1; }
req POST /__test__/sweep; check "19 未设 JOIN_TEST_HOOKS 时测试钩子关闭" 404 "$S" "$B"

LEGACY_KEY="familiar-join-v1"  # 历史兼容口令：旧客户端一直带它
# 20. 没设 PLATFORM_TOKEN、也没开 ALLOW_DEFAULT_JOIN_TOKEN（自建默认）：一律 503，带什么口令都不行
start_relay "$(printf 'RELAY_SECRET=%s\n' "$SECRET")"
req POST /join -H "X-Platform-Token: $LEGACY_KEY"; check "20 缺 PLATFORM_TOKEN 且无兼容开关：带旧口令也拒绝" 503 "$S" "$B" "PLATFORM_TOKEN"
req POST /join; check "20b 缺 PLATFORM_TOKEN 且无兼容开关：不带口令也拒绝" 503 "$S" "$B" "PLATFORM_TOKEN"
# 21. 设了 PLATFORM_TOKEN、没开兼容开关：只认它
start_relay "$(printf 'RELAY_SECRET=%s\nPLATFORM_TOKEN=my-own-key\n' "$SECRET")"
req POST /join -H "X-Platform-Token: $LEGACY_KEY"; check "21 自己的口令：旧口令被拒" 403 "$S" "$B"
req POST /join -H "X-Platform-Token: my-own-key"; check "21b 自己的口令：正确值放行" 200 "$S" "$B" '"code":"J-'
req POST /join -H "X-Platform-Token: my-own-ke"; check "21c 自己的口令：前缀不行" 403 "$S" "$B"
# 22. 官方形态：ALLOW_DEFAULT_JOIN_TOKEN=1、没设 PLATFORM_TOKEN：不是 503，旧口令放行，错口令 403；旧客户端整条流程 /join → /register → /wait 通
start_relay "$(printf 'RELAY_SECRET=%s\nALLOW_DEFAULT_JOIN_TOKEN=1\n' "$SECRET")"
req POST /join; check "22 兼容开关、无 PLATFORM_TOKEN：不带口令 403（不是 503）" 403 "$S" "$B"
req POST /join -H "X-Platform-Token: wrong-key"; check "22b 兼容开关、无 PLATFORM_TOKEN：错口令 403" 403 "$S" "$B"
req POST /join -H "X-Platform-Token: familiar-join-v"; check "22c 兼容开关、无 PLATFORM_TOKEN：旧口令前缀 403" 403 "$S" "$B"
req POST /join -H "X-Platform-Token: $LEGACY_KEY"; check "22d 兼容开关、无 PLATFORM_TOKEN：旧口令放行" 200 "$S" "$B" '"code":"J-'
LCODE=$(echo "$B" | jq -r .code)
req POST "/register?code=$LCODE" -H "Content-Type: application/json" -d "{\"host_id\":\"$HOST_ID6\",\"pubkey\":\"$PUBKEY6\"}"; check "22e 旧口令拿到的码 /register 成功" 200 "$S" "$B" "relay_token"
req GET "/wait?code=$LCODE"; check "22f 旧口令拿到的码 /wait ready" 200 "$S" "$B" '"status":"ready"'
# 23. 官方形态且之后又设了 PLATFORM_TOKEN（ALLOW 仍开）：新口令和旧口令都放行，错口令 403
start_relay "$(printf 'RELAY_SECRET=%s\nALLOW_DEFAULT_JOIN_TOKEN=1\nPLATFORM_TOKEN=my-own-key\n' "$SECRET")"
req POST /join -H "X-Platform-Token: my-own-key"; check "23 兼容开关 + 自己的口令：新口令放行" 200 "$S" "$B" '"code":"J-'
req POST /join -H "X-Platform-Token: $LEGACY_KEY"; check "23b 兼容开关 + 自己的口令：旧口令仍放行" 200 "$S" "$B" '"code":"J-'
req POST /join -H "X-Platform-Token: wrong-key"; check "23c 兼容开关 + 自己的口令：错口令 403" 403 "$S" "$B"
# 24. 兼容开关只认 "1"：写成别的值等于没开
start_relay "$(printf 'RELAY_SECRET=%s\nALLOW_DEFAULT_JOIN_TOKEN=true\n' "$SECRET")"
req POST /join -H "X-Platform-Token: $LEGACY_KEY"; check "24 兼容开关不是 1：仍 503" 503 "$S" "$B" "PLATFORM_TOKEN"

# 25. JOIN_SCHEME 的部署出口：治理版（familiar-gov）的引导页要拼 familiar-gov://join#…，
# 这个值由 ops/deploy_relay.sh 从配置表 PAM_URL_SCHEME 取，作为 --var JOIN_SCHEME 传给同一个 Worker。
# 这里两头都验：页面（data-scheme + 内联脚本真拼出来的深链）和部署脚本真会传下去的那个 --var。
start_relay "$(printf 'RELAY_SECRET=%s\nJOIN_SCHEME=familiar-gov\n' "$SECRET")"
req GET "/h/$HOST_ID" -H "Accept: text/html"
checkhtml "25 JOIN_SCHEME=familiar-gov 时页面 data-scheme 跟着变" 200 "$S" "$B" 'data-scheme="familiar-gov"'
GOV="$(printf '%s' "$B" | sed -n 's/.*<body data-scheme="\([^"]*\)".*/\1/p')"
printf '%s' "$B" > "$TMP/gov_page.html"
node "$TMP/join_stub.js" "$TMP/gov_page.html" '#join=AbC_-123' "$GOV" && echo "PASS 25b familiar-gov 部署里内联脚本拼的是 familiar-gov://join#AbC_-123" && PASS=$((PASS+1)) || { echo "FAIL 25b familiar-gov 页面没拼出 familiar-gov 深链"; exit 1; }
# 把 ops/deploy_relay.sh 里 JOIN_SCHEME 那两行原样取出来跑（只把取值函数 familiar_build_get 换成桩），
# 确认它给 PAM_URL_SCHEME=familiar-gov 传的就是 --var JOIN_SCHEME:familiar-gov，和页面上的 data-scheme 同一个值。
DEPLOY_VAR="$(
  DEPLOY=()
  familiar_build_get() { [[ "$1" == PAM_URL_SCHEME ]] && printf %s familiar-gov; return 0; }
  eval "$(grep -E '^SCHEME="|^\[\[ -n "\$SCHEME"' "$ROOT/ops/deploy_relay.sh")"
  printf '%s' "${DEPLOY[*]}"
)"
if [[ "$DEPLOY_VAR" == *"--var JOIN_SCHEME:$GOV"* ]]; then
  echo "PASS 25c ops/deploy_relay.sh 把 PAM_URL_SCHEME=$GOV 作为 $DEPLOY_VAR 传下去（与页面 data-scheme 同步）"; PASS=$((PASS+1))
else
  echo "FAIL 25c deploy var=\"$DEPLOY_VAR\"，页面 data-scheme=\"$GOV\""; exit 1
fi

echo "===== $PASS 项全部通过 ====="
