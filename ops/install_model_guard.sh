#!/usr/bin/env bash
# 用途：给跑本机模型服务的机器装健康看守 familiar-model-guard.timer（systemd --user，每分钟跑 ops/model_guard.py，规则见那个文件开头）。
# 用法：ops/install_model_guard.sh <ssh 目标> [--apply]   远端：拷脚本到 ~/.local/share/familiar/model_guard.py，写单元并 enable --now
#       ops/install_model_guard.sh --local [--apply]       本机
#       --remove 换掉 --apply：停用并删掉单元和脚本（日志保留）。默认只打印将执行的内容，加 --apply 才执行。
# 参数（环境变量）：GUARD_URL（默认 http://127.0.0.1:18099/v1）GUARD_UNIT（strata.service）GUARD_FAILS（3）GUARD_GAP_S（600）
#       GUARD_GRACE_S（2400，服务启动后多久内端口没开算在加载）GUARD_IMAGE（1，0 = 只测文字）SSH_OPTS（额外 ssh 参数）
# 依赖：远端 python3、systemd --user（loginctl enable-linger 过，退出登录后定时器照跑）。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TARGET="${1:-}"; MODE=print
for a in "${@:2}"; do case "$a" in --apply) MODE=apply ;; --remove) MODE=remove ;; *) echo "未知参数：$a" >&2; exit 2 ;; esac; done
[ -n "$TARGET" ] && [[ "$TARGET" != --apply && "$TARGET" != --remove ]] || { sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
URL="${GUARD_URL:-http://127.0.0.1:18099/v1}"; UNIT="${GUARD_UNIT:-strata.service}"
FAILS="${GUARD_FAILS:-3}"; GAP="${GUARD_GAP_S:-600}"; GRACE="${GUARD_GRACE_S:-2400}"; IMG="${GUARD_IMAGE:-1}"
for v in "$FAILS" "$GAP" "$GRACE" "$IMG"; do [[ "$v" =~ ^[0-9]+$ ]] || { echo "GUARD_FAILS / GAP_S / GRACE_S / IMAGE 要是整数：${v}" >&2; exit 2; }; done
for v in "$URL" "$UNIT"; do [[ "$v" =~ ^[A-Za-z0-9_./:@-]+$ ]] || { echo "参数里有不允许的字符：${v}" >&2; exit 2; }; done

SERVICE="[Unit]
Description=本机模型服务健康看守（ops/model_guard.py：文字 + 读图探测，连续失败重启 ${UNIT}）

[Service]
Type=oneshot
Environment=GUARD_URL=${URL}
Environment=GUARD_UNIT=${UNIT}
Environment=GUARD_FAILS=${FAILS}
Environment=GUARD_GAP_S=${GAP}
Environment=GUARD_GRACE_S=${GRACE}
Environment=GUARD_IMAGE=${IMG}
TimeoutStartSec=600
ExecStart=/usr/bin/env python3 %h/.local/share/familiar/model_guard.py
"
TIMER="[Unit]
Description=本机模型服务健康看守（每分钟）

[Timer]
OnBootSec=2min
OnUnitActiveSec=60s
AccuracySec=5s

[Install]
WantedBy=timers.target
"
# 远端 / 本机执行的同一段：$1 模式，$2 脚本内容 base64，$3 service，$4 timer
REMOTE='set -euo pipefail; d="$HOME/.config/systemd/user"; s="$HOME/.local/share/familiar"
if [ "$1" = remove ]; then
  systemctl --user disable --now familiar-model-guard.timer 2>/dev/null || true
  rm -f "$d/familiar-model-guard.service" "$d/familiar-model-guard.timer" "$s/model_guard.py"; systemctl --user daemon-reload
  echo "已删 familiar-model-guard.timer（日志 ~/.pam/monitor/logs/model-guard.log 保留）"; exit 0
fi
mkdir -p "$d" "$s"
printf "%s" "$2" | base64 -d > "$s/model_guard.py.tmp" && mv "$s/model_guard.py.tmp" "$s/model_guard.py"
printf "%s" "$3" > "$d/familiar-model-guard.service"; printf "%s" "$4" > "$d/familiar-model-guard.timer"
systemctl --user daemon-reload; systemctl --user enable --now familiar-model-guard.timer
systemctl --user list-timers familiar-model-guard.timer --no-pager | head -3'

if [ "$MODE" = print ]; then
  echo "将在 ${TARGET} 上写 ~/.local/share/familiar/model_guard.py 和下面两个单元，然后 systemctl --user enable --now familiar-model-guard.timer（加 --apply 执行）："
  echo "--- familiar-model-guard.service"; printf '%s' "$SERVICE"; echo "--- familiar-model-guard.timer"; printf '%s' "$TIMER"
  exit 0
fi
B64="$(base64 < "$HERE/model_guard.py" | tr -d '\n')"
if [ "$TARGET" = --local ]; then
  bash -c "$REMOTE" _ "$MODE" "$B64" "$SERVICE" "$TIMER"
else
  # shellcheck disable=SC2086
  ssh -o BatchMode=yes ${SSH_OPTS:-} "$TARGET" "bash -s -- $(printf %q "$MODE") $(printf %q "$B64") $(printf %q "$SERVICE") $(printf %q "$TIMER")" <<< "$REMOTE"
fi
