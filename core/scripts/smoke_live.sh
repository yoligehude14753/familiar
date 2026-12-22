#!/usr/bin/env bash
# 真实冒烟：对真实模型跑 对话(+一键选项) / 定时任务 / Feed / Ideas / 审批 / 记忆整理 / 主动推送 / pam serve + WS 客户端 / 第二轮管线（连接器、关系页、复盘、学习、skill 审计），用临时数据目录。
# 用法：scripts/smoke_live.sh            （新建临时目录，从头跑）
#       SMOKE_DIR=/tmp/pam-smoke-xxx SMOKE_FROM=3 scripts/smoke_live.sh   （复用目录，从第 3 步续跑，如 429 中断后）
# 需要：自己提供的模型源（必填环境变量 PAM_SMOKE_BASE_URL=http://主机:端口/v1、PAM_SMOKE_MODEL=<模型名>；可选 PAM_SMOKE_TOKEN_FILE、PAM_SMOKE_CONCURRENCY，默认 2）；
#       不给就报错退出并说明怎么设，不再默认连开发机隧道（heyi 的地址和 18792 / 18790 隧道口一律拒绝，见 scripts/live_config.py）。
#       命令前缀默认 `uv run --quiet`；机器上没有 uv 时设 PAM_SMOKE_RUNNER="env PATH=/path/to/.venv/bin:\$PATH" 之类（后面接 pam / python）。
#       新数据目录里默认关的功能（点子等）由 live_config.py 在 init 后写进 [modules] 打开；SMOKE_PORT 不给就由测试 Familiar 助手挑空闲口（过去默认 18810 正是线上口，现在线上口会被拒绝）；输出同时写入 $SMOKE_DIR/smoke.log
#       数据目录 / 端口 / 假地址 familiar.env / 删前记 host_id：tests/support/temp_core.py（运行环境管理步 8）；冒烟结果要留着看，所以结束时保留目录（想删：python3 tests/support/temp_core.py down <目录>）
set -euo pipefail
unset PAM_DEV_PROVIDERS  # 不再用开发机的模型隧道（heyi，红线）；模型源由调用方通过 PAM_SMOKE_BASE_URL / PAM_SMOKE_MODEL 给
cd "$(dirname "$0")/.."
python3 scripts/live_config.py --check || exit 2  # 没给模型源 / 指向 heyi：在建任何目录之前就退出并说明怎么设

TC=(python3 tests/support/temp_core.py)
NEW=("${TC[@]}" new --prefix pam-smoke- --shell --owner-pid $$)
[ -n "${SMOKE_DIR:-}" ] && NEW+=(--home "$SMOKE_DIR")
[ -n "${SMOKE_PORT:-}" ] && NEW+=(--port "$SMOKE_PORT")
eval "$("${NEW[@]}")"   # TC_HOME（数据目录，已有假地址 familiar.env）、TC_PORT
SMOKE_DIR="$TC_HOME"; PORT="$TC_PORT"
finish() { "${TC[@]}" down "$SMOKE_DIR" --keep >/dev/null 2>&1 || true; }  # 保留目录给人看结果；停登记过的进程
trap finish EXIT
SMOKE_FROM="${SMOKE_FROM:-0}"
LOG="$SMOKE_DIR/smoke.log"
read -r -a RUN <<< "${PAM_SMOKE_RUNNER:-uv run --quiet}"
PAM=("${RUN[@]}" pam --data-dir "$SMOKE_DIR")
exec > >(tee -a "$LOG") 2>&1

