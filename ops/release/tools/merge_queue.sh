#!/bin/bash
# 干什么：合并队列守护进程的一轮——两个槽位并行：每个空闲槽位取最早入队、且改动文件和另一槽位正在跑的分支不重叠的一条（文件名=分支名，内容=标题），跑 merge_gate.sh，结果写 <分支>.result（MERGED/REJECTED 原因/SKIP），完整输出在 <分支>.log。
# 怎么跑：由 LaunchAgent dev.yoli.familiar-merge-queue 每分钟跑（install_agent.sh dev.yoli.familiar-merge-queue）；手动：bash ~/Documents/pam-muse-ref/tools/merge_queue.sh。入队用 tools/enqueue.sh。只跑一个槽位：SLOTS=1。
# 需要：与 merge_gate.sh 相同；环境由 release_env.sh 补齐（launchd 只有 /usr/bin:/bin）。槽位 0 用原来的锁/worktree，槽位 1 用 -1 后缀；Android/macOS 构建和 Core 大 pytest 仍共用重构建锁/全量锁，两个槽位在那一步串行。
shopt -s nullglob
set -uo pipefail

# 诊断日志：launchd 启动时输出可能被截断，先写到文件
{
  echo "[$(date '+%F %T')] merge_queue.sh 启动"
  echo "  PATH=$PATH"
  echo "  HOME=$HOME"
  echo "  PWD=$PWD"
  echo "  PAM_QUEUE_SLOT=${PAM_QUEUE_SLOT:-unset}"
} >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1

# ---- 参数 ----
QUEUE="${QUEUE:-$HOME/.pam/merge-queue}"
TOOLS="$HOME/Documents/pam-muse-ref/tools"
# 开关文件 ~/.pam/gate.env（可选）：SLOTS=10 GATE_MODE=fast GATE_PYTEST_N=2 GATE_BASE=local（本机 main，不连 GitHub） GATE_TEST_WHERE=daheng|local（测试放 daheng，默认）；没有就是旧行为（2 槽、完整构建）
GATE_ENV="${GATE_ENV:-$HOME/.pam/gate.env}"; [[ -f "$GATE_ENV" ]] && source "$GATE_ENV"
SLOTS="${SLOTS:-2}"
export GATE_MODE="${GATE_MODE:-full}" GATE_PYTEST_N="${GATE_PYTEST_N:-auto}" GATE_BASE="${GATE_BASE:-origin}" GATE_TEST_WHERE="${GATE_TEST_WHERE:-daheng}"   # GATE_TEST_WHERE=local：闸门测试不去 daheng（11-10）
# GATE_DRY_RUN=1：照常取分支、跑闸门但不推 main，跑完把分支放回队列原位（只写 .dryrun 结果），用来验证并行
GATE_DRY_RUN="${GATE_DRY_RUN:-0}"
LOG="${LOG:-$HOME/.pam/logs/merge-gate.log}"
PICK_LOCK="${PICK_LOCK:-/tmp/pam-merge-queue-pick.d}"           # 取任务这一小段互斥（mkdir 锁），两个槽位不会取到同一条
SRC_REPO="${SRC_REPO:-$HOME/Documents/personal-ai-muse}"
GATE="${GATE:-$TOOLS/merge_gate.sh}"                 # 测调度时可换成桩脚本
# 改到这些就不和任何分支并行（全局依赖、契约、闸门/发版脚本本身）
GLOBAL_RE='^(core/pyproject\.toml|core/uv\.lock|core/tests/conftest\.py|web/package(-lock)?\.json)'   # 只有依赖变了才独占；同文件改动由路径重叠串行

source "$TOOLS/release_env.sh"; trap - ERR; set +E   # 只要 PATH / gh 凭证，不要发版的 RELEASE_FAILED 报错
echo "[$(date '+%F %T')] release_env.sh 加载完成" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
export PAM_EVENT_SOURCE=merge-queue   # dev-events.jsonl 的 session 字段
mkdir -p "$QUEUE" "$(dirname "$LOG")"

