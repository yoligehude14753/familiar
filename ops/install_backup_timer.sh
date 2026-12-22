#!/usr/bin/env bash
# 用途：给一台 Core 机器装每日冷备 familiar-backup.timer（systemd --user；跑 ops/backup_daily.py，说明见那个文件开头）。
# 用法：ops/install_backup_timer.sh <ssh 别名> [--apply]   远端：拷脚本到 ~/.local/share/familiar/backup_daily.py，写单元并 enable --now
#       ops/install_backup_timer.sh --local [--apply]       本机（自托管机器：PAM_HOME 默认 ~/.pam-own，install_core.sh 的布局）
#       --remove 换掉 --apply：停用并删掉单元（备份文件保留）。默认（或显式 --dry-run）只打印将执行的内容，加 --apply 才执行。
# 参数（环境变量）：PAM_HOME（远端默认 ~/.pam）BACKUP_DIR（默认 ~/pam-backups）KEEP_COPIES（3）BACKUP_AT（OnCalendar，默认 *-*-* 04:10:00）
# 依赖：远端 python3、systemd --user（loginctl enable-linger 过，退出登录后定时器照跑）。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TARGET="${1:-}"; MODE=print
for a in "${@:2}"; do case "$a" in --dry-run) MODE=print ;; --apply) MODE=apply ;; --remove) MODE=remove ;; *) echo "未知参数：$a" >&2; exit 2 ;; esac; done
[ -n "$TARGET" ] && [[ "$TARGET" != --apply && "$TARGET" != --remove && "$TARGET" != --dry-run ]] || { sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
if [ "$TARGET" = --local ]; then def_home="~/.pam-own"; else def_home="~/.pam"; fi
PAM_HOME_R="${PAM_HOME:-$def_home}"; BACKUP_DIR_R="${BACKUP_DIR:-~/pam-backups}"; KEEP="${KEEP_COPIES:-3}"; AT="${BACKUP_AT:-*-*-* 04:10:00}"
[[ "$KEEP" =~ ^[1-9][0-9]*$ ]] || { echo "KEEP_COPIES 要是 ≥1 的整数：${KEEP}" >&2; exit 2; }
for v in "$PAM_HOME_R" "$BACKUP_DIR_R"; do [[ "$v" =~ ^[A-Za-z0-9_./~:-]+$ ]] || { echo "路径里有不允许的字符（空格会让 systemd 的 Environment= 把路径拆成两段）：${v}" >&2; exit 2; }; done
[[ "$AT" =~ ^[A-Za-z0-9_./~*:\ -]+$ ]] || { echo "BACKUP_AT 里有不允许的字符：${AT}" >&2; exit 2; }
sd() { local p="$1"; [[ "$p" == "~/"* ]] && p="%h/${p#\~/}"; printf '%s' "$p"; }  # systemd 单元里 ~ 写成 %h

SERVICE="[Unit]
Description=Familiar Core 每日冷备（ops/backup_daily.py）

[Service]
Type=oneshot
Environment=PAM_HOME=$(sd "$PAM_HOME_R")
Environment=BACKUP_DIR=$(sd "$BACKUP_DIR_R")
Environment=KEEP_COPIES=${KEEP}
Nice=19
IOSchedulingClass=idle
ExecStart=/usr/bin/env python3 %h/.local/share/familiar/backup_daily.py
"
TIMER="[Unit]
Description=Familiar Core 每日冷备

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
  systemctl --user disable --now familiar-backup.timer 2>/dev/null || true
  rm -f "$d/familiar-backup.service" "$d/familiar-backup.timer" "$s/backup_daily.py"; systemctl --user daemon-reload; echo "已删 familiar-backup.timer（备份文件保留）"; exit 0
fi
mkdir -p "$d" "$s"
printf "%s" "$2" | base64 -d > "$s/backup_daily.py.tmp" && mv "$s/backup_daily.py.tmp" "$s/backup_daily.py"
printf "%s" "$3" > "$d/familiar-backup.service"; printf "%s" "$4" > "$d/familiar-backup.timer"
systemctl --user daemon-reload; systemctl --user enable --now familiar-backup.timer
systemctl --user list-timers familiar-backup.timer --no-pager | head -3'

if [ "$MODE" = print ]; then
  echo "将在 ${TARGET} 上写 ~/.local/share/familiar/backup_daily.py 和下面两个单元，然后 systemctl --user enable --now familiar-backup.timer（加 --apply 执行）："
  echo "--- familiar-backup.service"; printf '%s' "$SERVICE"; echo "--- familiar-backup.timer"; printf '%s' "$TIMER"
  exit 0
fi
B64="$(base64 < "$HERE/backup_daily.py" | tr -d '\n')"
if [ "$TARGET" = --local ]; then
  bash -c "$REMOTE" _ "$MODE" "$B64" "$SERVICE" "$TIMER"
else
  ssh -o BatchMode=yes "$TARGET" "bash -s -- $(printf %q "$MODE") $(printf %q "$B64") $(printf %q "$SERVICE") $(printf %q "$TIMER")" <<< "$REMOTE"
fi
