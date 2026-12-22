#!/bin/bash
# 干什么：发布共享算力中继（relay/share/worker.js，Worker familiar-share），按组配置 HA_SHARE_RELAY_URL 第一个地址的主机名挂 CF 自定义域名，发完探 /share/health。
#         不碰 Noise 中继 familiar-relay，不开 *.workers.dev。
#         网页预检朋友口令的 CORS 来源（Worker 变量 PEEK_ORIGINS，只对 /share/peek 生效）：默认 = 站点地址（配置表 PAM_SITE_URL）+ 本机（localhost / 127.0.0.1 任意端口）；
#         备用下载口（官方备用线路的 sslip 入口）不在默认来源里：它前面是 Core 本身，/s 回的是 Core 网页版而不是口令落地页，按现有代码浏览器里没有页面会从那个来源调 /share/peek，放行没有收益；
#         真要让它也做网页预检，先让它能出口令落地页，再显式加进 PEEK_ORIGINS。
#         自建 / 多个站点：PEEK_ORIGINS="https://a.example https://b.example" bash ops/deploy_share_relay.sh；PEEK_ORIGINS="" 关掉网页预检。
# 怎么跑：bash ops/deploy_share_relay.sh（--dry-run 只打包检查不上传；--allow-unverified-smoke 见下）。验收：RELAY=<地址> bash relay/share/e2e_local.sh
# 发布后自检（顺序固定）：
#   ① /share/health 必须在超时内给 ok=true、service=familiar-share；**显式传了 BUILD_SHA**（环境变量或参数）时响应里的 build
#      还必须等于它 —— 任一不满足就非零退出（退出码 1），不再「首个 200 就 break」。没传 BUILD_SHA 的手工跑只对 build 告警。
#   ② 带前缀口令的签名 smoke：POST /share/peek {"code":"FAMILIAR-0000-0000-0000-0000"} 必须回 403 wrong_code；
#      回 400 bad_code 或别的响应都以非零退出（= 线上 worker 还停在剥 FAMILIAR- 前缀之前，台账 #1 的 P0，DEPLOY.md 那条发布漂移）。
#      签名复用 relay/share/ref_client.py 的 Device.headers（不另写一套）；解释器要先跑一次离线自检
#      （Device(None).headers('POST','/share/peek',b'{}') 能出签名头），不复用只 import cryptography 就对、实际调不动的那个;
#      找不到这样的解释器时默认非零退出（退出码 3），显式 --allow-unverified-smoke 或 ALLOW_UNVERIFIED_SMOKE=1 才放行并打醒目提示
#      （只认字面 1：=2 / -1 / true 都不放行，见下面 ALLOW_UNVERIFIED 的解析）。
# 退出码：0 = 发布完成 + 自检通过（或没传 BUILD_SHA 时 build 不符只告警）；1 = 发布没完成 / health 不符 / smoke 断言失败；
#         3 = 环境缺能跑的 python + cryptography，签名 smoke 没跑 = 按未验收处理（显式放行后回到 0）。
# 需要：ops/secrets/ha_group.env 里的 HA_SHARE_RELAY_URL（PAM_HA_GROUP 可改路径）；wrangler 已登录，或设 CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN。
# 回滚：只停用 = 组配置清空 HA_SHARE_RELAY_URL / 关 compute_share 模块；撤下 = cd relay/share && npx wrangler@4 delete --name familiar-share（所有口令作废）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
GROUP="${PAM_HA_GROUP:-$ROOT/ops/secrets/ha_group.env}"
[[ -f "$GROUP" ]] && source "$GROUP"
URL="${HA_SHARE_RELAY_URL:-}"; URL="${URL%% *}"; URL="${URL%/}"
[[ "$URL" == https://* ]] || { echo "HA_SHARE_RELAY_URL 没配或不是 https（${GROUP}）" >&2; exit 1; }
HOST="${URL#https://}"; HOST="${HOST%%/*}"
[[ "$HOST" == *.workers.dev ]] && { echo "不用 *.workers.dev（国内基本不通），请配自定义域名" >&2; exit 1; }
source "$ROOT/ops/lib/build_env.sh"
PEEK="${PEEK_ORIGINS-$(familiar_build_get PAM_SITE_URL) http://localhost:* http://127.0.0.1:*}"
# 参数：--dry-run 只打包检查；--allow-unverified-smoke 允许「签名 smoke 跑不了」时按通过处理（默认不放行）
DRY=0
# 放行开关只认 1：ALLOW_UNVERIFIED_SMOKE=2 / -1 / true 之类都**不算**放行（宽判据等于把「前缀契约没验收」当默认）。
# 解析后一律布尔化成 0/1，后面只比较字符串，不再把它当算术真值用。
ALLOW_UNVERIFIED=0
[[ "${ALLOW_UNVERIFIED_SMOKE:-0}" == "1" ]] && ALLOW_UNVERIFIED=1
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --allow-unverified-smoke) ALLOW_UNVERIFIED=1 ;;
    *) echo "未知参数：${arg}（认 --dry-run / --allow-unverified-smoke）" >&2; exit 1 ;;
  esac
