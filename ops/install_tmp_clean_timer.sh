#!/usr/bin/env bash
# 用途：给测试机（daheng）装每小时一次的临时目录清理 familiar-tmp-clean.timer（systemd --user；跑 ops/tmp_clean.py，规则见那个文件开头）。
# 用法：ops/install_tmp_clean_timer.sh <ssh 别名> [--apply]   远端：拷脚本到 ~/.local/share/familiar/tmp_clean.py，写单元并 enable --now
#       ops/install_tmp_clean_timer.sh --local [--apply]       本机
#       --remove 换掉 --apply：停用并删掉单元（日志 ~/.local/share/familiar/tmp-clean.log 保留）。默认（或显式 --dry-run）只打印将执行的内容，加 --apply 才执行。
# 参数（环境变量）：CLEAN_AGE_H（目录多久没动算旧，默认 3）CLEAN_FAIL_AGE_H（失败现场，默认 24）CLEAN_EVERY（OnCalendar，默认 hourly）
# 依赖：远端 python3、systemd --user（loginctl enable-linger 过，退出登录后定时器照跑）。只清 /tmp/pamt-* /tmp/pt-* /tmp/pytest-of-*/* ~/pam-remote-test/*。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TARGET="${1:-}"; MODE=print
for a in "${@:2}"; do case "$a" in --dry-run) MODE=print ;; --apply) MODE=apply ;; --remove) MODE=remove ;; *) echo "未知参数：$a" >&2; exit 2 ;; esac; done
[ -n "$TARGET" ] && [[ "$TARGET" != --apply && "$TARGET" != --remove && "$TARGET" != --dry-run ]] || { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

AGE="${CLEAN_AGE_H:-3}"; FAILAGE="${CLEAN_FAIL_AGE_H:-24}"; AT="${CLEAN_EVERY:-hourly}"
for v in "$AGE" "$FAILAGE"; do [[ "$v" =~ ^[0-9]+(\.[0-9]+)?$ ]] && awk "BEGIN{exit !($v>0)}" || { echo "CLEAN_AGE_H / CLEAN_FAIL_AGE_H 要是大于 0 的数：${v}" >&2; exit 2; }; done

[[ "$AT" =~ ^[A-Za-z0-9_./~*:\ -]+$ ]] || { echo "CLEAN_EVERY 里有不允许的字符：${AT}" >&2; exit 2; }
sd() { local p="$1"; [[ "$p" == "~/"* ]] && p="%h/${p#\~/}"; printf '%s' "$p"; }  # systemd 单元里 ~ 写成 %h

SERVICE="[Unit]
Description=Familiar 测试临时目录清理（ops/tmp_clean.py）

[Service]
Type=oneshot
Environment=CLEAN_AGE_H=${AGE}
Environment=CLEAN_FAIL_AGE_H=${FAILAGE}
Nice=19
IOSchedulingClass=idle
ExecStart=/usr/bin/env python3 %h/.local/share/familiar/tmp_clean.py
"
TIMER="[Unit]
Description=Familiar 测试临时目录清理（每小时）

[Timer]
OnCalendar=${AT}
Persistent=true
RandomizedDelaySec=5min

[Install]
WantedBy=timers.target
"
# 远端 / 本机执行的同一段：$1 模式，$2 脚本内容 base64，$3 service，$4 timer
REMOTE='set -euo pipefail; d="$HOME/.config/systemd/user"; s="$HOME/.local/share/familiar"
if [ "$1" = remove ]; then
  systemctl --user disable --now familiar-tmp-clean.timer 2>/dev/null || true
  rm -f "$d/familiar-tmp-clean.service" "$d/familiar-tmp-clean.timer" "$s/tmp_clean.py"; systemctl --user daemon-reload; echo "已删 familiar-tmp-clean.timer（日志保留）"; exit 0
fi
mkdir -p "$d" "$s"
printf "%s" "$2" | base64 -d > "$s/tmp_clean.py.tmp" && mv "$s/tmp_clean.py.tmp" "$s/tmp_clean.py"
printf "%s" "$3" > "$d/familiar-tmp-clean.service"; printf "%s" "$4" > "$d/familiar-tmp-clean.timer"
systemctl --user daemon-reload; systemctl --user enable --now familiar-tmp-clean.timer
systemctl --user list-timers familiar-tmp-clean.timer --no-pager | head -3'

if [ "$MODE" = print ]; then
  echo "将在 ${TARGET} 上写 ~/.local/share/familiar/tmp_clean.py 和下面两个单元，然后 systemctl --user enable --now familiar-tmp-clean.timer（加 --apply 执行）："
  echo "--- familiar-tmp-clean.service"; printf '%s' "$SERVICE"; echo "--- familiar-tmp-clean.timer"; printf '%s' "$TIMER"
  exit 0
fi
B64="$(base64 < "$HERE/tmp_clean.py" | tr -d '\n')"
if [ "$TARGET" = --local ]; then
  bash -c "$REMOTE" _ "$MODE" "$B64" "$SERVICE" "$TIMER"
else
  ssh -o BatchMode=yes "$TARGET" "bash -s -- $(printf %q "$MODE") $(printf %q "$B64") $(printf %q "$SERVICE") $(printf %q "$TIMER")" <<< "$REMOTE"
fi
