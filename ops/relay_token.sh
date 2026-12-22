#!/bin/bash
# 干什么：生成中继密钥（只第一次）并算出某台 Core 的中继令牌 = HMAC-SHA256(RELAY_SECRET, host_id)。
# 怎么跑：bash ops/relay_token.sh <host_id>  → 打印令牌；首次会生成 ops/secrets/relay.secret 并提示用 wrangler secret put 设到中继
# 需要：openssl；ops/secrets/ 不进 git
set -euo pipefail
HOST_ID="${1:?用法：bash ops/relay_token.sh <host_id>}"
DIR="${RELAY_SECRETS_DIR:-$HOME/Documents/personal-ai-muse/ops/secrets}"; mkdir -p "$DIR"; chmod 700 "$DIR"
SECRET_FILE="${RELAY_SECRET_FILE:-$DIR/relay.secret}"
if [[ ! -s "$SECRET_FILE" ]]; then
  openssl rand -hex 32 > "$SECRET_FILE"; chmod 600 "$SECRET_FILE"
  echo "已生成 ${SECRET_FILE}；设到中继：cd relay && npx wrangler secret put RELAY_SECRET < ${SECRET_FILE}" >&2
fi
printf %s "$HOST_ID" | openssl dgst -sha256 -hmac "$(cat "$SECRET_FILE")" -hex | awk '{print $NF}'
