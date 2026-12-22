#!/bin/sh
# 干什么：执行 chat-messages 的 use_figma 脚本；use_figma 返回的 JSON 写到 out/<名>-result.json（codex 原始最后一条消息在 out/<名>-last.txt）；默认用 figma-direct.py 直连 figma MCP，FIGMA_RUNNER=codex 才走 codex exec
# 怎么跑：sh chat-messages-run.sh <名>。*-probe 只读、原样执行；其他名字先拼 lib.js + chat-messages-lib.js + chat-messages-content.js + <名>.js 到 out/<名>.js 再执行。SHOTS="关键词|…" 改截图范围（默认 中文，SHOT_LANG=中文 只截中文），图在 /tmp/pam-figma-shots/<名>/
# 需要：python3；默认直连读 ~/.claude.json 的 mcpServers.figma（或 FIGMA_MCP_URL / FIGMA_MCP_AUTH）；FIGMA_RUNNER=codex 时：codex CLI 已登录 figma MCP；Cockpit Tools 监听 127.0.0.1:58017（没起就 open -a "Cockpit Tools" 并等待）；python3
set -e
cd "$(dirname "$0")"
N=$1
FILE_KEY=${FILE_KEY:-UmuhRkGShhFgNfXJaKD1ag}
MCP_TIMEOUT=${MCP_TIMEOUT:-120}
DIR=$PWD
mkdir -p out
if [ "${FIGMA_RUNNER:-direct}" = codex ] && ! nc -z 127.0.0.1 58017 2>/dev/null; then
  open -a "Cockpit Tools"
  for i in $(seq 1 60); do nc -z 127.0.0.1 58017 2>/dev/null && break; sleep 2; done
fi
case ${N} in
  *probe|msg-delete) SRC=${DIR}/${N}.js ;;  # msg-delete 是独立脚本，不拼 lib
  *) cat lib.js chat-messages-lib.js chat-messages-content.js "${N}.js" > "out/${N}.js"; SRC=${DIR}/out/${N}.js ;;
esac
if [ "${FIGMA_RUNNER:-direct}" != codex ]; then exec python3 figma-direct.py "$N" "$SRC" "${SHOTS-中文}"; fi
CHARS=$(wc -m < "${SRC}" | tr -d ' ')
rm -f "out/${N}-raw.txt"
cat > "out/${N}-prompt.md" <<EOF
# 任务：personal-ai-muse 原型 · chat-messages（聊天消息渲染）· 执行 use_figma 脚本 ${N}
这是工作流里的一个单步，只做下面这些：不要检索或写入记忆，不要更新台账或任何文档，不要修改任何文件，不要读取或参考 /Applications/Muse.app。
figma MCP 已登录。在 exec 工具里通过 tools.* 依次调用：
1. const src = await tools.exec_command({cmd: "cat '${SRC}'", max_output_tokens: 100000}); 文件共 ${CHARS} 个字符，src.output 应与之相当，不能被截断。
2. const s = await tools.mcp__figma__create_session({fileKey: "${FILE_KEY}", description: "chat-messages 原型 ${N}"}); 从返回里取 sessionId。
3. const r = await tools.mcp__figma__use_figma({fileKey: "${FILE_KEY}", sessionId, description: "chat-messages 原型 ${N}", skillNames: "resource:figma-use", code: src.output}); code 必须是文件原文，不增删字符。
4. const text = (r.content || []).filter(c => c.type === "text").map(c => c.text).join("\\n"); 再用 tools.exec_command 原样写进结果文件：await tools.exec_command({cmd: "cat > '${DIR}/out/${N}-raw.txt' <<'AL_EOF'\\n" + text + "\\nAL_EOF\\n"}); 写完最终回答只输出 DONE 和 text 的长度。写文件失败时，才把 text 原样作为最终回答输出。
出错（含 Transport 错误）：同样的调用最多再试 2 次，每次间隔 20 秒；仍失败就把原始错误文字作为最终回答。不要修改脚本。不要输出任何 token 或密钥。
EOF
codex exec -C "${DIR}" -s workspace-write -c mcp_servers.figma.startup_timeout_sec="${MCP_TIMEOUT}" -o "${DIR}/out/${N}-last.txt" - < "out/${N}-prompt.md"
python3 - "${DIR}/out/${N}-last.txt" "${DIR}/out/${N}-result.json" <<'PY'
import json, sys
import os
raw = sys.argv[1].replace("-last.txt", "-raw.txt")
s = open(raw if os.path.exists(raw) else sys.argv[1], encoding="utf-8").read()
a, b = s.find("{"), s.rfind("}")
try:
    d = json.loads(s[a:b + 1])
except Exception:
    print("NO-JSON:", s[:800]); sys.exit(1)
json.dump(d, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("OK", sys.argv[2])
PY
