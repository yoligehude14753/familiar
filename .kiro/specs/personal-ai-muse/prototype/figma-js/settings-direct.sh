#!/bin/sh
# 干什么：不经 codex 模型，直接经 codex app-server 调 figma MCP 执行设置页 settings-*.js，结果写 out/<名>-result.json；带 shots 时逐个 frame 截图存 out/<名>--NN.png
# 怎么跑：sh settings-direct.sh settings-android-l [shots]；SKIP_DRAW=1 只截图（沿用已有 result.json）
# 需要：codex CLI 已登录 figma MCP；node 18+；python3、curl；figma-call.mjs（默认 ~/Documents/channel-hub/prototype/figma/figma-call.mjs）
cd "$(dirname "$0")" || exit 1
N=$1; SHOTS=$2
CALL=${FIGMA_CALL:-$HOME/Documents/channel-hub/prototype/figma/figma-call.mjs}
mkdir -p out
if [ -z "$SKIP_DRAW" ]; then
  cat lib.js settings-icons.js settings-common.js "$N.js" > "out/$N.js"
  python3 -c "import json,sys;json.dump({'codeFile':sys.argv[1],'skillNames':'resource:figma-use','description':'settings '+sys.argv[2]},open(sys.argv[3],'w'))" "$PWD/out/$N.js" "$N" "out/$N-args.json"
  node "$CALL" use_figma "out/$N-args.json" > "out/$N-raw.txt" 2>"out/$N-err.txt" || { cat "out/$N-err.txt"; exit 1; }
  python3 - "out/$N-raw.txt" "out/$N-result.json" <<'PY' || exit 1
import json, sys
s = open(sys.argv[1], encoding="utf-8").read()
head, _, body = s.partition("\n")
a, b = body.find("{"), body.rfind("}")
try: d = json.loads(body[a:b + 1])
except Exception: print("NO-JSON:", s[:800]); sys.exit(1)
json.dump(d, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1); print("OK", sys.argv[2], len(d.get("frames", {})), "frames")
PY
fi
[ "$SHOTS" = shots ] || exit 0
python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print('\n'.join(k+'\t'+v for k,v in d['frames'].items()))" "out/$N-result.json" > "out/$N-ids.txt"
i=0
while IFS="$(printf '\t')" read -r name id; do
  i=$((i+1)); NN=$(printf %02d $i)
  echo "{\"nodeId\":\"$id\"}" > "out/$N-shot.json"
  R=$(node "$CALL" get_screenshot "out/$N-shot.json" "out/$N--$NN" 2>/dev/null)
  URL=$(echo "$R" | grep -o 'https://[^" ]*' | head -1)
  [ -s "out/$N--$NN.png" ] || { [ -n "$URL" ] && curl -s -o "out/$N--$NN.png" "$URL"; }
  printf '%s\t%s\t%s\n' "$NN" "$name" "$id" >> "out/$N-shots.txt"
done < "out/$N-ids.txt"
ls out/"$N"--*.png 2>/dev/null | wc -l
