#!/bin/sh
# 干什么：settings-structure 与 default-assistant 原型；不经 codex 模型，转给 figma-proto.py 直接调 figma MCP（注入统一图标集、写 out/<名>-result.json，带 shots 截图存 out/<名>--NN.png）
# 怎么跑：sh settings-structure-run.sh settings-structure|default-assistant [shots]
# 需要：python3、node 18+；codex CLI 已登录 figma MCP（figma-call.mjs 经 codex app-server 调工具）
cd "$(dirname "$0")" || exit 1
exec python3 figma-proto.py "${1:-settings-structure}" $2