slot_sfx() { [[ $1 == 0 ]] && echo "" || echo "-$1"; }
# fast 模式：槽位 N 用 ~/Documents/pam-wt-gate-(N+1)（1～10）；full 模式槽位 0/1 沿用老 worktree pam-wt-merge-gate[-1]；GATE_WT_PREFIX 设了就用 <前缀>(N+1)
slot_wt() { if [[ -n "${GATE_WT_PREFIX:-}" ]]; then echo "${GATE_WT_PREFIX}$(( $1 + 1 ))"; elif [[ "$GATE_MODE" != fast && $1 -le 1 ]]; then echo "$HOME/Documents/pam-wt-merge-gate$(slot_sfx $1)"; else echo "$HOME/Documents/pam-wt-gate-$(( $1 + 1 ))"; fi; }

# ---- 调度：每个空闲槽位起一个后台 worker（plist 里 AbandonProcessGroup，本进程立即退出不挡下一分钟） ----
if [[ -z "${PAM_QUEUE_SLOT:-}" ]]; then
  echo "[$(date '+%F %T')] 主循环启动，SLOTS=$SLOTS" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
  # 常驻循环（11-07 加固）：plist 用 KeepAlive 而非 StartInterval，进程被 kill 后 launchd 自动重启
  while true; do
    for ((s = 0; s < SLOTS; s++)); do
      sfx="$(slot_sfx $s)"
      lockf -s -t 0 "${TICK_PREFIX:-/tmp/pam-merge-queue}${sfx}.lock" true || continue   # 这个槽位在跑
      PAM_QUEUE_SLOT=$s nohup perl -e 'setpgrp; exec @ARGV' lockf -s -t 0 "${TICK_PREFIX:-/tmp/pam-merge-queue}${sfx}.lock" bash "$TOOLS/merge_queue.sh" >/dev/null 2>&1 &
      sleep 0.3   # 取任务本身由 PICK_LOCK 串行，这里只是错开启动
    done
    sleep "${QUEUE_TICK:-60}"
  done
  exit 0
fi

SLOT="$PAM_QUEUE_SLOT"; SFX="$(slot_sfx "$SLOT")"
echo "[$(date '+%F %T')] 槽位 $SLOT 的 worker 逻辑开始" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
GATE_LOCK="${GATE_PREFIX:-/tmp/pam-merge-gate}${SFX}.lock"
export LOCK="$GATE_LOCK" WT="$(slot_wt "$SLOT")" GATE_BR="merge-gate${SFX}" E2E_PORT=$((18840 + SLOT * 10))
echo "[$(date '+%F %T')]   LOCK=$LOCK WT=$WT" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
SLOTF="$QUEUE/.slot$SLOT"                          # 本槽位正在跑的 .running 路径
PATHSF="$QUEUE/.slot$SLOT.paths"                   # 本槽位正在跑的分支改动的文件

# 手动 merge_gate 正在用本槽位的锁：下一分钟再来
if lockf -s -t 0 "$GATE_LOCK" true; then
  echo "[$(date '+%F %T')]   获得锁，继续" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
else
  echo "[$(date '+%F %T')]   锁被占用，退出" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
  exit 0
fi

changed() {  # 分支相对基准 main（GATE_BASE=local 用本机 main，否则上次 fetch 的 origin/main）改了哪些文件；取不到返回空
  local b="$1" ref
  if git -C "$SRC_REPO" rev-parse -q --verify "refs/heads/$b" >/dev/null; then ref="refs/heads/$b"
  elif git -C "$SRC_REPO" rev-parse -q --verify "refs/remotes/origin/$b" >/dev/null; then ref="refs/remotes/origin/$b"
  else return 0; fi
  git -C "$SRC_REPO" diff --name-only "$([[ "$GATE_BASE" == local ]] && echo refs/heads/main || echo origin/main)...$ref" 2>/dev/null
}

