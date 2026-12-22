#!/usr/bin/env bash
# 管线质量真实对比：在临时数据目录里对真实模型跑 feed / skill 审计 / 点子执行 / 主动推送，并打印各自的质量指标（judge 去留、提案语言、执行步数与重复调用、推送去向）。
# 用法：PQ_DIR=/tmp/pam-pq-before PQ_LANG=en PQ_ONLY="feed ideas proactive skills" scripts/pipeline_quality_live.sh
#       同一 PQ_DIR 重跑会跳过 init 和种子对话（幂等）；单项被 429/502 打断就用 PQ_ONLY 只重跑那一项
# 需要：自己提供的模型源（必填环境变量 PAM_SMOKE_BASE_URL=http://主机:端口/v1、PAM_SMOKE_MODEL=<模型名>；可选 PAM_SMOKE_TOKEN_FILE、PAM_SMOKE_CONCURRENCY，默认 2）；
#       不给就报错退出并说明怎么设，不再默认连开发机隧道（heyi 的地址和 18792 / 18790 隧道口一律拒绝，见 scripts/live_config.py）。
#       命令前缀默认 `uv run --quiet`；机器上没有 uv 时设 PAM_SMOKE_RUNNER="env PATH=/path/to/.venv/bin:\$PATH" 之类
set -euo pipefail
unset PAM_DEV_PROVIDERS  # 不再用开发机的模型隧道（heyi，红线）
cd "$(dirname "$0")/.."
python3 scripts/live_config.py --check || exit 2  # 没给模型源 / 指向 heyi：在建任何目录之前就退出并说明怎么设

PQ_DIR="${PQ_DIR:-$(mktemp -d /tmp/pam-pq-XXXXXX)}"
PQ_LANG="${PQ_LANG:-zh}"
PQ_ONLY="${PQ_ONLY:-feed ideas research proactive skills}"
read -r -a RUN <<< "${PAM_SMOKE_RUNNER:-uv run --quiet}"
PAM=("${RUN[@]}" pam --data-dir "$PQ_DIR")
mkdir -p "$PQ_DIR"
exec > >(tee -a "$PQ_DIR/pq.log") 2>&1
say() { printf '\n===== %s =====\n' "$*"; }
want() { [[ " $PQ_ONLY " == *" $1 "* ]]; }
sql() { python3 - "$PQ_DIR/pam.db" "$@"; }
echo "PQ_DIR=$PQ_DIR LANG=$PQ_LANG ONLY=$PQ_ONLY $(date '+%F %T')"

python3 scripts/live_config.py "$PQ_DIR/config.toml" 2>/dev/null || true  # 重跑已有目录：模型源 / 功能开关幂等地再确认一遍（目录还没 init 时由下面的种子步骤写）
if [ ! -f "$PQ_DIR/.seeded" ]; then
  say "init + 种子对话"
  "${PAM[@]}" init >/dev/null
  python3 scripts/live_config.py "$PQ_DIR/config.toml" || { echo "PQ FAIL: 写模型源 / 功能开关失败"; exit 2; }
  python3 -c "import re,sys; p=sys.argv[1]; t=open(p,encoding='utf-8').read(); n=re.sub(r'(?m)^language = .*', 'language = \"%s\"' % sys.argv[2], t); open(p,'w',encoding='utf-8').write(n)" "$PQ_DIR/config.toml" "$PQ_LANG"  # 不用 sed -i ''（只有 macOS 认）
  "${PAM[@]}" chat "记一下：我不吃香菜，点外卖要三双筷子。11 月 21 号周五下午我要去杭州，22 号晚上回，出发前提醒我买票。"
  "${PAM[@]}" goals create "选一个本地 agent harness" --summary "在自己电脑上用本地模型跑 personal agent，月底前定下用 Pi、Hermes 还是 OpenCode" >/dev/null
  "${PAM[@]}" memory consolidate >/dev/null || echo "MEMORY_ERROR"  # 给主动推送产出 memory claim 候选
  touch "$PQ_DIR/.seeded"
fi

if want feed; then
  say "feed：generate（brief 用中文，产出语言跟设置）"
  "${PAM[@]}" feed prompt set "AI agent 与个人助理领域的新进展" >/dev/null
  "${PAM[@]}" feed generate || echo "FEED_ERROR"
  sql <<'PY'
