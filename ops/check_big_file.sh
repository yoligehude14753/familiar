#!/bin/bash
# 干什么：测大文件经公网入口上传（POST /v1/files）、下载（GET /v1/files/{id}，含 Range 续传）的速度和成功率；跑完删掉测试文件和测试设备。
# 怎么跑：bash ops/check_big_file.sh（本机要能到主核局域网拿令牌 HA_LAN_URL；入口取 HA_PUBLIC_URLS；SIZE_MB 改大小，ROUNDS 改次数；默认绕开本机 VPN 走 en0）
# 需要：curl、python3、ops/secrets/ha_group.env、ssh 主核（HA_ADMIN_HOST，默认 HA_SERVERS 第一台）
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/ha_env.sh"
ADMIN="${HA_ADMIN_HOST:-${HA_FIRST_HOST:?组配置里没有 HA_SERVERS}}"
SIZE_MB="${SIZE_MB:-50}"
ROUNDS="${ROUNDS:-2}"
LAN="${LAN:-${HA_LAN_URL:?组配置里没有 HA_LAN_URL}}"
IFACE="${IFACE:-en0}"
# 每个入口「host:port:钉的 IP|地址」；Cloudflare 域名钉 CF 任播地址、中转机域名钉 HA_EDGE_HOST（本机 fake-ip 代理时绕开），其他按 DNS
if [[ -z "${PATHS:-}" ]]; then
  PATHS=""
  for u in ${HA_PUBLIC_URLS:?组配置里没有 HA_PUBLIC_URLS}; do
    hp="${u#https://}"; hp="${hp%%/*}"; h="${hp%%:*}"; [[ "$hp" == *:* ]] && port="${hp##*:}" || port=443
    ip=""; [[ "$h" == "${HA_CF_HOSTNAME}" ]] && ip="${HA_CF_EDGE_IP:-162.159.152.4}"; [[ "$h" == "${HA_EDGE_SITE}" ]] && ip="${HA_EDGE_HOST}"
    [[ -n "$ip" ]] || ip="$(dig +short "$h" | tail -1)"
    PATHS+=" ${h}:${port}:${ip}|${u}"
  done
fi
NODE="probe-bigfile-$(date +%s)"
F="$(mktemp -t pambig)"; trap 'rm -f "$F" "$F.dl"' EXIT
head -c $((SIZE_MB * 1024 * 1024)) /dev/urandom > "$F"
SUM="$(shasum -a 256 "$F" | cut -d' ' -f1)"
TOK="$(curl -s -m 10 -X POST -H 'content-type: application/json' -d "{\"node_id\":\"$NODE\",\"platform\":\"web\"}" "$LAN/v1/auth/login" | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')"
IDS=()
for p in $PATHS; do
  R="${p%%|*}"; U="${p#*|}"
  for i in $(seq "$ROUNDS"); do
    out="$(curl -s --interface "$IFACE" --resolve "$R" -m 600 -H "Authorization: Bearer $TOK" -F "file=@$F;filename=big.bin" -w '\n%{http_code} %{speed_upload} %{time_total}' "$U/v1/files" || true)"
    code="$(tail -1 <<<"$out" | cut -d' ' -f1)"; up="$(tail -1 <<<"$out" | awk '{printf "%.1f MB/s %.0fs", $2/1048576, $3}')"
    id="$(head -1 <<<"$out" | python3 -c 'import sys,json
try: print(json.load(sys.stdin)["files"][0]["file_id"])
except Exception: print("")' )"
    echo "$U 上传 ${SIZE_MB}MB #$i → $code $up"
    [[ -n "$id" ]] || continue
    IDS+=("$id")
    d="$(curl -s --interface "$IFACE" --resolve "$R" -m 600 -H "Authorization: Bearer $TOK" -o "$F.dl" -w '%{http_code} %{speed_download} %{time_total}' "$U/v1/files/$id" || true)"
    ok=$([[ "$(shasum -a 256 "$F.dl" | cut -d' ' -f1)" == "$SUM" ]] && echo 一致 || echo 不一致)
    echo "$U 下载 #$i → $(awk '{printf "%s %.1f MB/s %.0fs", $1, $2/1048576, $3}' <<<"$d") 校验$ok"
    half=$((SIZE_MB * 1024 * 1024 / 2))
    c="$(curl -s --interface "$IFACE" --resolve "$R" -m 60 -H "Authorization: Bearer $TOK" -H "Range: bytes=$half-" -o /dev/null -w '%{http_code} %{size_download}' "$U/v1/files/$id" || true)"
    echo "$U 续传（Range 后半段）→ $c"
  done
done
ssh "${ADMIN}" "python3 - <<'PY'
import sqlite3, pathlib
ids = $(python3 -c 'import json,sys;print(json.dumps(sys.argv[1:]))' "${IDS[@]:-}")
for f in pathlib.Path.home().joinpath('.pam/workspace/uploads').rglob('*'):
    if f.is_file() and any(f.name.startswith(i + '-') for i in ids if i): f.unlink()
c = sqlite3.connect(str(pathlib.Path.home() / '.pam/pam.db'))
for i in ids:
    if i: c.execute('DELETE FROM uploads WHERE file_id=?', (i,))
for q in ('DELETE FROM auth_tokens WHERE node_id=?', 'DELETE FROM devices WHERE node_id=?', 'DELETE FROM nodes WHERE node_id=?'):
    c.execute(q, ('$NODE',))
c.commit()
PY"
echo "已清理 ${#IDS[@]} 个测试文件和测试设备 $NODE"
