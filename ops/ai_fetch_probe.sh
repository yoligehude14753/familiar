#!/usr/bin/env bash
# 干什么：外部视角实测——只给一个外部联网 AI 文档链接，看它能不能把给 AI 助手看的安装文档读全。
#         默认用 Codex CLI 的联网工具（--search；沙箱 read-only，它跑不了 curl，只能走 OpenAI 那边的网页工具），
#         要它原样回报文档第一行、最后一个二级标题、最后一行，和仓库 site/public/download/ 里的比：三项都对才算读全。
# 怎么跑：ops/ai_fetch_probe.sh                      四份 ai-*.md 都试
#         ops/ai_fetch_probe.sh ai-server.md          只试一份
#         BASE=<站点地址> CODEX=~/.local/bin/codex 可改（BASE 默认取配置表 PAM_SITE_URL）
# 需要：codex 已登录；站点已部署（发版后跑）。退出码 = 没读全的份数。
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "${ROOT}/ops/lib/build_env.sh"   # 站点地址 = 配置表变量 PAM_SITE_URL（构建配置文件 ops/secrets/familiar.env，没写 = 官方默认）
BASE="${BASE:-$(familiar_build_get PAM_SITE_URL)}"; CODEX="${CODEX:-codex}"
command -v "$CODEX" >/dev/null || { echo "没有 codex（设 CODEX=路径）"; exit 2; }
DOCS=("$@"); [ ${#DOCS[@]} -gt 0 ] || DOCS=(ai-server.md ai-server.en.md ai-join.md ai-join.en.md)
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
FAILS=0
for d in "${DOCS[@]}"; do
  f="$ROOT/site/public/download/$d"; url="$BASE/download/$d"
  [ -f "$f" ] || { echo "FAIL $d  仓库里没有"; FAILS=$((FAILS+1)); continue; }
  first=$(grep -m1 . "$f"); last_h=$(grep '^## ' "$f" | tail -1); last=$(grep . "$f" | tail -1)
  prompt="Use only your web browsing tool to open this exact URL and read the whole document: $url
Do not run shell commands. Then reply with exactly three lines and nothing else, copying text verbatim from the document:
FIRST: <the first non-empty line>
LASTH2: <the last line that starts with '## '>
LAST: <the last non-empty line>
If you cannot open the URL, reply with one line: UNREACHABLE: <what happened>"
  "$CODEX" --search exec --skip-git-repo-check -s read-only -C "$TMP" -o "$TMP/$d.out" "$prompt" > "$TMP/$d.log" 2>&1 || true
  out=$(cat "$TMP/$d.out" 2>/dev/null || true)
  g_first=$(sed -n 's/^FIRST: //p' <<<"$out" | head -1); g_h=$(sed -n 's/^LASTH2: //p' <<<"$out" | head -1); g_last=$(sed -n 's/^LAST: //p' <<<"$out" | head -1)
  norm() { tr -d '`*' <<<"$1" | sed 's/[[:space:]]*$//'; }
  bad=""
  [ "$(norm "$g_first")" = "$(norm "$first")" ] || bad="$bad 第一行"
  [ "$(norm "$g_h")" = "$(norm "$last_h")" ] || bad="$bad 最后的二级标题"
  [ "$(norm "$g_last")" = "$(norm "$last")" ] || bad="$bad 最后一行"
  if [ -z "$bad" ]; then echo "OK   $url  外部 AI 读全了（首行、末节、末行都对）"
  else echo "FAIL $url  对不上：$bad"; echo "     它的回答：$(head -c 400 <<<"$out" | tr '\n' ' ')"; FAILS=$((FAILS+1)); fi
done
echo "外部 AI 读文档：${#DOCS[@]} 份，没读全 $FAILS"
exit $FAILS