import sqlite3, sys, json
db = sqlite3.connect(sys.argv[1]); db.row_factory = sqlite3.Row
r = db.execute("SELECT run_id, outcome, summary FROM workflow_runs WHERE workflow='feed' ORDER BY started_at DESC LIMIT 1").fetchone()
w = db.execute("SELECT output FROM workflow_steps WHERE run_id=? AND step='write_edition' AND status='succeeded'", (r["run_id"],)).fetchone()
j = db.execute("SELECT output FROM workflow_steps WHERE run_id=? AND step='judge' AND status='succeeded'", (r["run_id"],)).fetchone()
print("FEED run", r["run_id"], r["outcome"], r["summary"])
print("FEED writer_units", len(json.loads(w["output"])["units"]) if w else "-")
if j:
    for x in json.loads(j["output"]).get("reviews", []):
        print("FEED judge", x.get("index"), x.get("verdict"), x.get("score", "-"), "grounded=%s fresh=%s" % (x.get("grounded"), x.get("fresh")), (x.get("fix") or x.get("reason") or "")[:120])
ed = db.execute("SELECT edition_id FROM editions ORDER BY generated_at DESC LIMIT 1").fetchone()
for u in db.execute("SELECT title, verify_hint FROM units WHERE edition_id=?", (ed["edition_id"],) if ed else ("",)):
    print("FEED unit", u["title"][:80], "| verify:", (u["verify_hint"] or "")[:100])
PY
fi

if want skills; then
  say "skill 审计：先放 3 次同形状的定时任务失败当证据，再 --force"
  sql <<'PY'
import sqlite3, sys, time, uuid
db = sqlite3.connect(sys.argv[1]); t = time.time()
if not db.execute("SELECT 1 FROM tasks WHERE job_id='job_pq_brief'").fetchone():
    db.execute("INSERT INTO tasks(job_id,title,prompt,schedule_key,created_at,updated_at) VALUES('job_pq_brief','每日 AI agent 简报','搜索过去 24 小时 AI agent 新闻，挑 3 条写要点附链接','daily@09:00',?,?)", (t, t))
for i in range(3):
    db.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,started_at,finished_at,error) VALUES(?,?,?,?,?,?,?)",
               (f"run_pq{uuid.uuid4().hex[:8]}", "job_pq_brief", "schedule", "failed", t - 3600 * (i + 1), t - 3600 * (i + 1) + 60,
                "达到 12 步上限：web_search 同一查询 'AI agent news last 24 hours' 调了 7 次，没有写出简报"))
db.commit()
PY
  "${PAM[@]}" skills audit --force || echo "SKILLS_ERROR"
  sql <<'PY'
import sqlite3, sys, json, re
db = sqlite3.connect(sys.argv[1]); db.row_factory = sqlite3.Row
r = db.execute("SELECT run_id, outcome, summary FROM workflow_runs WHERE workflow='skill_audit' ORDER BY started_at DESC LIMIT 1").fetchone()
print("SKILLS run", r["run_id"], r["outcome"], r["summary"])
a = db.execute("SELECT output FROM workflow_steps WHERE run_id=? AND step='audit' AND status='succeeded'", (r["run_id"],)).fetchone()
out = json.loads(a["output"]) if a else {}
cjk = lambda s: len(re.findall(r"[一-鿿]", s or "")) / max(1, len(re.sub(r"\s", "", s or "")))
for p in out.get("proposals") or []:
    d = p.get("document", {})
    print("SKILLS finding", f"cjk={cjk(p.get('finding')):.2f}", p.get("finding", "")[:140])
    print("SKILLS rationale", f"cjk={cjk(p.get('rationale')):.2f}", p.get("rationale", "")[:140])
    print("SKILLS markdown", f"cjk={cjk(d.get('markdown')):.2f}", (d.get("markdown") or "")[:140].replace("\n", " / "))
if out.get("outcome") == "no_change":
    print("SKILLS no_change", f"cjk={cjk(out.get('reason')):.2f}", (out.get("reason") or "")[:140])
PY
fi

