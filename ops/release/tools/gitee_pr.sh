#!/usr/bin/env bash
# 用法：gitee_pr.sh <分支> "<标题>" <正文文件> —— 推分支到 gitee 并开/更新 PR（base main，标签 mvp）。需要 ops/secrets/gitee.token。
set -euo pipefail
BR="$1"; TITLE="$2"; BODY_FILE="$3"
REPO=yoligehude/personal-ai-muse; API=https://gitee.com/api/v5
TOKEN="$(tr -d '[:space:]' < "$HOME/Documents/personal-ai-muse/ops/secrets/gitee.token")"
git push -u gitee "$BR" 2>&1 | tail -1
BODY="$(python3 -c 'import json,sys;print(json.dumps(open(sys.argv[1]).read()))' "$BODY_FILE")"
EXIST="$(curl -s "$API/repos/$REPO/pulls?access_token=$TOKEN&state=open&head=yoligehude:$BR" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d[0]["number"] if d else "")')"
if [ -n "$EXIST" ]; then
  curl -s -X PATCH "$API/repos/$REPO/pulls/$EXIST" -H 'Content-Type: application/json' -d "{\"access_token\":\"$TOKEN\",\"title\":$(python3 -c 'import json,sys;print(json.dumps(sys.argv[1]))' "$TITLE"),\"body\":$BODY}" >/dev/null
  echo "https://gitee.com/$REPO/pulls/$EXIST (updated)"
else
  OUT="$(curl -s -X POST "$API/repos/$REPO/pulls" -H 'Content-Type: application/json' -d "{\"access_token\":\"$TOKEN\",\"title\":$(python3 -c 'import json,sys;print(json.dumps(sys.argv[1]))' "$TITLE"),\"head\":\"$BR\",\"base\":\"main\",\"body\":$BODY,\"labels\":\"mvp\"}")"
  echo "$OUT" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d.get("html_url") or d)'
fi
