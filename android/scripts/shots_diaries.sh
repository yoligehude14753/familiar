#!/bin/bash
# 干什么：日记页（ui/DiariesScreen.kt）的 Android 截图：列表、触底加载、详情、写今天进行中 / 完成，以及模块关着时的抽屉和深链，存 android/screenshots/diaries/。
# 怎么跑：仓库根目录 ~/Documents/pam-muse-ref/tools/emu_slot.sh bash android/scripts/shots_diaries.sh
# 需要：Android SDK、Android Studio 自带 JBR、uv；脚本自己起 android/mock/mock_core.py（只监听 127.0.0.1，模拟器经 10.0.2.2），不连 heyi。
set -euo pipefail

AVD=${AVD:-ChubV2Shots}
CORE_PORT=${CORE_PORT:-18893}
PKG=dev.yoli.pam
SDK=${ANDROID_SDK:-$HOME/Library/Android/sdk}
export JAVA_HOME=${JAVA_HOME:-"/Applications/Android Studio.app/Contents/jbr/Contents/Home"}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/android/screenshots/diaries
ADB="$SDK/platform-tools/adb"
APKDIR=/tmp/pam-diaries-shots-apk
STARTED_EMU=0; SERIAL=""; MOCK=""

log() { echo "[shots] $*" >&2; }
adbs() { "$ADB" -s "${SERIAL}" "$@"; }

cleanup() {
  [ -n "$MOCK" ] && kill "$MOCK" 2>/dev/null || true
  if [ -n "${SERIAL}" ]; then
    [ "$STARTED_EMU" = 1 ] && { adbs emu kill >/dev/null 2>&1 || true; }
  fi
  rm -rf "$APKDIR"
}
trap cleanup EXIT

dismiss_anr() {
  local b
  adbs shell uiautomator dump /sdcard/u.xml >/dev/null 2>&1 || return 0
  b=$(adbs shell cat /sdcard/u.xml 2>/dev/null | grep -o 'resource-id="android:id/aerr_wait"[^>]*bounds="[^"]*"' | grep -o '\[[0-9]*,[0-9]*\]\[[0-9]*,[0-9]*\]' || true)
  [ -n "$b" ] || return 0
  set -- $(echo "$b" | tr '[],' '   ')
  adbs shell input tap $(( ($1 + $3) / 2 )) $(( ($2 + $4) / 2 ))
  sleep 2
}
tap_text() {
  adbs shell uiautomator dump /sdcard/u.xml >/dev/null 2>&1 || return 1
  local b
  b=$(adbs shell cat /sdcard/u.xml 2>/dev/null | grep -o "\(text\|content-desc\)=\"$1\"[^>]*bounds=\"[^\"]*\"" | head -1 | grep -o '\[[0-9]*,[0-9]*\]\[[0-9]*,[0-9]*\]' || true)
  [ -n "$b" ] || { log "点不到「$1」"; return 1; }
  set -- $(echo "$b" | tr '[],' '   ')
  adbs shell input tap $(( ($1 + $3) / 2 )) $(( ($2 + $4) / 2 ))
}
has_text() { dismiss_anr; adbs shell uiautomator dump /sdcard/u.xml >/dev/null 2>&1; adbs shell cat /sdcard/u.xml 2>/dev/null | grep -q "\(text\|content-desc\)=\"$1\""; }
wait_text() {
  local i
  for i in $(seq 1 "${2:-30}"); do has_text "$1" && return 0; sleep 1; done
  log "等不到「$1」"; return 1
}
shot() { dismiss_anr; adbs exec-out screencap -p > "${OUT}/$1.png"; log "存了 $1.png"; }

mock() {  # $@ 额外参数；每次重起，日记回到初始数据
  [ -n "$MOCK" ] && { kill "$MOCK" 2>/dev/null || true; sleep 1; }
  (cd "$ROOT" && uv run --with aiohttp==3.13.2 python android/mock/mock_core.py --port "$CORE_PORT" --passphrase "" "$@") >/tmp/pam-diaries-mock.log 2>&1 &
  MOCK=$!
  for _ in $(seq 1 30); do curl -sf "http://127.0.0.1:${CORE_PORT}/v1/health" >/dev/null && return 0; sleep 1; done
  log "mock 没起来"; exit 1
}
open_tab() { adbs shell am force-stop "$PKG"; adbs shell am start -n "$PKG/.MainActivity" --es tab "$1" >/dev/null; }

