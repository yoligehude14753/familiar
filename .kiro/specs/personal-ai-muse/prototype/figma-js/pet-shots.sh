#!/bin/sh
# 干什么：对「7 噗噗形象」页 5 个分节帧各 get_screenshot 一次，链接写到 out/pet-shots.txt，再下载到 out/pet-shot-<n>.png
# 怎么跑：sh pet-shots.sh（节点 id 从 out/pet-*-result.json 读）
# 需要：codex CLI + figma MCP；python3、curl
set -e
cd "$(dirname "$0")"; DIR=$PWD; FILE_KEY=${FILE_KEY:-UmuhRkGShhFgNfXJaKD1ag}
IDS=$(python3 -c "import json;print(' '.join(json.load(open('out/'+n+'-result.json'))[k] for n,k in [('pet-a','s1'),('pet-a2','s2'),('pet-b','s3'),('pet-b2','s4'),('pet-c','s5')]))")
rm -f out/pet-shots.txt
cat > out/pet-shots-prompt.md <<P
# 任务：对 Figma 文件 ${FILE_KEY} 的节点 ${IDS} 各调一次 get_screenshot
这是单步任务：不要检索或写入记忆，不要修改任何文件（除了下面的结果文件），不改 Figma。
figma MCP 已登录（工具可能延迟加载，先搜索 get_screenshot）。对每个节点 id 调 get_screenshot（fileKey ${FILE_KEY}, nodeId 该 id），把 "id<TAB>图片链接" 逐行写进 ${DIR}/out/pet-shots.txt。不下载图片。最终只输出 DONE。
P
codex exec -C "$DIR" -s workspace-write -c mcp_servers.figma.startup_timeout_sec=120 -o out/pet-shots-last.txt - < out/pet-shots-prompt.md >/dev/null 2>&1
i=0; while IFS="$(printf '\t')" read -r id url; do i=$((i+1)); curl -s -o "out/pet-shot-$i.png" "$url"; echo "$id out/pet-shot-$i.png"; done < out/pet-shots.txt