say() { printf '\n===== %s =====\n' "$*"; }
fail() { echo "SMOKE FAIL: $*"; exit 1; }
json() { python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
step() { [ "$1" -ge "$SMOKE_FROM" ]; }
setup_models() { python3 scripts/live_config.py "$SMOKE_DIR/config.toml" || fail "写模型源 / 功能开关失败"; }  # 幂等：续跑（SMOKE_FROM>0）也再确认一遍
# 命令输出里最后一个顶层 JSON 对象（pam 的 jdump；前面可能夹着流式文字）。读不出来就非零退出
last_json() { python3 -c "
import json, sys
t = sys.stdin.read(); i = t.rfind('\n{\n'); i = 0 if (i < 0 and t.startswith('{\n')) else i + 1
try:
    d = json.JSONDecoder().raw_decode(t[i:])[0] if i >= 0 else None
except ValueError:
    d = None
if not isinstance(d, dict):
    sys.exit('输出里没有 JSON 结果')
$1"; }

echo "SMOKE_DIR=$SMOKE_DIR  $(date '+%F %T')"

if step 0; then
  say "0 init + doctor（真实短问答探活）"
  "${PAM[@]}" init
  setup_models
  "${PAM[@]}" doctor
else
  setup_models
fi

if step 1; then
  say "1 对话一轮（主聊天，流式）"
  "${PAM[@]}" chat "我有什么快递在路上？"
  say "1b 旁聊 + /status"
  "${PAM[@]}" chat --side "11 月 21 号周五下午我要去杭州，22 号晚上回，帮我记一下。"
  "${PAM[@]}" chat "/status"
  say "1c 记一件事（给记忆整理和主动推送当材料）"
  "${PAM[@]}" chat "记一下：我不吃香菜，点外卖要三双筷子。还有，我家桶装水是 20L 的，一般一两周买一次。"
  say "1d 带一键选项的对话（pam.create_options → delta.presentation）"
  "${PAM[@]}" chat "LL 问我是不是要买水了。不用搜索，给我一个一键选项让我挑：现在下单，还是这周不买。" | tee "$SMOKE_DIR/options_chat.txt"
  OPT=$("${PAM[@]}" events --tail 2000 --type delta.presentation | python3 -c "
import sys, json
ev=[json.loads(l)['payload'] for l in sys.stdin if l.strip()]
op=[e for e in ev if e['kind']=='option']
print(op[-1]['presentation_id'] if op else '')")
  [ -n "$OPT" ] || fail "对话里没有产生 option 卡片（delta.presentation）"
  grep -q "\[选项 $OPT\]" "$SMOKE_DIR/options_chat.txt" || fail "CLI 没有渲染选项卡"
  "${PAM[@]}" options pick "$OPT" 1
fi

if step 2; then
  say "2 让 agent 建 daily 任务，再手动 run，确认结果进主聊天"
  "${PAM[@]}" chat "我在拼多多买的猫抓板还没发货。帮我建一个每天早上 9 点的定时任务，任务名「猫抓板物流」：每次运行查一下这单的物流，有变化就告诉我。建好后告诉我任务名和下次运行时间。"
  JOB=$("${PAM[@]}" tasks list --json | json 'm=[t for t in d if t["schedule_key"].startswith("daily@")]; print(m[0]["job_id"] if m else "")')
  [ -n "$JOB" ] || fail "agent 没有建 daily 任务"
  "${PAM[@]}" tasks list
  "${PAM[@]}" tasks run "$JOB"
  "${PAM[@]}" tasks runs "$JOB"
  "${PAM[@]}" sessions --show main --last 3 --width 600 | tee "$SMOKE_DIR/main_tail.txt"
  MSG=$("${PAM[@]}" tasks runs "$JOB" --json 2>/dev/null | json 'print(d[0].get("message_id") or "" if d else "")')
  [ -n "$MSG" ] || fail "主聊天里没有任务结果消息"
  "${PAM[@]}" goals show --runs 2
fi

if step 3; then
  say "3 Feed：设置指令并生成"
  "${PAM[@]}" feed prompt set "AI agent 与个人助理领域的新进展"
  "${PAM[@]}" feed generate
  "${PAM[@]}" feed show --width 300
  "${PAM[@]}" workflows --workflow feed --limit 1
  N=$("${PAM[@]}" feed show --json | json 'us=[u for e in d for u in e["units"] if u["sources"] and u["beat"] and u["stake_type"]]; print(len(us))')
  [ "$N" -ge 1 ] || fail "edition 里没有带来源、beat、stake_type 的 unit"
  # why_did_i_see_this 为空是产品质量问题（冷启动、没有画像时 writer 会交空串），不是脚本坏了：照实报出来但不判红
  NW=$("${PAM[@]}" feed show --json | json 'print(sum(1 for e in d for u in e["units"] if not u["why_did_i_see_this"]))')
  [ "$NW" -eq 0 ] || echo "SMOKE WARN: $NW 条 unit 的 why_did_i_see_this 为空（产品问题，不是脚本问题）"
  UNIT=$("${PAM[@]}" feed show --json | json 'print(d[0]["units"][0]["unit_id"])')
  "${PAM[@]}" feed react "$UNIT" 👍
  "${PAM[@]}" feed seen "$UNIT" --dwell-ms 4200
  say "3b feed discuss"
  "${PAM[@]}" feed discuss "$UNIT" "用两三句话说说这条为什么重要，哪里需要核验？不用再搜索。"
fi

if step 4; then
  say "4 Ideas：生成并执行"
  "${PAM[@]}" ideas generate | tee "$SMOKE_DIR/ideas_gen.txt"
  grep -q "功能已关闭" "$SMOKE_DIR/ideas_gen.txt" && fail "点子模块没打开（setup_models 没生效）"
  "${PAM[@]}" ideas list --json | json 'print(len(d), "张点子"); [print(" ", i["idea_id"], i["lane"], i["title"]) for i in d]'  # 不用文本列表：无时效点子的 expires_at 会让文本格式化越界
  "${PAM[@]}" workflows --workflow ideas --limit 1
  RUN=$("${PAM[@]}" workflows --workflow ideas --limit 1 | awk '{print $1}')
  "${PAM[@]}" workflows --run "$RUN" --width 100
  IDEA=$("${PAM[@]}" ideas list --json | json 'ok=[i for i in d if i["lane"] in ("exploit","explore","stretch") and i["contract"] and i["self_ratings"]]; print(ok[0]["idea_id"] if ok else "")')
  [ -n "$IDEA" ] || fail "没有带 lane、执行契约、四轴自评的点子"
  "${PAM[@]}" ideas like "$IDEA"
  "${PAM[@]}" ideas do "$IDEA"
  "${PAM[@]}" ideas list --all --json | json '[print(" ", i["idea_id"], i["status"], i["build_status"], i["title"]) for i in d[:4]]'
  "${PAM[@]}" artifacts list
fi

if step 5; then
  say "5 审批：send_message 阻塞 → pam approve → 放行（只进 outbox，不真发）"
  "${PAM[@]}" chat "给 test@example.com 发一条消息，主题「杭州行」，正文「21 号周五下午到，22 号中午一起吃饭」。我确认要发，不要做别的。" > "$SMOKE_DIR/approval_chat.txt" 2>&1 &
  CHAT_PID=$!
  APR=""
  for _ in $(seq 1 90); do
    APR=$("${PAM[@]}" approvals list --json | json 'print(d[0]["approval_id"] if d else "")')
    [ -n "$APR" ] && break
    sleep 2
  done
  [ -n "$APR" ] || { kill "$CHAT_PID" 2>/dev/null; fail "没有出现待审批"; }
  "${PAM[@]}" approvals list
  "${PAM[@]}" approve "$APR" allow_once --body "这是一条测试消息（审批时改写）"
  wait "$CHAT_PID" || fail "审批对话进程失败"
  cat "$SMOKE_DIR/approval_chat.txt"
  "${PAM[@]}" outbox | tee "$SMOKE_DIR/outbox.txt"
  grep -q "test@example.com" "$SMOKE_DIR/outbox.txt" || fail "outbox 没有记录"
  "${PAM[@]}" approvals list --all | head -6
fi

if step 6; then
  say "6 记忆整理一次（claims → 核查 → 日记 → MEMORY.md 行级编辑 → 审查）"
  "${PAM[@]}" memory consolidate | tee "$SMOKE_DIR/memory.txt"
  grep -q '"outcome"' "$SMOKE_DIR/memory.txt" || fail "记忆整理没有结果"
  grep -q '"status": "failed"' "$SMOKE_DIR/memory.txt" && fail "记忆整理失败"
  "${PAM[@]}" memory diary
  echo "--- MEMORY.md ---"; cat "$SMOKE_DIR/workspace/MEMORY.md"
fi

if step 7; then
  say "7 主动推送一次（真实模型；delivered 或 nothing_to_do 都算通过，打印原因）"
  "${PAM[@]}" proactive run | tee "$SMOKE_DIR/proactive.txt"  # 输出末尾是 JSON 摘要（tick 的结果，含 collected），没有 --force
  last_json 'print("proactive:", {k: v for k, v in d.items() if isinstance(v, (int, str, bool))}); sys.exit(0 if "collected" in d else "tick 结果里没有 collected")' < "$SMOKE_DIR/proactive.txt" || fail "主动推送没有跑完"
  "${PAM[@]}" proactive log
  "${PAM[@]}" sessions --show main --last 4 --width 400
  say "7b Heartbeat（HEARTBEAT.md 为空时直接结束）"
  "${PAM[@]}" heartbeat
  "${PAM[@]}" workflows --limit 12
fi

if step 8; then
  say "8 pam serve + WS 客户端（本机免登录 → hello → chat.stream → delta.turn_done → feed.list → ideas.list → last_seq 续推）"
  "${TC[@]}" check "$SMOKE_DIR"   # 带真地址的不许起
  "${PAM[@]}" serve --host 127.0.0.1 --port "$PORT" > "$SMOKE_DIR/serve.log" 2>&1 &
  SERVE_PID=$!
  "${TC[@]}" proc "$SMOKE_DIR" "$SERVE_PID"
  trap 'kill $SERVE_PID 2>/dev/null || true; finish' EXIT
  for _ in $(seq 1 50); do curl -sf "http://127.0.0.1:$PORT/v1/health" >/dev/null && break; sleep 0.2; done
  curl -sf "http://127.0.0.1:$PORT/v1/health" || fail "pam serve 没起来：$(tail -5 "$SMOKE_DIR/serve.log")"; echo
  curl -s "http://127.0.0.1:$PORT/" > "$SMOKE_DIR/index.html"; grep -qi "<html" "$SMOKE_DIR/index.html" || fail "GET / 没返回页面"; echo "GET / -> $(grep -o "<title>[^<]*</title>" "$SMOKE_DIR/index.html")"
  "${RUN[@]}" python scripts/ws_smoke.py --url "http://127.0.0.1:$PORT" --text "用一句话告诉我你是谁。" || fail "WS 冒烟失败"
  kill -INT "$SERVE_PID"; wait "$SERVE_PID" 2>/dev/null || true
  trap finish EXIT
  tail -3 "$SMOKE_DIR/serve.log"
fi

if step 9; then
  say "9 第二轮管线：连接器 status → 人物关系页 → 夜间复盘 → 夜间学习 → skill 审计（各跑一次，真实模型）"
  "${PAM[@]}" connectors list
  # 邮件/日历（accounts 模块，默认关、正在被隐藏）的连接器不查：脚本不依赖邮件，只用 connectors list 验「服务」命令还通
  "${PAM[@]}" skills list
  "${PAM[@]}" chat "顺便说下，LL 刚问我是不是要买水了，我答应她今晚看一下。还有，以后给我东西先说结论，别铺垫。"
  # 幂等：续跑时已有同名目标就不再建
  GOALS=$("${PAM[@]}" goals list)  # 先存下来再 grep：管道里 grep -q 提前退出会让上游 BrokenPipe，pipefail 下误判成"没有"
  grep -q "11 月 21 日杭州行" <<<"$GOALS" || "${PAM[@]}" goals create "11 月 21 日杭州行" --summary "21 号周五下午去，22 号中午和朋友吃饭，晚上回" >/dev/null
  "${PAM[@]}" relationships run | tee "$SMOKE_DIR/relationships.txt"
  grep -q "outcome=" "$SMOKE_DIR/relationships.txt" || fail "人物关系页没跑完"
  "${PAM[@]}" dream run | tee "$SMOKE_DIR/dream.txt"
  grep -q "outcome=" "$SMOKE_DIR/dream.txt" || fail "夜间复盘没跑完"
  "${PAM[@]}" studying --force | tee "$SMOKE_DIR/studying.txt"
  grep -q "outcome=" "$SMOKE_DIR/studying.txt" || fail "夜间学习没跑完"
  "${PAM[@]}" skills audit --force | tee "$SMOKE_DIR/skill_audit.txt"
  grep -q "outcome=" "$SMOKE_DIR/skill_audit.txt" || fail "skill 审计没跑完"
  for f in "$SMOKE_DIR"/relationships.txt "$SMOKE_DIR"/dream.txt "$SMOKE_DIR"/studying.txt "$SMOKE_DIR"/skill_audit.txt; do
    grep -q " failed " "$f" && grep -q "outcome=failed" "$f" && fail "$(basename "$f") 失败"
  done
  echo "--- STUDYING.md ---"; cat "$SMOKE_DIR/workspace/STUDYING.md" 2>/dev/null || true
fi

say "管线步骤实际模型 / 重试（workflow_steps）与 usage 里的模型"
python3 - "$SMOKE_DIR/pam.db" <<'PY'
import sqlite3, sys, collections
db = sqlite3.connect(sys.argv[1])
# 状态词是统一的一套：succeeded / failed（旧的 ok / retry_fallback 已并入：重试兜底 = failed + reason_code=retry_fallback）
rows = db.execute("SELECT r.workflow, s.step, s.kind, s.model, s.status, s.reason_code FROM workflow_steps s JOIN workflow_runs r USING(run_id) "
                  "WHERE s.kind != 'code' ORDER BY s.id").fetchall()
for w, st, k, m, status, rc in rows:
    print(f"{w:<14} {st:<28} {k:<10} {status:<10} {rc or '':<15} {m}")
retries = collections.Counter(w for w, _, _, _, _, rc in rows if rc == "retry_fallback")
failed = [(w, st) for w, st, _, _, status, rc in rows if status == "failed" and rc != "retry_fallback"]
print("retry_fallback 按管线：", dict(retries), " failed：", failed)
print("usage 按模型：", dict(db.execute("SELECT model, count(*) FROM usage GROUP BY model").fetchall()))
bad = [r[:4] for r in rows if r[3] and "opus" in r[3]] + list(db.execute("SELECT model FROM usage WHERE model LIKE '%opus%'"))
if bad:
    sys.exit(f"SMOKE FAIL: 触发了 opus：{bad[:5]}")
PY

say "事件流末尾（UI 接入点 pam events）"
"${PAM[@]}" events --tail 400 | python3 -c "
import sys, json, collections
c = collections.Counter(json.loads(l)['event'] for l in sys.stdin if l.strip())
print(dict(c))"
echo "SMOKE OK  $(date '+%F %T')  log=$LOG"
