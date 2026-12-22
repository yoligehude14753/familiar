#!/bin/sh
# 干什么：用 codex 的 figma MCP 执行权限页 settings-permissions 的 use_figma 脚本；mac / android 拼 ../lib.js + perm-common.js + perm-screens.js + perm-place.js + perm-<变体>.js，probe 单独跑 probe.js；结果写 out/<变体>-result.json
# 怎么跑：sh run.sh mac | android | probe（RETRY 默认 3，失败间隔 30 秒；可加 CODEX_MODEL=<模型> 换模型）；CHECK=1 只拼接并用 node 做语法检查，不调 Figma
# 需要：codex CLI 已登录 figma MCP；Cockpit Tools 监听 127.0.0.1:58017（没起就 open -a "Cockpit Tools" 并等待）；python3、node
set -u
cd "$(dirname "$0")"
V=${1:-mac}; RETRY=${RETRY:-3}
FILE_KEY=${FILE_KEY:-UmuhRkGShhFgNfXJaKD1ag}
MCP_TIMEOUT=${MCP_TIMEOUT:-120}
CODEX_MODEL=${CODEX_MODEL:-}  # 空=用 codex 默认模型；429 限流时可换
DIR=$PWD
mkdir -p out
if [ "$V" = probe ]; then cp probe.js "out/${V}.js"; else cat ../lib.js perm-common.js perm-screens.js perm-place.js "perm-${V}.js" > "out/${V}.js"; fi
SRC=${DIR}/out/${V}.js
if [ "${CHECK:-0}" = 1 ]; then
  { echo "(async () => {"; cat "$SRC"; echo "})"; } > "out/${V}-check.js" && node --check "out/${V}-check.js" && echo "语法 OK"; exit $?
fi
if ! nc -z 127.0.0.1 58017 2>/dev/null; then
  open -a "Cockpit Tools"
  for i in $(seq 1 60); do nc -z 127.0.0.1 58017 2>/dev/null && break; sleep 2; done
fi
CHARS=$(wc -m < "${SRC}" | tr -d ' ')
cat > "out/${V}-prompt.md" <<EOF
# 任务：personal-ai-muse 原型 · settings-permissions（权限）· 执行 use_figma 脚本 ${V}
这是工作流里的一个单步，只做下面这些：不要检索或写入记忆，不要更新台账或任何文档，不要修改任何文件，不要读取或参考 /Applications/Muse.app。
figma MCP 已登录。在 exec 工具里通过 tools.* 依次调用：
1. const src = await tools.exec_command({cmd: "cat '${SRC}'", max_output_tokens: 100000}); 文件共 ${CHARS} 个字符，src.output 应与之相当，不能被截断。
2. const s = await tools.mcp__figma__create_session({fileKey: "${FILE_KEY}", description: "settings-permissions 原型 ${V}"}); 从返回里取 sessionId。
3. const r = await tools.mcp__figma__use_figma({fileKey: "${FILE_KEY}", sessionId, description: "settings-permissions 原型 ${V}", skillNames: "resource:figma-use", code: src.output}); code 必须是文件原文，不增删字符。
4. const text = (r.content || []).filter(c => c.type === "text").map(c => c.text).join("\\n"); 再用 tools.exec_command 原样写进结果文件：await tools.exec_command({cmd: "cat > '${DIR}/out/${V}-raw.txt' <<'AL_EOF'\\n" + text + "\\nAL_EOF\\n"}); 写完最终回答只输出 DONE 和 text 的长度。写文件失败时，才把 text 原样作为最终回答输出。
出错（含 Transport 错误）：同样的调用最多再试 2 次，每次间隔 20 秒；仍失败就把原始错误文字作为最终回答。不要修改脚本。不要输出任何 token 或密钥。
EOF
i=1
while [ "$i" -le "$RETRY" ]; do
  rm -f "out/${V}-raw.txt" "out/${V}-last.txt"
  codex exec ${CODEX_MODEL:+-m "${CODEX_MODEL}"} -C "${DIR}" -s workspace-write -c mcp_servers.figma.startup_timeout_sec="${MCP_TIMEOUT}" -o "${DIR}/out/${V}-last.txt" - < "out/${V}-prompt.md" > "/tmp/pam-figma-settings-permissions-${V}-${i}.log" 2>&1
  if python3 - "${DIR}/out/${V}-last.txt" "${DIR}/out/${V}-result.json" <<'PY'
import json, os, sys
last = sys.argv[1]; raw = last.replace("-last.txt", "-raw.txt")
src = raw if os.path.exists(raw) else last
s = open(src, encoding="utf-8").read() if os.path.exists(src) else ""
a, b = s.find("{"), s.rfind("}")
try:
    d = json.loads(s[a:b + 1])
except Exception:
    print("NO-JSON:", s[:800]); sys.exit(1)
json.dump(d, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("OK", sys.argv[2])
PY
  then exit 0; fi
  echo "[run] 第 $i 次没拿到结果，日志 /tmp/pam-figma-settings-permissions-${V}-${i}.log"; i=$((i+1)); [ "$i" -le "$RETRY" ] && sleep 30
done
exit 1
