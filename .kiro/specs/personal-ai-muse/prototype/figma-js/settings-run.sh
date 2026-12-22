#!/bin/sh
# 干什么：用 codex 的 figma MCP 执行设置页 use_figma 脚本（settings-*.js），返回 JSON 写 out/<名>-result.json；带 shots 时对返回的 frames 逐个 get_screenshot，下载成 out/<名>--<序号>.png
# 怎么跑：sh settings-run.sh settings-probe（只读）；sh settings-run.sh settings-android-r [shots]（拼 lib.js + settings-icons.js + settings-common.js + <名>.js）；SKIP_DRAW=1 只截图
# 需要：codex CLI 已登录 figma MCP；Cockpit Tools 监听 127.0.0.1:58017（没起就 open -a "Cockpit Tools" 并等待）；python3、curl
cd "$(dirname "$0")" || exit 1
N=$1; SHOTS=$2
FILE_KEY=${FILE_KEY:-UmuhRkGShhFgNfXJaKD1ag}
MCP_TIMEOUT=${MCP_TIMEOUT:-120}
RETRY=${RETRY:-2}
WAIT=${WAIT:-90}   # 重试间隔秒；codex 上游 429 时调大
LOG_DIR=${LOG_DIR:-/tmp/pam-settings-figma}
DIR=$PWD
mkdir -p out "$LOG_DIR"
if ! nc -z 127.0.0.1 58017 2>/dev/null; then
  open -a "Cockpit Tools"
  for i in $(seq 1 60); do nc -z 127.0.0.1 58017 2>/dev/null && break; sleep 2; done
fi
case $N in
  *probe) SRC=$DIR/$N.js ;;
  *) cat lib.js settings-icons.js settings-common.js "$N.js" > "out/$N.js"; SRC=$DIR/out/$N.js ;;
esac
CHARS=$(wc -m < "$SRC" | tr -d ' ')
prompt() {
  cat <<EOF
# 任务：personal-ai-muse 原型 · 设置页 · 执行 use_figma 脚本 $N
这是工作流里的一个单步，只做下面这些：不要检索或写入记忆，不要更新台账或任何文档，不要修改除结果文件外的任何文件，不要读取或参考 /Applications 下的安装包。
figma MCP 已登录（工具可能延迟加载，先搜索 use_figma、get_screenshot）。fileKey \`$FILE_KEY\`。
1. 用 exec_command 执行 cat '$SRC' 读出全文（共 $CHARS 个字符，不能截断）。
2. mcp__figma__create_session（fileKey 如上）取 sessionId。
3. mcp__figma__use_figma（fileKey、sessionId、skillNames: "resource:figma-use"、code = 文件原文，不增删字符）。
4. 把返回的文本内容原样写入 \`$DIR/out/$N-raw.txt\`（用 heredoc，定界符 AL_EOF）。
出错（含 Transport 错误）：同样的调用最多再试 2 次，每次间隔 20 秒；仍失败就把原始错误文字写进 raw 文件并作为最终回答。不要修改脚本。最终回答只输出 DONE 或错误原文。不要输出任何 token 或密钥。
EOF
}
i=0; [ -n "$SKIP_DRAW" ] && i=99  # SKIP_DRAW=1：只截图，沿用已有 result.json
while [ $i -le "$RETRY" ]; do
  rm -f "out/$N-raw.txt" "out/$N-result.json"
  prompt | codex exec -C "$DIR" -s workspace-write -c mcp_servers.figma.startup_timeout_sec="$MCP_TIMEOUT" -o "$DIR/out/$N-last.txt" - > "$LOG_DIR/$N-run-$i.log" 2>&1
  python3 - "$DIR/out/$N-raw.txt" "$DIR/out/$N-last.txt" "$DIR/out/$N-result.json" <<'PY' && break
import json, sys, os
src = sys.argv[1] if os.path.exists(sys.argv[1]) else sys.argv[2]
s = open(src, encoding="utf-8").read()
a, b = s.find("{"), s.rfind("}")
try: d = json.loads(s[a:b + 1])
except Exception: print("NO-JSON:", s[:600]); sys.exit(1)
json.dump(d, open(sys.argv[3], "w", encoding="utf-8"), ensure_ascii=False, indent=1); print("OK", sys.argv[3])
PY
  i=$((i+1)); [ $i -le "$RETRY" ] && sleep "$WAIT"
done
[ -s "out/$N-result.json" ] || exit 1
# 截图：另起一次 codex，对 result.json 的 frames 逐个 get_screenshot，链接写 shots.txt，这里下载成 png
[ "$SHOTS" = shots ] || exit 0
IDS=$(python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(chr(10).join(k+chr(9)+v for k,v in d['frames'].items()))" "out/$N-result.json")
rm -f "out/$N-shots.txt"
cat > "out/$N-shots-prompt.md" <<EOF2
# 任务：personal-ai-muse 原型 · 设置页 · 给 $N 画好的 frame 截图
这是工作流里的一个单步：不要检索或写入记忆，不要修改任何文件（只写下面的 shots 文件），不要读取 /Applications 下的安装包。figma MCP 已登录（工具可能延迟加载，先搜索 get_screenshot）。fileKey \`$FILE_KEY\`。
下面每行是「名字<TAB>node id」。对每个 node id 调一次 mcp__figma__get_screenshot（fileKey 如上，nodeId 为该 id），把「名字<TAB>node id<TAB>返回的图片链接」逐行追加写入 \`$DIR/out/$N-shots.txt\`。失败的同样调用最多再试 2 次。不下载图片。最终回答只输出 DONE 和成功张数。
$IDS
EOF2
codex exec -C "$DIR" -s workspace-write -c mcp_servers.figma.startup_timeout_sec="$MCP_TIMEOUT" -o "$DIR/out/$N-shots-last.txt" - < "out/$N-shots-prompt.md" > "$LOG_DIR/$N-shots.log" 2>&1
if [ -s "out/$N-shots.txt" ]; then
  k=0; rm -f "out/$N-pngs.tsv" out/"$N"--*.png
  while IFS="$(printf '\t')" read -r name id url; do
    k=$((k+1)); [ -n "$url" ] && curl -sfL "$url" -o "out/$N--$(printf %02d $k).png" && echo "$N--$(printf %02d $k).png	$id	$name" >> "out/$N-pngs.tsv"
  done < "out/$N-shots.txt"
fi
