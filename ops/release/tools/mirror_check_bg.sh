#!/bin/bash
# 发版后后台核对国内镜像。用法：mirror_check_bg.sh <版本号> <SHA>
# 读 ~/.cache/mirror-bg/manifest-<版本>.json 与 mirror_probe.py（release_now.sh 在发版时拷好）。
# 窗口 MIRROR_WINDOW_S（默认 2400=40 分钟），每 MIRROR_RETRY_SLEEP（默认 30s）探一次，通过即写 progress；超时只报警（附一行补救命令），不影响已发的版本。
export LC_ALL=C
VER="$1"; SHA="$2"
D=~/.cache/mirror-bg
M="$D/manifest-${VER}.json"; PR="$D/mirror_probe.py"
P="${PAM_PROGRESS:-$HOME/Documents/pam-muse-ref/status/batch-release/progress-0.3.9.3.txt}"
R="/tmp/pam-mirror-final-${VER}.txt"; LOG="/tmp/pam-mirror-bg-${VER}.log"
now() { date '+%F %T'; }
[[ -f "$M" && -f "$PR" ]] || { echo "$(now) 缺 $M 或 $PR" | tee "$R"; exit 2; }
# 先把新包放进国内下载口的本地静态目录（release_now.sh 生成的 sync-<版本>.sh：证书续期 + ops/cn_dl_sync.py）。没放全不影响探测，只在结果里提示：镜像对没放的包退回回源（隧道不稳时会慢 / 503）
SY="$D/sync-${VER}.sh"; SYNC_NOTE=""
if [[ -f "$SY" ]]; then
  if bash "$SY" > "/tmp/pam-mirror-sync-${VER}.log" 2>&1; then SYNC_NOTE="；静态包已同步"; else SYNC_NOTE="；**静态包同步没放全**（见 /tmp/pam-mirror-sync-${VER}.log，补救：bash ${SY}）"; fi
fi
T0=$(date +%s); WIN="${MIRROR_WINDOW_S:-2400}"; SL="${MIRROR_RETRY_SLEEP:-30}"; n=0; rc=1
while :; do
  n=$((n+1))
  python3 "$PR" check "$M" > "$LOG" 2>&1 && { rc=0; break; }
  rc=$?
  [[ $(( $(date +%s) - T0 )) -ge $WIN ]] && break
  sleep "$SL"
done
el=$(( $(date +%s) - T0 ))
if [[ $rc == 0 ]]; then
  msg="【镜像核对】${VER} 国内镜像全部通过（后台第 ${n} 次探测，发版后 ${el}s）${SYNC_NOTE}"
else
  msg="【镜像核对·告警】${VER} 国内镜像 ${WIN}s 窗口内没通过（rc=${rc}，探测 ${n} 次；不回滚）${SYNC_NOTE}。补救：先重试 python3 ${PR} check ${M}；仍不过查 daheng familiar-cn1.service / 阿里云 familiartun 隧道，或重写不带 mirror 的 manifest 后 ops/publish_public.sh --site-only"
fi
echo "$(now) $msg" | tee "$R"; grep -E "^(OK|FAIL)" "$LOG" | cut -c1-200 >> "$R"
[[ "${MIRROR_NO_PROGRESS:-0}" == 1 ]] || echo "$(now) $msg" >> "$P"
[[ $rc == 0 ]]
