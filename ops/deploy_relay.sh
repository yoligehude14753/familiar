#!/bin/bash
# 干什么：发布 Noise 中继（relay/worker.js，Worker familiar-relay），按组配置 HA_RELAY_URL 的主机名挂 CF 自定义域名；发完探 /。
#         wrangler.jsonc 不写账号和域名，官方和自建都走这个脚本（共享通道对应 ops/deploy_share_relay.sh）。
# 怎么跑：bash ops/deploy_relay.sh（--dry-run 只打包检查不上传）。验收：RELAY=<地址> RELAY_SECRET=<密钥> bash relay/e2e_local.sh
# 需要：ops/secrets/ha_group.env 里的 HA_RELAY_URL（PAM_HA_GROUP 可改路径；也可直接 HA_RELAY_URL=https://… 在命令行给）；wrangler 已登录，或设 CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN。
# /join 口令：线上已有的 PLATFORM_TOKEN 密钥一律不覆盖；只有线上没有这个密钥、且显式给了 --set-platform-token 时，才把构建配置文件（ops/secrets/familiar.env，FAMILIAR_ENV_FILE 可指定）的 PAM_RELAY_JOIN_TOKEN 写成它。
#   发布默认带 --var ALLOW_DEFAULT_JOIN_TOKEN:1：中继除 PLATFORM_TOKEN 外一直接受历史兼容口令（配置表 PAM_RELAY_JOIN_TOKEN 的默认值，旧客户端一直带它），没设 PLATFORM_TOKEN 也不会 503。
#   自建且不想放行兼容口令：ALLOW_DEFAULT_JOIN_TOKEN=0 bash ops/deploy_relay.sh（此时必须自己设 PLATFORM_TOKEN）。
# 首次部署后要自己设 RELAY_SECRET（脚本不替你设；openssl rand -hex 32，ops/relay_token.sh 用同一份）：cd relay && npx wrangler@4 secret put RELAY_SECRET
# 已有的官方部署：自定义域名在 CF 上已挂着，--domain 指向同一个主机名是幂等的；DO 迁移 tag 不变，不会清数据。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
GROUP="${PAM_HA_GROUP:-$ROOT/ops/secrets/ha_group.env}"
[[ -z "${HA_RELAY_URL:-}" && -f "$GROUP" ]] && source "$GROUP"
URL="${HA_RELAY_URL:-}"; URL="${URL%% *}"; URL="${URL%/}"
[[ "$URL" == https://* ]] || { echo "HA_RELAY_URL 没配或不是 https（${GROUP}）" >&2; exit 1; }
HOST="${URL#https://}"; HOST="${HOST%%/*}"
[[ "$HOST" == *.workers.dev ]] && { echo "不用 *.workers.dev（国内基本不通），请配自定义域名" >&2; exit 1; }
# shellcheck source=lib/build_env.sh
source "$ROOT/ops/lib/build_env.sh"
DRY=0; SET_TOKEN=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --set-platform-token) SET_TOKEN=1 ;;
    *) echo "不认识的参数：${a}（可用 --dry-run / --set-platform-token）" >&2; exit 2 ;;
  esac
done
ALLOW="${ALLOW_DEFAULT_JOIN_TOKEN:-1}"
[[ "$ALLOW" == 0 || "$ALLOW" == 1 ]] || { echo "ALLOW_DEFAULT_JOIN_TOKEN 只能是 0 或 1" >&2; exit 2; }
cd "$ROOT/relay"
DEPLOY=(npx --yes wrangler@4 deploy --domain "$HOST")
[[ "$ALLOW" == 1 ]] && DEPLOY+=(--var ALLOW_DEFAULT_JOIN_TOKEN:1)
# CORS 白名单（relay/worker.js allowedOrigin）：没配时只认壳内页 app://familiar 与回环调试页；
# Web 控制台在浏览器里调用 /join，部署时通过 ALLOWED_ORIGINS 显式指定其来源。
# 自建部署按自己的站点域名给，逗号分隔；不在白名单的源一个 ACAO 都不回（原生 Core / 命令行不受影响）。
[[ -n "${ALLOWED_ORIGINS:-}" ]] && DEPLOY+=(--var "ALLOWED_ORIGINS:${ALLOWED_ORIGINS}")
# 浏览器误扫 /h/<id> 的引导页要显示下载入口：站点地址只从构建配置表取（不写死官方域名）
SITE="$(familiar_build_get PAM_SITE_URL 2>/dev/null || true)"
[[ -n "$SITE" ]] && DEPLOY+=(--var "SITE_URL:${SITE%/}")
# 同时把引导页的深链协议传下去：治理版的地址 scheme 是 familiar-gov，页面拼出的深链必须和这个部署一致，
# 否则手机上点「在 Familiar 中打开」打不开。值是空的、或就是默认的 familiar 时不传（Worker 内置默认 familiar）。
SCHEME="$(familiar_build_get PAM_URL_SCHEME 2>/dev/null||true)"
[[ -n "$SCHEME" && "$SCHEME" != familiar ]] && DEPLOY+=(--var "JOIN_SCHEME:$SCHEME")
if [[ "$DRY" == 1 ]]; then
  "${DEPLOY[@]}" --dry-run
  echo "（--dry-run：ALLOW_DEFAULT_JOIN_TOKEN=${ALLOW}；JOIN_SCHEME=${SCHEME:-familiar（默认）}；线上已有的 PLATFORM_TOKEN 不会被覆盖）"
  exit 0
fi
if [[ "$SET_TOKEN" == 1 ]]; then
  if npx --yes wrangler@4 secret list --format json | grep -q '"name": *"PLATFORM_TOKEN"'; then
    echo "线上已有 PLATFORM_TOKEN，保持不动"
  else
    familiar_build_get PAM_RELAY_JOIN_TOKEN | tr -d '\n' | npx --yes wrangler@4 secret put PLATFORM_TOKEN >/dev/null && echo "PLATFORM_TOKEN 已设（来自构建配置文件的 PAM_RELAY_JOIN_TOKEN，值不打印）"
  fi
fi
"${DEPLOY[@]}"
for i in $(seq 30); do
  if curl -fsS -m 5 "$URL/" 2>/dev/null | grep -q "familiar relay"; then echo "familiar-relay 已上线：$URL"; exit 0; fi
  sleep 2
done
echo "发布完成但 $URL/ 60 秒内没通（新域名证书可能还在签发），稍后再探" >&2
exit 1
