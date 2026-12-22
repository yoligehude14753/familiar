#!/bin/sh
# 干什么：soul-avatar 形象与动作原型（out/soul-avatar-geom-<批>.js 缺失时先跑 soul-avatar-gen.ts）；不经 codex 模型，转给 figma-proto.py 直接调 figma MCP（注入统一图标集、写 out/<名>-result.json，带 shots 截图存 out/<名>--NN.png）
# 怎么跑：sh soul-avatar-run.sh <脚本>@<批> [shots]（如 soul-avatar-moods@moods-a、soul-avatar-pages-b@pages-b；soul-avatar-probe 只读）
# 需要：python3、node 18+；codex CLI 已登录 figma MCP（figma-call.mjs 经 codex app-server 调工具）
cd "$(dirname "$0")" || exit 1
exec python3 figma-proto.py "$1" $2
