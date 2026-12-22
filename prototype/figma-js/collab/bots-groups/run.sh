#!/bin/bash
# 把 lib.js 和 fN.js 拼起来写进 Figma，再截一张图到 /tmp/bg-<名>.png。
# 用法：./run.sh f1 [f2 ...]   需要：~/Documents/channel-hub/prototype/figma/figma-mcp.mjs 和 ~/.claude.json 的 figma 授权
cd "$(dirname "$0")"
MCP=~/Documents/channel-hub/prototype/figma/figma-mcp.mjs
for f in "$@"; do
  cat lib.js "$f.js" > /tmp/bg-$f.js
  echo "{\"codeFile\":\"/tmp/bg-$f.js\",\"description\":\"8b Bot 与群聊：$f\"}" > /tmp/bg-$f.json
  node "$MCP" use_figma /tmp/bg-$f.json | tail -c 1500; echo
done