rm -rf "$OUT" "$APKDIR"; mkdir -p "$OUT" "$APKDIR"
mock
log "打包"
(cd "$ROOT/android" && ./gradlew --console=plain -q assembleCnDebug -PpamCoreUrl="http://10.0.2.2:${CORE_PORT}" -PpamBuild=$(( ($(git log -1 --format=%ct) - 1767225600) / 60 )))
cp "$ROOT/android/app/build/outputs/apk/cn/debug/app-cn-debug.apk" "$APKDIR/app.apk"

for s in $("$ADB" devices | awk '/^emulator-/{print $1}'); do
  [ "$("$ADB" -s "$s" emu avd name 2>/dev/null | head -1 | tr -d '\r')" = "${AVD}" ] && SERIAL=$s
done
if [ -z "${SERIAL}" ]; then
  log "起模拟器 ${AVD}"
  "$SDK/emulator/emulator" -avd "${AVD}" -no-window -no-audio -no-snapshot-save -no-boot-anim > /tmp/pam-diaries-shots-emu.log 2>&1 &
  STARTED_EMU=1
  for _ in $(seq 1 60); do
    sleep 3
    SERIAL=$("$ADB" devices | awk '/^emulator-/{print $1}' | while read -r s; do
      [ "$("$ADB" -s "$s" emu avd name 2>/dev/null | head -1 | tr -d '\r')" = "${AVD}" ] && echo "$s"; done | head -1 || true)
    [ -n "${SERIAL}" ] && break
  done
  [ -n "${SERIAL}" ] || { log "模拟器没起来"; exit 1; }
fi
for _ in $(seq 1 80); do [ "$(adbs shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ] && break; sleep 3; done
for _ in $(seq 1 10); do sleep 3; dismiss_anr; done
log "设备 ${SERIAL}"

adbs uninstall "$PKG" >/dev/null 2>&1 || true
adbs install -r "$APKDIR/app.apk" >/dev/null
adbs shell pm grant "$PKG" android.permission.POST_NOTIFICATIONS || true
printf '<?xml version="1.0" encoding="utf-8" standalone="yes" ?>\n<map>\n    <boolean name="onboarded" value="true" />\n</map>\n' > "$APKDIR/pam_plain.xml"
adbs push "$APKDIR/pam_plain.xml" /data/local/tmp/pam_plain.xml >/dev/null
adbs shell run-as "$PKG" mkdir -p shared_prefs
adbs shell run-as "$PKG" cp /data/local/tmp/pam_plain.xml shared_prefs/pam_plain.xml

# 模块开着（mock 不带模块表 = 全开）
open_tab chat; sleep 6
open_tab diaries
wait_text "写今天" 60; sleep 2; shot "list"
for _ in $(seq 1 8); do adbs shell input swipe 540 1900 540 400 250; sleep 0.3; done
sleep 1; shot "list-more"
open_tab diaries; wait_text "写今天" 30; sleep 2
adbs shell input tap 540 900; sleep 2; shot "detail"
adbs shell input keyevent KEYCODE_BACK; sleep 1
tap_text "写今天"; sleep 1; shot "write-progress"
wait_text "今天的日记写好了。" 20; sleep 1; shot "write-done"
tap_text "打开菜单"; sleep 2; shot "drawer-on"
# 模块关着：抽屉里没有「日记」，深链显示「此功能已关闭」
mock --modules-off diaries
open_tab chat; sleep 8
tap_text "打开菜单"; sleep 2; shot "drawer-off"
open_tab diaries; wait_text "此功能已关闭" 30; sleep 1; shot "deeplink-off"
log "完成：${OUT}"; ls -1 "$OUT" >&2
