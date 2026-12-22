#!/bin/bash
# 干什么：给服务器组里每台云电脑开通「分发网络」= Core 出站长连接到中继（docs/cloud-pc-share-network.md）：
#   按 host_id 算中继令牌写到服务器 ~/.pam/secrets/relay.token（0600），[gateway] relay_url / relay_token_file 缺就补；已有且一致不动。
# 怎么跑：bash ops/share_net.sh [--check] [--remove] [--force] [--restart] [--host <node_id>]
#   默认开通；--check 只读检查；--remove 只撤掉本脚本加过的东西（记在服务器 ~/.pam/share_net.added）；
#   --force 已有的值和本脚本算的不一致时覆盖；--restart 改了配置后重启 pam-core（只对正在跑的 Core，停着的不启动）。
# 需要：ops/secrets/ha_group.env（HA_SERVERS、HA_RELAY_URL）、中继密钥 RELAY_SECRET_FILE（默认 ops/secrets/relay.secret）、openssl、ssh 别名
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
GROUP_ENV="${GROUP_ENV:-$ROOT/ops/secrets/ha_group.env}"
SECRET_FILE="${RELAY_SECRET_FILE:-$ROOT/ops/secrets/relay.secret}"
REMOTE_DATA="${PAM_DATA_DIR:-~/.pam}"         # 服务器上的 data_dir
REMOTE_PY="${PAM_REMOTE_PY:-~/personal-ai-muse/core/.venv/bin/python}"
MODE=apply FORCE=0 RESTART=0 ONLY=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) MODE=check ;; --remove) MODE=remove ;; --force) FORCE=1 ;; --restart) RESTART=1 ;;
    --host) ONLY="$2"; shift ;;
    *) echo "未知参数 $1" >&2; exit 2 ;;
  esac; shift
done
[[ -f "$GROUP_ENV" ]] || { echo "缺 ${GROUP_ENV}（示例见 docs/cloud-pc-share-network.md「配置」）" >&2; exit 2; }
# shellcheck disable=SC1090
source "$GROUP_ENV"
: "${HA_SERVERS:?ha_group.env 里要有 HA_SERVERS}"
RELAY="${HA_RELAY_URL:-}"; RELAY="${RELAY%/}"
[[ -n "$RELAY" ]] || { echo "HA_RELAY_URL 为空：这组不用中继，什么都不做" >&2; exit 0; }
[[ "$MODE" == remove || -s "$SECRET_FILE" ]] || { echo "缺中继密钥 ${SECRET_FILE}（自建中继见文档；用别人的中继向中继管理员要令牌，放到这个文件之外用 RELAY_TOKEN_<node_id>）" >&2; exit 2; }

# 服务器上执行的 Python：读 host_id、比对令牌摘要、补配置、记账。令牌经 stdin 传，不进命令行、不打印。
read -r -d '' REMOTE <<'PY' || true
import base64, hashlib, json, os, re, sys, tomllib
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey as K
from cryptography.hazmat.primitives import serialization as S
mode, relay, force = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
data = Path(os.path.expanduser(sys.argv[4]))
cfg, tok, added = data / "config.toml", data / "secrets" / "relay.token", data / "share_net.added"
out = {"ok": True, "changed": []}
def done(**kw):
    out.update(kw); print(json.dumps(out, ensure_ascii=False)); sys.exit(0)
key = data / "keys" / "noise.key"
if not key.is_file() or not cfg.is_file():
    done(ok=False, error=f"缺 {key} 或 {cfg}：先部署 Core 并启动过一次")
pub = K.from_private_bytes(key.read_bytes()).public_key().public_bytes(S.Encoding.Raw, S.PublicFormat.Raw)
out["host_id"] = base64.b32encode(hashlib.sha256(pub).digest()[:10]).decode().lower()
gw = tomllib.loads(cfg.read_text()).get("gateway", {})
out["relay_url"], out["relay_token_file"] = gw.get("relay_url", None), gw.get("relay_token_file", None)
cur = tok.read_text().strip() if tok.is_file() else ""
want = sys.stdin.read().strip()
out["token"] = "missing" if not cur else ("match" if cur == want else "differs")
book = json.loads(added.read_text()) if added.is_file() else []
if mode == "check":
    done(added=book)
text = cfg.read_text()
def set_key(text, k, v):
    line = f'{k} = "{v}"'
    pat = re.compile(rf'^{k}\s*=.*$', re.M)
    m = re.search(r'^\[gateway\]\s*$', text, re.M)
    if m is None:
        return text.rstrip("\n") + f"\n\n[gateway]\n{line}\n"
    nxt = re.search(r'^\[', text[m.end():], re.M)
    end = m.end() + (nxt.start() if nxt else len(text) - m.end())
    sec = text[m.end():end]
    sec = pat.sub(line, sec, 1) if pat.search(sec) else "\n" + line + sec
    return text[:m.end()] + sec + text[end:]
