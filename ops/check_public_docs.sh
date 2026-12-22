#!/usr/bin/env bash
# 干什么：核对公开站点上给 AI 助手看的安装文档（/download/ai-server.md、ai-join.md 中英四份）和按钮文案（/_site/agent-prompt.js）
#         外部真能读到、而且是仓库里这一版：每个地址要 200、Content-Type 对（md 要 text/markdown; charset=utf-8），内容的 sha256 和仓库一致。
# 怎么跑：ops/check_public_docs.sh                    从本机核配置表 PAM_SITE_URL 指的站点
#         ops/check_public_docs.sh --via <ssh 主机>   从那台机器上 curl（例如国内网络的机器），比对仍以本机仓库为准
#         ops/check_public_docs.sh --base http://127.0.0.1:8799   核本地 wrangler dev（cd site && npx wrangler dev --port 8799）
#         发版：release_now.sh 的 site-deploy 之后自动跑；不一致只报 SITE_WARN，不拦发版。
# 输出：每个地址一行 OK / FAIL（状态码、Content-Type、哪里不对）；退出码 = FAIL 的个数。
# 网络慢（本机到 Cloudflare 偶尔握手十几秒）：每个地址最多试 3 次，单次 25 秒。
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "${ROOT}/ops/lib/build_env.sh"
BASE="$(familiar_build_get PAM_SITE_URL)"; BASE="${BASE%/}"; VIA=""  # 换成自己的站点：改构建配置文件 ops/secrets/familiar.env 里的 PAM_SITE_URL（配置表）
while [ $# -gt 0 ]; do
  case "$1" in
    --base) BASE="${2%/}"; shift 2 ;;
    --via) VIA="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "不认识的参数：$1" >&2; exit 64 ;;
  esac
done

FILES="download/ai-server.md download/ai-server.en.md download/ai-join.md download/ai-join.en.md _site/agent-prompt.js"
sha_local() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }

# 输出一行：状态码|Content-Type|sha256（--via 时在那台机器上算，正文不传回来）
fetch() {
  local url="$1" cmd
  cmd='u="$1"; t=$(mktemp); r=$(curl -sS -m 25 -o "$t" -w "%{http_code}|%{content_type}" "$u" 2>/dev/null || true)
       s=$( (sha256sum "$t" 2>/dev/null || shasum -a 256 "$t") | cut -d" " -f1); rm -f "$t"; printf "%s|%s\n" "$r" "$s"'
  if [ -n "$VIA" ]; then ssh -o ControlPath=none -o BatchMode=yes -o ConnectTimeout=15 "$VIA" "bash -c '$cmd' _ '$url'"
  else bash -c "$cmd" _ "$url"; fi
}

FAILS=0
echo "核对 ${BASE}（从 ${VIA:-本机} 访问）"
for f in $FILES; do
  local_file="$ROOT/site/public/$f"; url="$BASE/$f"
  [ -f "$local_file" ] || { echo "FAIL $url  仓库里没有 site/public/$f"; FAILS=$((FAILS+1)); continue; }
  want=$(sha_local "$local_file")
  case "$f" in *.md) want_ct="text/markdown; charset=utf-8" ;; *) want_ct="javascript" ;; esac
  line=""; code=""; ct=""; got=""
  for i in 1 2 3; do
    line=$(fetch "$url" 2>/dev/null || true)
    IFS="|" read -r code ct got <<<"$line"
    [ "$code" = 200 ] && [ "$got" = "$want" ] && break
    [ $i -lt 3 ] && sleep 3
  done
  why=""
  [ "$code" = 200 ] || why="状态码 ${code:-无响应}"
  [ -z "$why" ] && [ "$got" != "$want" ] && why="内容和仓库不一致（站点还是旧版或被改写）"
  [ -z "$why" ] && [[ "$ct" != *"$want_ct"* ]] && why="Content-Type 是 ${ct}，应为 ${want_ct}"
  if [ -z "$why" ]; then echo "OK   $url  200  $ct"
  else echo "FAIL $url  $why  [$code $ct]"; FAILS=$((FAILS+1)); fi
done
echo "公开文档核对：$(echo $FILES | wc -w | tr -d ' ') 个地址，失败 $FAILS"
exit $FAILS