# 取任务这一小段互斥（mkdir 原子；被杀留下的超过 2 分钟算失效）
echo "[$(date '+%F %T')] 开始获取 PICK_LOCK" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
for _ in $(seq 1 30); do mkdir "$PICK_LOCK" 2>/dev/null && break
  [[ $(( $(date +%s) - $(stat -f %m "$PICK_LOCK" 2>/dev/null || date +%s) )) -gt 120 ]] && rmdir "$PICK_LOCK" 2>/dev/null; sleep 1; done
echo "[$(date '+%F %T')] PICK_LOCK 检查结果：-d 存在？$(test -d "$PICK_LOCK" && echo yes || echo no)" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
[[ -d "$PICK_LOCK" ]] || { echo "[$(date '+%F %T')] PICK_LOCK 不存在，退出" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; exit 0; }
echo "[$(date '+%F %T')] 设置 trap" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1

# 用函数包装 trap 处理程序，避免复杂引号问题
_cleanup_pick_lock() {
  echo "[$(date '+%F %T')] 清理 PICK_LOCK" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
  rmdir "$PICK_LOCK" 2>/dev/null
}
trap _cleanup_pick_lock EXIT

echo "[$(date '+%F %T')] 进入队列检查逻辑" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1

# 诊断：检查关键变量是否存在
set +u  # 临时关闭 set -u，避免未定义变量导致退出
echo "[$(date '+%F %T')] 变量检查：SLOTF=${SLOTF:-UNDEF} PATHSF=${PATHSF:-UNDEF} QUEUE=${QUEUE:-UNDEF} SLOT=${SLOT:-UNDEF}" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1

# 本槽位上一轮被杀（重启、断电）留下的 .running：放回队列，保留原入队时间。旧版（无 .slot 记录）的 .running 由槽位 0 收回
_TS=$(date '+%F %T')
echo "[$_TS] 即将开始队列恢复逻辑（SLOTF=${SLOTF:-} PATHSF=${PATHSF:-} QUEUE=${QUEUE:-}）" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
echo "[$(date '+%F %T')] 开始队列恢复逻辑（槽位 ${SLOT:-}）" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
# set -u  # 暂不恢复严格模式，因为这会触发 EXIT trap

echo "[$(date '+%F %T')] 步骤1：检查 SLOTF 是否存在（SLOTF=${SLOTF:-UNDEF}）" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
if [[ -f "$SLOTF" ]]; then
  echo "[$(date '+%F %T')]   SLOTF 存在，读取内容" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
  r="$(cat "$SLOTF")" || { echo "[$(date '+%F %T')]   cat 失败：$?" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; r=""; }
  echo "[$(date '+%F %T')]   读到：r=$r" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
  if [[ -f "$r" ]]; then
    echo "[$(date '+%F %T')]   mv $r to ${r%.running}" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
    mv "$r" "${r%.running}" || echo "[$(date '+%F %T')]   mv 失败：$?" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
  fi
fi

echo "[$(date '+%F %T')] 步骤2：清理 SLOTF 和 PATHSF" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
rm -f "$SLOTF" "$PATHSF" || true
echo "[$(date '+%F %T')] 步骤3：检查全局标记" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
[[ "$(cat "$QUEUE/.slot_global" 2>/dev/null)" == "$SLOT" ]] && rm -f "$QUEUE/.slot_global" || true
echo "[$(date '+%F %T')] 读取已占用槽位列表" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
owned="$(cat "$QUEUE"/.slot[0-9] 2>/dev/null || echo "")" || true
echo "[$(date '+%F %T')] owned='$owned'" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
if [[ $SLOT == 0 ]]; then
  echo "[$(date '+%F %T')] 槽位 0：收回旧版 .running 文件" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
  find "$QUEUE" -type f -name '*.running' 2>/dev/null | while read -r f; do grep -qxF "$f" <<< "$owned" || mv "$f" "${f%.running}"; done
