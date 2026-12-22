#!/bin/bash
# 干什么：安装/重装一个 Familiar LaunchAgent（模板在 tools/launchd/<label>.plist），重复跑幂等；UNINSTALL=1 卸掉。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/install_agent.sh <label>，如 dev.yoli.familiar-merge-queue、dev.yoli.familiar-release-kick。dev.yoli.familiar-release 仍用 install_release_agent.sh（它还清 crontab）。
# 需要：macOS launchctl。
set -euo pipefail
LABEL="${1:?用法: install_agent.sh <label>}"
SRC="$HOME/Documents/pam-muse-ref/tools/launchd/$LABEL.plist"
DST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
[[ -f "$SRC" ]] || { echo "没有模板 $SRC" >&2; exit 2; }
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in 1 2 3 4 5 6 7 8 9 10; do launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break; sleep 1; done   # bootout 是异步的
if [[ "${UNINSTALL:-}" == 1 ]]; then rm -f "$DST"; echo "uninstalled $LABEL"; exit 0; fi
mkdir -p "$HOME/.pam/logs" "$(dirname "$DST")"
cp "$SRC" "$DST"
plutil -lint "$DST" >/dev/null
launchctl bootstrap "$DOMAIN" "$DST"
launchctl print "$DOMAIN/$LABEL" | grep -E 'state|path' | head -3
echo "installed $LABEL"
