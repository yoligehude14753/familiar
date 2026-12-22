#!/usr/bin/env bash
# 标准版（TestFlight / App Store）里不许有操控版的东西：私有接口的类名、/System/Developer 路径、
# ios/FamiliarControl/ 和 ios/FamiliarTunnel/ 里的类型、内嵌的包隧道扩展。App 本体和内嵌的扩展（小组件、分享）都查。
# 用法：check_std_clean.sh <Familiar.app 路径>
set -euo pipefail
app="${1:?usage: check_std_clean.sh path/to/Familiar.app}"
bin="$app/$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$app/Info.plist")"
[ -f "$bin" ] || { echo "no executable in $app" >&2; exit 2; }
bins=("$bin")
for ext in "$app"/PlugIns/*.appex; do
  [ -d "$ext" ] || continue
  exe="$ext/$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$ext/Info.plist" 2>/dev/null || true)"
  [ -f "$exe" ] && bins+=("$exe")
done

fail=0
if [ -d "$app/PlugIns" ] && ls "$app/PlugIns" | grep -q 'FamiliarTunnel'; then
  echo "standard app embeds FamiliarTunnel.appex" >&2
  fail=1
fi
for pat in /System/Developer XCTRunnerDaemonSession XCSynthesizedEventRecord XCPointerEventPath \
           XCUIApplication XCTestManager testmanagerd enableAutomationMode \
           ControlAutomation ControlLink ControlNode PacketTunnelProvider FAMILIAR_CONTROL \
           PKInProcess SRNativeSession PhoneAutomation ScreenNumbering FamiliarInProcess PhoneLoop \
           poki_launcher PokiLauncherFFI LinkHub LinkLauncher LinkTunnel LoopbackPacket; do
  for b in "${bins[@]}"; do
    if strings -a "$b" | grep -q -- "$pat"; then
      echo "standard app binary $(basename "$b") contains: $pat" >&2
      fail=1
    fi
  done
done
for b in "${bins[@]}"; do
  if otool -L "$b" | grep -q 'NetworkExtension.framework'; then
    echo "standard app binary $(basename "$b") links NetworkExtension.framework" >&2
    fail=1
  fi
done
if /usr/libexec/PlistBuddy -c 'Print :FamiliarAppGroup' "$app/Info.plist" >/dev/null 2>&1; then
  echo "standard app Info.plist has FamiliarAppGroup" >&2
  fail=1
fi
[ "$fail" = 0 ] && echo "standard app clean: $app"
exit "$fail"