done
# 发上去的是哪个 commit：写进 Worker 变量 BUILD_SHA，/share/health 回读得到（没有 git 就是 unknown）
# 显式传了 BUILD_SHA（CI / 发布流水线）时它同时是 health 的硬门槛；没传就只告警，不卡手工跑。
SHA="${BUILD_SHA:-$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || true)}"; SHA="${SHA:-unknown}"
EXPECT="${BUILD_SHA:-}"
cd "$ROOT/relay/share"
if (( DRY )); then
  npx --yes wrangler@4 deploy --dry-run --domain "$HOST" --var "PEEK_ORIGINS:$PEEK" --var "BUILD_SHA:$SHA"
  exit 0
fi
npx --yes wrangler@4 deploy --domain "$HOST" --var "PEEK_ORIGINS:$PEEK" --var "BUILD_SHA:$SHA"

# 取 /share/health 里的顶层字段（python3 优先：JSON 里带空格也认；没有 python3 就退回正则式的字符串匹配）。
json_field() {
  if command -v python3 >/dev/null 2>&1; then
    printf '%s' "$1" | python3 -c 'import json,sys
d = json.load(sys.stdin)
v = d.get(sys.argv[1])
print("" if v is None else (str(v).lower() if isinstance(v, bool) else v))' "$2" 2>/dev/null && return 0
  fi
  printf '%s' "$1" | sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\"\{0,1\}\([^\",}]*\)\"\{0,1\}.*/\1/p"
}

# health 探测循环：ok + service 是硬条件（部署没生效就不能算发布成功），build 只在显式传了 BUILD_SHA 时是硬条件。
# 判据是**同一次响应**同时满足三条才置成功并退出（不保留跨轮粘性标记）：
#   改之前是「哪一轮见过 ok=true + service 就置 SVC_OK=1，循环结束后再拿最后一次的 build 去核」——
#   两轮的结果被拼在一起：第一轮合格的旧响应置了标记，后面几轮 build 不符 / 是另一个实例的脏响应（ok=false）
#   也清不掉它，最后只要有任意一次响应的 build 对上了就误判通过。现在三条必须在同一份 body 上成立。
HEALTH=""; GOT_BUILD=""; VERIFIED=0
for i in $(seq 30); do
  if body="$(curl -fsS -m 5 "$URL/share/health" 2>/dev/null)"; then
    HEALTH="$body"
    GOT_BUILD="$(json_field "$HEALTH" build)"
    if [[ "$(json_field "$HEALTH" ok)" == "true" && "$(json_field "$HEALTH" service)" == "familiar-share" ]]; then
      if [[ -z "$EXPECT" ]]; then
        VERIFIED=1; break                               # 没传 BUILD_SHA：ok + service 对了就算过，build 下面只告警
      elif [[ "$GOT_BUILD" == "$EXPECT" ]]; then
        VERIFIED=1; break                               # 传了：同一次响应里的 build 也必须是本次这版
      else
        echo "health：ok/service 对了，但 build=${GOT_BUILD:-缺} ≠ BUILD_SHA=${EXPECT}，继续等" >&2
      fi
    else
      echo "health 不符（要 ok=true、service=familiar-share）：${HEALTH:-空} " >&2
    fi
  fi
  sleep 2
