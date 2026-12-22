#!/bin/sh
# 把内置浏览器最近一张截图存到 web/screenshots/<name>.jpg
# 用法：sh web/mock/shot.sh 01-login-dark   或   sh web/mock/shot.sh v2/01-chat（子目录自动建）
# 需要：截图落在 ~/.claude/projects/*/<session>/tool-results/mcp-Claude_Browser-blob-*.jpg；多会话并行时设 SHOT_SESSION=<session id>
#       （或 SHOT_SRC=<blob 路径>）只取本会话的，否则取全局最新一张，可能是别的会话截的（里面可能有聊天内容）
if [ -n "$SHOT_SRC" ]; then src=$SHOT_SRC
elif [ -n "$SHOT_SESSION" ]; then src=$(ls -t ~/.claude/projects/*/"$SHOT_SESSION"/tool-results/mcp-Claude_Browser-blob-*.jpg 2>/dev/null | head -1)
else src=$(ls -t ~/.claude/projects/*/*/tool-results/mcp-Claude_Browser-blob-*.jpg 2>/dev/null | head -1)
fi
[ -n "$src" ] && [ -f "$src" ] || { echo "没找到截图"; exit 1; }
mkdir -p "$(dirname "$(dirname "$0")/../screenshots/$1")" && cp "$src" "$(dirname "$0")/../screenshots/$1.jpg" && echo "saved $1.jpg ← $src"