fi
# 另一个槽位：跑的是全局改动（或旧版在跑、登记不全）就不并行；否则拿它改的文件做比对
echo "[$(date '+%F %T')] 检查其他槽位状态" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
other=0; [[ -f "$QUEUE/.slot_global" ]] && other=1
while read -r f; do [[ -n "$f" ]] && ! grep -qxF "$f" <<< "$owned" && other=1; done < <(find "$QUEUE" -type f -name '*.running' 2>/dev/null)
echo "[$(date '+%F %T')] other=${other}（是否有冲突）" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
[[ $other == 1 ]] && { echo "[$(date '+%F %T')] 其他槽位有冲突，退出" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; exit 0; }
busy="$(find "$QUEUE" -maxdepth 1 -name '.slot[0-9].paths' -exec cat {} + 2>/dev/null | grep -v '^$' || echo "")"
anybusy=0; [[ -n "$(find "$QUEUE" -maxdepth 1 -name '.slot[0-9]' 2>/dev/null)" ]] && anybusy=1
echo "[$(date '+%F %T')] anybusy=$anybusy busy文件数=$(echo "$busy" | wc -l)" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1

NEXT=""; CH=""
echo "[$(date '+%F %T')] 开始遍历队列文件（槽位 ${SLOT}）" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
while read -r _ cand; do
  [[ -n "$cand" ]] || { echo "[$(date '+%F %T')]   skip empty cand" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; continue; }
  [[ "$GATE_DRY_RUN" == 1 && -f "$cand.dryrun" ]] && { echo "[$(date '+%F %T')]   skip dryrun: $cand" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; continue; }
  echo "[$(date '+%F %T')]   checking: $cand" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
  ch="$(changed "${cand#"$QUEUE"/}" 2>&1)" || { echo "[$(date '+%F %T')]   changed() failed for $cand: $ch" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; continue; }
  if [[ $anybusy == 1 ]]; then
    [[ -z "$ch" ]] && { echo "[$(date '+%F %T')]     skip: unknown changes" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; continue; }
    grep -qE "$GLOBAL_RE" <<< "$ch" && { echo "[$(date '+%F %T')]     skip: global files" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; continue; }
    [[ -n "$busy" ]] && grep -qxF -f <(printf '%s\n' "$busy") <<< "$ch" && { echo "[$(date '+%F %T')]     skip: overlaps busy files" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; continue; }
  fi
  echo "[$(date '+%F %T')]   FOUND: $cand" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
  NEXT="$cand"; CH="$ch"; break
done < <(find "$QUEUE" -type f ! -path "$QUEUE/\.*" ! -name '*.result' ! -name '*.log' ! -name '*.running' ! -name '*.retries' ! -name '*.dryrun' ! -name '.*' -exec stat -f '%m %N' {} + 2>/dev/null | sort -n)
echo "[$(date '+%F %T')] 队列遍历完成：NEXT=${NEXT:-empty}" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1
[[ -n "$NEXT" ]] || { echo "[$(date '+%F %T')] 无分支可处理，退出" >> /Users/yoligehude/.pam/logs/merge-queue-diag.log 2>&1; exit 0; }

BRANCH="${NEXT#"$QUEUE"/}"
TITLE="$(head -1 "$NEXT" | tr -d '\r')"
RUN="$NEXT.running"; OUT="$NEXT.log"; RES="$NEXT.result"
mv "$NEXT" "$RUN" 2>/dev/null || { echo "$(date '+%F %T') QUEUE 槽位 ${SLOT} 放弃 ${BRANCH}：已被别的槽位取走" >> "$LOG"; exit 0; }
echo "$RUN" > "$SLOTF"
printf '%s\n' "$CH" > "$PATHSF"
if [[ -z "$CH" ]] || grep -qE "$GLOBAL_RE" <<< "$CH"; then echo "$SLOT" > "$QUEUE/.slot_global"; fi
rmdir "$PICK_LOCK" 2>/dev/null; trap - EXIT   # 放开取任务锁，另一个槽位可以取了

if [[ "$GATE_DRY_RUN" == 1 ]]; then
  OUT="$NEXT.dryrun.log"; RES="$NEXT.dryrun"
  export DRY_RUN=1 LOG="${GATE_DRY_LOG:-$HOME/.pam/logs/merge-gate-dryrun.log}" PAM_DEV_EVENTS="${GATE_DRY_EVENTS:-$HOME/.pam/logs/dev-events-dryrun.jsonl}"
fi
rm -f "$RES"
bash "$TOOLS/dev_event.sh" dequeued "$BRANCH" waited_s=$(( $(date +%s) - $(stat -f %m "$RUN") ))
echo "$(date '+%F %T') QUEUE 取出 ${BRANCH}（槽位 ${SLOT}$([[ "$GATE_DRY_RUN" == 1 ]] && echo "，演练")$([[ "$GATE_MODE" == fast ]] && echo "，fast")；标题：${TITLE:-无，保留分支提交}）" >> "$LOG"

cleanup() { rm -f "$SLOTF" "$PATHSF"; [[ "$(cat "$QUEUE/.slot_global" 2>/dev/null)" == "$SLOT" ]] && rm -f "$QUEUE/.slot_global"; }
T_START=$(date +%s)
rc=0; bash "$GATE" "$BRANCH" ${TITLE:+"$TITLE"} > "$OUT" 2>&1 || rc=$?
# 75 = 临时错误（GitHub 断网）：放回队列（新 mtime 排到后面），最多重试 6 次，不写 .result
if [[ $rc == 75 && "$GATE_DRY_RUN" == 1 ]]; then mv "$RUN" "$NEXT"; cleanup; exit 0; fi
if [[ $rc == 75 ]]; then n=$(( $(cat "$NEXT.retries" 2>/dev/null || echo 0) + 1 ))
  if [[ $n -le 6 ]]; then echo "$n" > "$NEXT.retries"; echo "$TITLE" > "$NEXT"; rm -f "$RUN"; cleanup; echo "$(date '+%F %T') QUEUE 放回 ${BRANCH}（网络，第 $n 次）" >> "$LOG"; exit 0; fi
fi
rm -f "$NEXT.retries"
# merge_gate 的结论行（MERGED/REJECTED/SKIP/DRY_RUN_OK）就是结果；没有结论行（被杀、脚本自身出错）记 REJECTED + 输出最后一行
LINE="$(grep -E '^[0-9-]+ [0-9:]+ (MERGED|REJECTED|SKIP|DRY_RUN_OK) ' "$OUT" | tail -1 | cut -d' ' -f3-)"
if [[ -z "$LINE" ]]; then LINE="REJECTED ${BRANCH}：merge_gate 退出码 ${rc}，$(grep -v '^[[:space:]]*$' "$OUT" | tail -1)"
  echo "$(date '+%F %T') $LINE" >> "$LOG"; bash "$TOOLS/dev_event.sh" gate_end "$BRANCH" result=REJECTED reason="merge_gate 退出码 ${rc}"; fi
# 被退回时把 verify_build 打的第一个错误附上，原会话不用再翻日志
if [[ "$LINE" == REJECTED* ]]; then
  ERR="$(grep -m1 '^第一个错误' "$OUT" || grep -m1 '^✗' "$OUT" || true)"; [[ -n "$ERR" ]] && LINE="$LINE ｜ $ERR"
fi
{ echo "$LINE"; echo "完整输出：$OUT"; echo "时间：$(date '+%F %T')"; echo "槽位：$SLOT 耗时：$(( $(date +%s) - T_START ))s"; } > "$RES"
if [[ "$GATE_DRY_RUN" == 1 ]]; then mv "$RUN" "$NEXT"; cleanup; exit 0; fi   # mv 保留原 mtime = 原入队时间
rm -f "$RUN"; cleanup
