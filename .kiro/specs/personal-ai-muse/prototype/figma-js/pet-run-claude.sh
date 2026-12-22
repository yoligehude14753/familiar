#!/bin/sh
# 干什么：用 Claude 无头模式（claude -p）+ Claude 自己的 figma MCP 执行 out/<名>.js（pet-build.py 生成），返回 JSON 写到 out/<名>-result.json
# 怎么跑：python3 pet-build.py && sh pet-run-claude.sh pet-b2；截图：sh pet-run-claude.sh shots
# 需要：claude CLI，claude mcp list 里 figma 为 Connected
cd "$(dirname "$0")"; DIR=$PWD; FILE_KEY=${FILE_KEY:-UmuhRkGShhFgNfXJaKD1ag}; N=$1
TOOLS="Read,Write,mcp__figma__use_figma,mcp__figma__get_screenshot,mcp__figma__create_session"
if [ "$N" = shots ]; then
  IDS=$(python3 -c "import json;print(' '.join(json.load(open('out/'+n+'-result.json'))[k] for n,k in [('pet-a','s1'),('pet-a2','s2'),('pet-b','s3'),('pet-b2','s4'),('pet-c','s5')]))")
  P="对 Figma 文件 ${FILE_KEY} 的节点 ${IDS} 各调一次 mcp__figma__get_screenshot。把每个 \"节点id<TAB>图片链接\" 逐行用 Write 写到 ${DIR}/out/pet-shots.txt（只写有链接的；没有链接而是直接返回图片时写 \"节点id<TAB>INLINE\"）。不改 Figma，不改其他文件。最后只回答 DONE。"
else
  P="用 Read 读 ${DIR}/out/${N}.js 全文（$(wc -m < out/${N}.js | tr -d ' ') 个字符，分段读完，不能漏）。然后调 mcp__figma__use_figma，fileKey=${FILE_KEY}，description=\"pet 形象 ${N}\"，code 必须是文件原文、一字不改（工具要求 sessionId 时先调 mcp__figma__create_session）。把 use_figma 返回的文字原样用 Write 写到 ${DIR}/out/${N}-raw.txt。出错就把错误原文写进同一文件。不改脚本，不做别的。最后只回答 DONE。"
fi
rm -f "out/${N}-raw.txt"
claude -p "$P" --allowedTools "$TOOLS" --permission-mode acceptEdits > "out/${N}-claude.txt" 2>&1
tail -c 300 "out/${N}-claude.txt"; echo
[ "$N" = shots ] && exit 0
python3 - "out/${N}-raw.txt" "out/${N}-result.json" <<'PY'
import json, sys
try: s = open(sys.argv[1], encoding="utf-8").read()
except FileNotFoundError: print("NO-RAW"); sys.exit(1)
a, b = s.find("{"), s.rfind("}")
try: d = json.loads(s[a:b + 1])
except Exception: print("NO-JSON:", s[:600]); sys.exit(1)
json.dump(d, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1); print("OK", d)
PY
