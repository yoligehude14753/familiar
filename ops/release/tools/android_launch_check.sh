#!/bin/bash
# 干什么：把指定 APK 装到已连接的 Android 模拟器/手机上冷启动，30 秒内出现 FATAL EXCEPTION 或进程没起来就返回 1（发版闸门，防止闪退包发出去）。
# 怎么跑：bash ~/Documents/pam-muse-ref/tools/android_launch_check.sh <apk>   没有已连接设备时返回 0 并打印 SKIP（不阻塞发版）。
# 需要：~/Library/Android/sdk/platform-tools/adb；ADB_SERIAL 可指定设备；默认只认 AVD 名为 ${AVD}（ChubV2Shots）的模拟器，别的项目的模拟器不碰（视为无设备 SKIP）。
set -uo pipefail
APK="${1:?用法：$0 <apk>}"
ADB="$HOME/Library/Android/sdk/platform-tools/adb"
PKG="${PKG:-dev.yoli.pam}"
AVD="${AVD:-ChubV2Shots}"
SERIAL="${ADB_SERIAL:-}"
if [ -z "$SERIAL" ]; then
  for s in $("$ADB" devices 2>/dev/null | awk '/^emulator-.*\tdevice$/{print $1}'); do
    [ "$("$ADB" -s "$s" emu avd name 2>/dev/null | head -1 | tr -d '\r')" = "$AVD" ] && { SERIAL="$s"; break; }
  done
fi
[ -n "$SERIAL" ] || { echo "SKIP launch check: 没有已连接的 $AVD 模拟器"; exit 0; }
a() { "$ADB" -s "$SERIAL" "$@"; }
# -d：模拟器上可能留着更大 versionCode 的测试包，debug 包允许降级覆盖
out=$(a install -r -d "$APK" 2>&1) || { echo "FAIL install on $SERIAL: $(echo "$out" | grep -m1 -E 'Failure|error' || echo "$out" | tail -1)"; exit 1; }
a logcat -c; a shell am force-stop "$PKG"
# 用 am start -W 冷启动：monkey 在 activity 已在栈顶时只投递 intent（result code=3）不起进程，会误判成闪退
act=$(a shell cmd package resolve-activity --brief -c android.intent.category.LAUNCHER "$PKG" | tr -d '\r' | tail -1)
a shell am start -W -n "$act" >/dev/null 2>&1 || a shell monkey -p "$PKG" -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1
sleep 30
crash=$(a logcat -d -b crash | grep -A8 "FATAL EXCEPTION" | grep -A8 "$PKG" | head -12)
pid=$(a shell pidof "$PKG" | tr -d '\r')
if [ -n "$crash" ] || [ -z "$pid" ]; then echo "FAIL launch on $SERIAL"; echo "$crash"; exit 1; fi
echo "OK launch on $SERIAL (pid $pid)"
