#!/usr/bin/env bash
# 用途：先跑品牌名门禁（白名单外有任何旧名写法就停），再列出一个或多个 PR 最新提交上 core/web/android/macos 四项检查的状态（GitHub API 偶发断连，自动重试）。
# 用法：ops/ci/pr_checks.sh 2 3 4 5
# 依赖：gh 已登录、python3。
python3 "$(dirname "$0")/check_brand.py" || { echo "✗ 品牌名门禁失败：白名单外有旧名残留，先修再查 PR 状态" >&2; exit 1; }
REPO="${REPO:-yoligehude14753/personal-ai-muse}"
for pr in "$@"; do
  for i in 1 2 3 4 5; do sha=$(gh pr view "$pr" -R "$REPO" --json headRefOid --jq .headRefOid 2>/dev/null) && [ -n "$sha" ] && break; sleep 3; done
  for i in 1 2 3 4 5; do gh api "repos/$REPO/commits/$sha/check-runs?per_page=50" > /tmp/cr.$pr.json 2>/dev/null && break; sleep 3; done
  python3 - "$pr" "$sha" /tmp/cr.$pr.json <<'PY'
import json, sys
pr, sha, f = sys.argv[1:4]
d = json.load(open(f)); want = ["core", "web", "android", "macos"]
st = {c["name"]: (c["status"], c["conclusion"]) for c in d.get("check_runs", []) if c["name"] in want}
print(f"#{pr} {sha[:7]} " + "  ".join(f"{n}={st.get(n, ('-', None))[1] or st.get(n, ('-', None))[0]}" for n in want))
PY
done