if want ideas || want research; then
  if want research; then
    say "research：固定一张要联网查资料的点子（每次新建一张），执行它"
    IDEA=$(sql <<'PY'
import sqlite3, sys, time, uuid, json
db = sqlite3.connect(sys.argv[1]); t = time.time(); iid = f"idea_pq{uuid.uuid4().hex[:8]}"
db.execute("INSERT INTO ideas(idea_id,title,summary,rationale,action,composite,dedup_key,expires_at,lane,domain,contract,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
           (iid, "对比 Pi、Hermes、OpenCode 三个本地 agent harness", "找三者的官方文档和真实使用踩坑，按本地模型跑 personal agent 的条件比较，挑一个给我", "目标：选一个本地 agent harness",
            "联网搜索三者的官方文档和 issue / 论坛里的踩坑（各自来源链接），列表对比上下文管理、工具调用稳定性、上手难度，推荐一个并写成产物", 0.8, iid, t + 86400, "exploit", "health",
            json.dumps({"deliverable": "一份对比表产物 + 推荐", "done_when": "三份计划各有来源链接"}, ensure_ascii=False), t))
db.commit(); print(iid)
PY
)
  else
    say "ideas：generate 后执行第一张"
    "${PAM[@]}" ideas generate || echo "IDEAS_ERROR"
    IDEA=$("${PAM[@]}" ideas list --json | python3 -c "import json,sys; d=json.load(sys.stdin); print(d[0]['idea_id'] if d else '')")
  fi
  [ -n "$IDEA" ] && { "${PAM[@]}" ideas do "$IDEA" > "$PQ_DIR/idea_do.txt" 2>&1 || echo "IDEAS_DO_ERROR"; tail -15 "$PQ_DIR/idea_do.txt"; }
  sql "$IDEA" <<'PY'
import sqlite3, sys, json, collections
db = sqlite3.connect(sys.argv[1]); db.row_factory = sqlite3.Row
i = db.execute("SELECT title, session_id, build_status FROM ideas WHERE idea_id=?", (sys.argv[2],)).fetchone()
if not i:
    sys.exit(print("IDEAS no idea"))
rows = db.execute("SELECT role, content, tool_calls, meta FROM messages WHERE session_id=? ORDER BY created_at", (i["session_id"],)).fetchall()
steps = [r for r in rows if r["role"] == "assistant" and "step" in json.loads(r["meta"] or "{}")]
calls = [(c["function"]["name"], c["function"]["arguments"]) for r in steps if r["tool_calls"] for c in json.loads(r["tool_calls"])]
cnt = collections.Counter(n for n, _ in calls)
dup = sum(v - 1 for v in collections.Counter(calls).values() if v > 1)
hit_cap = any(json.loads(r["meta"] or "{}").get("max_steps") for r in rows)
final = [r["content"] for r in steps if r["content"] and not r["tool_calls"]]
print("IDEAS idea", i["title"][:60], i["build_status"])
print("IDEAS steps", len(steps), "tool_calls", len(calls), "exact_dup_calls", dup, "hit_cap", hit_cap, "tools", dict(cnt))
for n, a in calls:
    print("IDEAS call", n, a[:110])
print("IDEAS final_answer", bool(final), (final[-1][:200].replace("\n", " ") if final else ""))
PY
fi

if want proactive; then
  say "主动推送：run"
  "${PAM[@]}" proactive run || echo "PROACTIVE_ERROR"
  sql <<'PY'
import sqlite3, sys, json
db = sqlite3.connect(sys.argv[1]); db.row_factory = sqlite3.Row
r = db.execute("SELECT run_id, outcome, summary FROM workflow_runs WHERE workflow='proactive' ORDER BY started_at DESC LIMIT 1").fetchone()
print("PROACTIVE run", r["run_id"], r["outcome"], (r["summary"] or "")[:200])
for s in db.execute("SELECT step, status, substr(output,1,600) AS o FROM workflow_steps WHERE run_id=? AND kind!='code'", (r["run_id"],)):
    print("PROACTIVE step", s["step"], s["status"], (s["o"] or "").replace("\n", " ")[:600])
for l in db.execute("SELECT item_key, outcome, reason FROM proactive_log WHERE run_id=?", (r["run_id"],)):
    print("PROACTIVE log", l["item_key"], l["outcome"], (l["reason"] or "")[:120])
PY
fi
echo "PQ DONE $(date '+%F %T')"
