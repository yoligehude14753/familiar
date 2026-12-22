#!/bin/bash
# 干什么：真实模型抽检「点名云电脑」路由（smoke 444565 W4 防复发）：用 5 条用户原话（不点名工具）各跑一次 status/cloudpc-diagnosis/browse_probe.py（每条新开测试旁聊、跑完删掉，不碰主聊天），要求出 browser_task 卡且 browser_stream.attach 返回 available；少于 5/5 退出码 1。只测 web/Core 层，Android/macOS 任务卡不在这里。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/cloudpc_probe.sh [Core 地址，默认 http://100.87.251.9:18810]；CARD_TIMEOUT=每条等卡秒数（默认 120）；日志写 ${LOGDIR}（默认 /tmp/cloudpc_probe）。
# 需要：uv、Familiar 仓库 core 目录（${CORE_DIR}，默认 ~/Documents/personal-ai-muse/core，用到 scripts/ws_browser_live.py）；Core 入口免登录（局域网/Tailscale）。每条打印 PASS/FAIL，最后一行 RESULT n/5。
set -uo pipefail
# 临时跳过（默认关）：SKIP_CLOUDPC_PROBE=1 跳过这一次调用；或 touch ~/.pam/skip-cloudpc-probe-once，下一次调用跳过并删掉这个文件（只生效一次）
ONCE="$HOME/.pam/skip-cloudpc-probe-once"
[[ "${SKIP_CLOUDPC_PROBE:-0}" == 1 ]] && { echo "SKIP_CLOUDPC_PROBE=1，跳过云电脑路由抽检"; exit 0; }
[[ -f "$ONCE" ]] && { rm -f "$ONCE"; echo "SKIP_CLOUDPC_PROBE_ONCE：$ONCE 存在，跳过这一次云电脑路由抽检（文件已删，下一轮照常检查）"; exit 0; }
BASE="${1:-${CORE_BASE:-http://100.87.251.9:18810}}"
CORE_DIR="${CORE_DIR:-$HOME/Documents/personal-ai-muse/core}"
PROBE="${PROBE:-$HOME/Documents/pam-muse-ref/status/cloudpc-diagnosis/browse_probe.py}"
LOGDIR="${LOGDIR:-/tmp/cloudpc_probe}"
export CARD_TIMEOUT="${CARD_TIMEOUT:-120}"
# 只读的话术（打开公开页面读标题），不登录、不下单，免得在云电脑里产生真实副作用
SAY=(
  "[探针] 用云电脑打开 https://example.com，告诉我页面标题"
  "[探针] 在云浏览器里打开 https://www.wikipedia.org，看看首页最上面写了什么"
  "[探针] 用浏览器打开 https://news.ycombinator.com 看看第一条的标题"
  "[probe] open https://example.com in your cloud browser and tell me the main heading"
  "[probe] Use the cloud PC to open https://www.iana.org and tell me the page title"
)
mkdir -p "$LOGDIR"; pass=0; i=0
cd "$CORE_DIR" || { echo "找不到 $CORE_DIR"; exit 2; }
for text in "${SAY[@]}"; do
  i=$((i + 1)); t0=$(date +%s)
  PAM_URL="$BASE" PROBE_PROMPT="$text" SKIP_FINISH=1 DELETE_SESSION=1 uv run -q python "$PROBE" > "$LOGDIR/$i.log" 2>&1; rc=$?
  line="$(grep '^PROBE ' "$LOGDIR/$i.log" | tail -1)"; [[ -n "$line" ]] || line="PROBE 没跑完：$(tail -1 "$LOGDIR/$i.log")"
  if [[ $rc -eq 0 ]]; then pass=$((pass + 1)); r=PASS; else r=FAIL; fi
  echo "$r $(( $(date +%s) - t0 ))s ${line#PROBE } | $text"
done
echo "RESULT $pass/${#SAY[@]}（日志 $LOGDIR/1..${#SAY[@]}.log）"
[[ $pass -eq ${#SAY[@]} ]]