if mode == "remove":
    for item in reversed(book):
        if item["what"] == "token" and tok.is_file() and tok.read_text().strip() == want:
            tok.unlink(); out["changed"].append("删 relay.token")
        elif item["what"] == "cfg" and gw.get(item["key"]) == item["value"]:
            text = set_key(text, item["key"], item.get("old") or ""); out["changed"].append(f"还原 {item['key']}")
    if out["changed"]:
        tomllib.loads(text); cfg.write_text(text)
    added.unlink(missing_ok=True)
    done()
# apply
want_file = gw.get("relay_token_file") or (sys.argv[4].rstrip("/") + "/secrets/relay.token")
for k, v in (("relay_url", relay), ("relay_token_file", want_file)):
    have = gw.get(k) or ""
    if have == v:
        continue
    if have and not force:
        done(ok=False, error=f"[gateway] {k} 已是别的值（{have}），要覆盖加 --force")
    text = set_key(text, k, v); book.append({"what": "cfg", "key": k, "value": v, "old": have})
    out["changed"].append(f"{k} = {v}")
if os.path.expanduser(want_file) != str(tok):
    done(ok=False, error=f"relay_token_file 指向 {want_file}，本脚本只管 {tok}；请手工处理")
if out["token"] == "differs" and not force:
    done(ok=False, error="服务器上的 relay.token 和本机按 RELAY_SECRET 算的不一致（换过中继密钥？），要覆盖加 --force")
if out["token"] != "match":
    tok.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(tok.with_suffix(".tmp"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as w:
        w.write(want + "\n")
    tok.with_suffix(".tmp").replace(tok)
    if out["token"] == "missing":
        book.append({"what": "token"})
    out["changed"].append("写 relay.token")
if any(c.startswith("relay_") for c in out["changed"]):
    tomllib.loads(text); cfg.write_text(text)
if book:
    added.write_text(json.dumps(book, ensure_ascii=False))
done()
PY

PAYLOAD="$(printf '%s' "$REMOTE" | base64 | tr -d '\n')"
# remote <ssh 别名> <mode>：stdin = 令牌
remote() { ssh -o ConnectTimeout=40 "$1" "$REMOTE_PY -c \"import base64;exec(base64.b64decode('$PAYLOAD'))\" $2 '$RELAY' $FORCE '$REMOTE_DATA'" 2>&1; }

rc=0
for pair in $HA_SERVERS; do
  node="${pair%%:*}" host="${pair#*:}"
  [[ -n "$ONLY" && "$ONLY" != "$node" ]] && continue
  echo "== ${node}（ssh ${host}）"
  # 先只读拿 host_id，再按 host_id 在本机算令牌，经 stdin 送过去（不进命令行、不打印）
  hid_json=$(printf '' | remote "$host" check) || true
  hid=$(python3 -c 'import json,sys;print(json.loads(sys.argv[1]).get("host_id",""))' "$hid_json" 2>/dev/null || true)
  [[ -n "$hid" ]] || { echo "   连不上或读不到 host_id：$hid_json"; rc=1; continue; }
  tokvar="RELAY_TOKEN_${node//-/_}"
  if [[ -n "${!tokvar:-}" ]]; then token="${!tokvar}"
  elif [[ -s "$SECRET_FILE" ]]; then token=$(printf %s "$hid" | openssl dgst -sha256 -hmac "$(cat "$SECRET_FILE")" -hex | awk '{print $NF}')
  else token=""; fi
  res=$(printf '%s' "$token" | remote "$host" "$MODE") || true
  echo "   $res"
  ok=$(python3 -c 'import json,sys;d=json.loads(sys.argv[1]);print(int(d["ok"]), int(bool(d["changed"])))' "$res" 2>/dev/null || echo "0 0")
  [[ "${ok%% *}" == 1 ]] || { rc=1; continue; }
  active=$(ssh -o ConnectTimeout=40 "$host" 'systemctl --user is-active pam-core.service' 2>/dev/null || true)
  if [[ "${ok##* }" == 1 && "$RESTART" == 1 && "$active" == active ]]; then
    ssh "$host" 'systemctl --user restart pam-core.service' && echo "   已重启 pam-core"; sleep 8
  elif [[ "${ok##* }" == 1 && "$active" == active ]]; then
    echo "   配置变了，pam-core 重启后生效（加 --restart 或手动）"
  fi
  [[ "$MODE" == remove ]] && continue
  health=$(curl -s -m 15 "$RELAY/h/$hid/v1/health" || true)
  echo "   pam-core=$active  中继 $RELAY/h/$hid → ${health:-无应答}"
  # 主备组里只有对外服务的那台连中继；备核 host_id 相同、Core 停着时 host_offline 由主核那条连接决定，不算错
done
exit $rc
