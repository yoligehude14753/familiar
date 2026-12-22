#!/bin/bash
# 把 lib.js 和 fN.js 拼起来写进 Figma「9 工作流」页。
# 用法：./run.sh f1 [f2 ...]   需要：~/Documents/channel-hub/prototype/figma/figma-mcp.mjs 和 ~/.claude.json 的 figma 授权
cd "$(dirname "$0")"
MCP=~/Documents/channel-hub/prototype/figma/figma-mcp.mjs
for f in "$@"; do
  cat lib.js "$f.js" > /tmp/wf-$f.js
  echo "{\"codeFile\":\"/tmp/wf-$f.js\",\"description\":\"9 工作流：$f\"}" > /tmp/wf-$f.json
  node "$MCP" use_figma /tmp/wf-$f.json | tail -c 1500; echo
done
