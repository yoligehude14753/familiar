#!/bin/bash
# 干什么：往 ~/.pam/logs/dev-events.jsonl 追加一个开发流程事件，一行一个 JSON：{ts, req_or_branch, stage, session, ...附加字段}。
# 怎么跑：dev_event.sh <stage> <req_or_branch> [key=value ...]；session 取 ${PAM_SESSION}（会话 id），没有就记脚本名。
#         stage 约定：requested / started（会话侧）、enqueued、gate_start、gate_end（result=MERGED|REJECTED|SKIP）、merged（sha=）、release_start、release_end（result=RELEASED|FAILED）。
# 需要：python3（负责 JSON 转义）。写失败不影响调用方。
EVENTS="${PAM_DEV_EVENTS:-$HOME/.pam/logs/dev-events.jsonl}"
mkdir -p "$(dirname "$EVENTS")" 2>/dev/null
python3 - "$EVENTS" "${PAM_SESSION:-$(basename "${PAM_EVENT_SOURCE:-${0}}")}" "$@" <<'PY' 2>/dev/null || true
import json, sys, time, fcntl
path, session, stage, who, *extra = sys.argv[1:]
e = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "req_or_branch": who, "stage": stage, "session": session}
for kv in extra:
    k, _, v = kv.partition("=")
    e[k] = v
with open(path, "a") as f:
    fcntl.flock(f, fcntl.LOCK_EX)
    f.write(json.dumps(e, ensure_ascii=False) + "\n")
PY
exit 0
