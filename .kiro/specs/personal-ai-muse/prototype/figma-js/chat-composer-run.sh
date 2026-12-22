#!/bin/sh
# 干什么：执行 chat-composer 的 use_figma 脚本；返回值写 out/chat-composer-result.json，截图链接写 out/chat-composer-shots.txt；没写出结果就重跑（默认最多 3 次）；默认用 figma-direct.py 直连 figma MCP，FIGMA_RUNNER=codex 才走 codex exec
# 怎么跑：sh chat-composer-run.sh（可加 CODEX_MODEL=<模型> 换模型，429 限流时用；先拼 lib.js + chat-composer.js 到 out/chat-composer.js）。SHOTS="关键词|…" 改截图范围（默认 空 ·|附件上传中|命令菜单|停止键|用户气泡里的图片|照片 / 文件，SHOT_LANG=中文 只截中文），图在 /tmp/pam-figma-shots/<名>/
# 需要：python3；默认直连读 ~/.claude.json 的 mcpServers.figma（或 FIGMA_MCP_URL / FIGMA_MCP_AUTH）；FIGMA_RUNNER=codex 时：codex CLI 已登录 figma MCP；Cockpit Tools 监听 127.0.0.1:58017（没起会自动 open -a "Cockpit Tools" 并等待）；运行日志在 $LOG_DIR，不进仓库
cd "$(dirname "$0")" || exit 1
N=chat-composer
FILE_KEY=${FILE_KEY:-UmuhRkGShhFgNfXJaKD1ag}
MCP_TIMEOUT=${MCP_TIMEOUT:-120}
RETRY=${RETRY:-3}
CODEX_MODEL=${CODEX_MODEL:-}  # 空=用 codex 默认模型
LOG_DIR=${LOG_DIR:-/tmp/pam-chat-composer}
SKILL=/Users/yoligehude/.codex/.tmp/plugins/plugins/figma/skills/figma-use/SKILL.md
DIR=$PWD
mkdir -p out "$LOG_DIR"
if [ "${FIGMA_RUNNER:-direct}" = codex ] && ! nc -z 127.0.0.1 58017 2>/dev/null; then
  open -a "Cockpit Tools"
  for i in $(seq 1 60); do nc -z 127.0.0.1 58017 2>/dev/null && break; sleep 2; done
fi
prompt() {
  cat <<EOF
# 任务：personal-ai-muse 原型 · chat-composer（输入框）· 执行 use_figma 脚本 ${N}
figma MCP 已登录（工具可能延迟加载：先搜索 figma 工具 use_figma、get_screenshot）。调用 use_figma 前先 cat 读一次 ${SKILL}，skillNames 填 figma-use。文件 fileKey \`${FILE_KEY}\`。
这是工作流里的一个单步，只做下面几件事：不要检索或写入记忆，不要更新台账或任何文档，不要读取或参考 /Applications 下的任何安装包。
1. 用 use_figma（fileKey 如上）执行 \`${DIR}/out/${N}.js\` 的全文（先 cat 读出），原样传入，不增删字符。
2. 执行成功：把返回值（JSON）原样写入 \`${DIR}/out/${N}-result.json\`。
3. 执行报错：只做最小修复，同样的修改写回 \`${DIR}/${N}.js\`（不要改别的文件），再运行 \`sh ${DIR}/build.sh ${N}\` 重新拼接后重跑整段；脚本幂等，可以重跑；最多重试 3 次。
4. 成功后对返回值 frames 里名字含“中文”且含“空 ·”“附件上传中”“命令菜单”“停止键”“用户气泡里的图片”“照片 / 文件”的 frame 各 get_screenshot 一次（Android 和桌面都要），把每张图的 frame 名和返回的图片链接逐行写入 \`${DIR}/out/${N}-shots.txt\`（格式：名字<TAB>链接），不下载图片。发现文字被裁切、元素互相重叠、超出所在 frame、文字没居左，只在最终输出里逐条写明 frame 名和现象，不要改脚本。
最终输出（简短中文）：成功或失败；首个真实错误原文（如有）；改了哪些行；截图里看到的问题。不要输出任何 token 或密钥。
EOF
}
if [ "${FIGMA_RUNNER:-direct}" != codex ]; then sh build.sh "$N" >/dev/null && exec python3 figma-direct.py "$N" "out/$N.js" "${SHOTS-空 ·|附件上传中|命令菜单|停止键|用户气泡里的图片|照片 / 文件}"; fi
i=1
while [ $i -le "$RETRY" ]; do
  sh build.sh "$N" >/dev/null
  rm -f "out/$N-result.json"
  prompt | codex exec ${CODEX_MODEL:+-m "$CODEX_MODEL"} -C "$DIR" -s workspace-write -c mcp_servers.figma.startup_timeout_sec="$MCP_TIMEOUT" -o "$DIR/out/$N-last.txt" - > "$LOG_DIR/$N-run-$i.log" 2>&1
  [ -s "out/$N-result.json" ] && { echo "ok $N (attempt $i)"; exit 0; }
  echo "[chat-composer-run] 第 $i 次没有写出结果，见 $LOG_DIR/$N-run-$i.log" >&2
  i=$((i+1)); [ $i -le "$RETRY" ] && sleep 30
done
exit 1
