#!/bin/bash
# 干什么：把自动发版从 crontab 换成 LaunchAgent dev.yoli.familiar-release（每小时 :17）；重复跑幂等。UNINSTALL=1 卸掉 LaunchAgent（不恢复 cron）。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/install_release_agent.sh
# 需要：macOS launchctl；模板在 tools/launchd/dev.yoli.familiar-release.plist。
set -euo pipefail
LABEL=dev.yoli.familiar-release
SRC="$HOME/Documents/pam-muse-ref/tools/launchd/$LABEL.plist"
DST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in 1 2 3 4 5 6 7 8 9 10; do launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break; sleep 1; done   # bootout 是异步的
if [[ "${UNINSTALL:-}" == 1 ]]; then rm -f "$DST"; echo "uninstalled $LABEL"; exit 0; fi
# 去掉 crontab 里的旧发版行（只删调 release_auto.sh 的行及其注释）
if crontab -l 2>/dev/null | grep -q 'release_auto.sh'; then
  crontab -l | grep -v 'release_auto.sh' | grep -v '^# Familiar 自动发版' | crontab -
  echo "removed release_auto.sh from crontab"
fi
mkdir -p "$HOME/.pam/logs" "$(dirname "$DST")"
cp "$SRC" "$DST"
plutil -lint "$DST" >/dev/null
launchctl bootstrap "$DOMAIN" "$DST"
launchctl print "$DOMAIN/$LABEL" | grep -E 'state|path' | head -3
echo "installed $LABEL"