done
[[ -n "$HEALTH" ]] || {
echo "发布完成但 $URL/share/health 60 秒内没通（新域名证书可能还在签发），稍后再探" >&2
exit 1
}
(( VERIFIED == 1 )) || {
echo "发布未验收：$URL/share/health 60 秒内没有一次响应同时给出 ok=true + service=familiar-share${EXPECT:+ + build=${EXPECT}}（最后一次实际：${HEALTH}）" >&2
exit 1
}
if [[ -n "$EXPECT" ]]; then
  # 走到这里 = 同一次响应里 build 已经等于 BUILD_SHA（上面三条一起判过了），这里只报结果
  echo; echo "health：${HEALTH}（build 与 BUILD_SHA=${EXPECT} 一致）"
else
  echo; echo "health：${HEALTH}"
  # 没传 BUILD_SHA（手工跑）不拦发布，但要说一声：--var BUILD_SHA 没生效时，下次查发布漂移就少一条线索
  [[ "$GOT_BUILD" == "$SHA" ]] || echo "警告：/share/health 的 build=${GOT_BUILD:-缺} ≠ 本次 --var 带上的 ${SHA}（--var BUILD_SHA 可能没生效，只告警）" >&2
fi

# 带前缀口令的签名 smoke：线上 worker 若还停在「只认 16 位裸本体」，这里必然 400 bad_code —— 立刻炸出来，别等用户兑不上。
# 返回码：0 = 403 wrong_code（认前缀）；1 = bad_code 或别的意外响应（P0）；3 = 环境缺能跑的解释器，smoke 没跑（调用方决定放不放行）
prefix_smoke() {
  # 解释器：Core 的 venv 优先（cryptography 一定在），其次 PATH 里的 python3 / python。
  # 判据不是 "import cryptography 成功"，而是**真跑一次离线自检**：Device(None).headers(...) 得能出签名头才算可用。
  local py="" cand
  for cand in "$ROOT/core/.venv/bin/python" "$ROOT/core/.venv/bin/python3" python3 python; do
    command -v "$cand" >/dev/null 2>&1 || continue
    "$cand" - "$ROOT/relay/share" >/dev/null 2>&1 <<'PY' && { py="$cand"; break; }
import sys, types

sys.path.insert(0, sys.argv[1])
try:
    import aiohttp  # noqa: F401
except ImportError:  # ref_client 顶层 import aiohttp（HTTP 客户端用）；离线自检只借签名，不需要网络客户端
    sys.modules["aiohttp"] = types.ModuleType("aiohttp")
from ref_client import Device

h = Device(None).headers("POST", "/share/peek", b"{}")
need = ("X-Familiar-Device", "X-Familiar-Pub", "X-Familiar-Ts", "X-Familiar-Nonce", "X-Familiar-Sig")
assert isinstance(h, dict) and len(h) >= 4 and all(h.get(k) for k in need), h
PY
  done
  [[ -n "$py" ]] || {
  echo "警告：找不到能跑离线签名自检的 python（core/.venv / python3 / python）：带前缀签名 smoke 没跑，本次发布未验证前缀契约" >&2
  return 3
  }
  "$py" - "$ROOT/relay/share" "$URL" "${GOT_BUILD:-}" <<'PY'
import json, sys, types, urllib.error, urllib.request

lib, url = sys.argv[1], sys.argv[2].rstrip("/")
build = (sys.argv[3] if len(sys.argv) > 3 else "") or "未知"
sys.path.insert(0, lib)
try:
    import aiohttp  # noqa: F401
except ImportError:  # ref_client 顶层 import aiohttp（HTTP 客户端用），smoke 只借它的签名，不需要网络客户端
    sys.modules["aiohttp"] = types.ModuleType("aiohttp")
from ref_client import Device  # 复用同一套 Ed25519 头构造，别另写一套

body = json.dumps({"code": "FAMILIAR-0000-0000-0000-0000"}).encode()
h = Device(None).headers("POST", "/share/peek", body)
h["Content-Type"] = "application/json"
try:
    with urllib.request.urlopen(urllib.request.Request(url + "/share/peek", data=body, headers=h, method="POST"), timeout=10) as r:
        status, raw = r.status, r.read()
except urllib.error.HTTPError as e:
    status, raw = e.code, e.read()
except OSError as e:
    print(f"带前缀签名 smoke 没连上 {url}/share/peek：{e}（build={build}）", file=sys.stderr)
    sys.exit(1)
try:
    doc = json.loads(raw or b"{}") or {}
except ValueError:
    doc = {}
code = ((doc.get("error") or {}) if isinstance(doc, dict) else {}).get("code")

if status == 403 and code == "wrong_code":
    print(f"smoke ok：带前缀口令 → {status} {code}（线上 worker 认 FAMILIAR- 前缀；build={build}）")
    sys.exit(0)
if status == 400 and code == "bad_code":
    print("=" * 78, file=sys.stderr)
    print("P0 · 带前缀口令仍被拒成 bad_code：线上 worker 不剥 FAMILIAR- 前缀（发布漂移，台账 #1 / BUG-09）", file=sys.stderr)
    print(f"  请求：POST {url}/share/peek  {{\"code\":\"FAMILIAR-0000-0000-0000-0000\"}}", file=sys.stderr)
    print(f"  实际：{status} {code}   build={build}   期望：403 wrong_code", file=sys.stderr)
    print("  → 用户侧表现：链接永远兑不上，界面提示「口令格式不对」；连点还会被计成爆破变成 rate_limited", file=sys.stderr)
    print("  → 先确认这次发的就是 relay/share/worker.js 这一版（codes.generated.js 剥前缀那条），", file=sys.stderr)
    print("    再看 /share/health 的 build 是不是本次 commit；都不对就重发，别只重启域名", file=sys.stderr)
    print("=" * 78, file=sys.stderr)
    sys.exit(1)
print(f"带前缀签名 smoke 结果意外：{status} {code}   build={build}   期望 403 wrong_code", file=sys.stderr)
sys.exit(1)
PY
}
SMOKE_RC=0
prefix_smoke || SMOKE_RC=$?
if (( SMOKE_RC == 3 )); then
  if [[ "$ALLOW_UNVERIFIED" == "1" ]]; then
    { echo; echo "======================== 未验证放行 ========================"
      echo "说明：环境缺能跑离线签名自检的 python（core/.venv / python3 / python），带前缀口令的签名 smoke 没跑。"
      echo "      这次发布只验证了 /share/health，前缀契约未验收 —— 是 --allow-unverified-smoke / ALLOW_UNVERIFIED_SMOKE=1 显式放行的。"
      echo "=========================================================="; } >&2
  else
    echo "发布完成，但环境缺能跑签名自检的 python，带前缀签名 smoke 没跑：这次发布按未验收处理（退出码 3）" >&2
    echo "  要放过这一次：加 --allow-unverified-smoke（或 ALLOW_UNVERIFIED_SMOKE=1）重跑；更稳的是先把 core/.venv 装好再发" >&2
    exit 3
  fi
elif (( SMOKE_RC != 0 )); then
  echo "发布完成，但带前缀签名 smoke 没通过（退出码 ${SMOKE_RC}）：这次发布按未验收处理" >&2
  exit "$SMOKE_RC"
fi
echo "familiar-share 已上线：${URL}（build ${SHA}）"
