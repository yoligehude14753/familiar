#!/bin/bash
# 干什么：跨会话通信（session_comm）的 Android 截图，对照 Figma「7 跨会话通信」：起本机临时 Core（假模型、/tmp 数据）→ 起 ChubV2Shots → 打 -PpamCoreUrl 的 debug 包装上 → 截 6 张 → 收尾。
# 怎么跑：在仓库根目录 ~/Documents/pam-muse-ref/tools/emu_slot.sh bash android/scripts/shots_session_comm.sh   （拿到模拟器锁才开始，跑完自动释放）
# 需要：Android SDK（~/Library/Android/sdk）、Android Studio 自带 JBR、uv。只连 http://10.0.2.2:18810（本机临时 Core），不连 heyi；不动 Medium_Phone。
set -euo pipefail

AVD=${AVD:-ChubV2Shots}
PORT=${CORE_PORT:-18810}
DATA=${DATA:-/tmp/pam-comm-shots}
PKG=dev.yoli.pam
SDK=${ANDROID_SDK:-$HOME/Library/Android/sdk}
export JAVA_HOME=${JAVA_HOME:-"/Applications/Android Studio.app/Contents/jbr/Contents/Home"}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/android/screenshots/session_comm
ADB="$SDK/platform-tools/adb"
CORE_PID=""; STARTED_EMU=0; SERIAL=""

log() { echo "[shots] $*" >&2; }
adbs() { "$ADB" -s "${SERIAL}" "$@"; }

cleanup() {
  [ -n "$CORE_PID" ] && kill "$CORE_PID" 2>/dev/null || true
  rm -rf "${DATA}"
  if [ "$STARTED_EMU" = 1 ] && [ -n "${SERIAL}" ]; then adbs emu kill >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

# 冷启动后 System UI 常弹「isn't responding」：点 Wait（按 resource-id 找，不靠坐标）
dismiss_anr() {
  local b
  adbs shell uiautomator dump /sdcard/u.xml >/dev/null 2>&1
  b=$(adbs shell cat /sdcard/u.xml | grep -o 'resource-id="android:id/aerr_wait"[^>]*bounds="[^"]*"' | grep -o '\[[0-9]*,[0-9]*\]\[[0-9]*,[0-9]*\]' || true)
  [ -n "$b" ] || return 0
  set -- $(echo "$b" | tr '[],' '   ')
  adbs shell input tap $(( ($1 + $3) / 2 )) $(( ($2 + $4) / 2 ))
  sleep 2; log "关掉了一个 ANR 框"
}
# 点屏上文字（或 content-desc）所在控件的中心；找不到等一下再找，最多 5 次，还没有返回 1
tap() {
  local i
  for i in 1 2 3 4 5; do tap_once "$1" && return 0; dismiss_anr; sleep 2; done
  log "没找到「$1」"; return 1
}
wait_text() {
  local i
  for i in $(seq 1 15); do
    adbs shell uiautomator dump /sdcard/u.xml >/dev/null 2>&1
    adbs shell cat /sdcard/u.xml | grep -q "text=\"$1\"" && return 0
    dismiss_anr; sleep 2
  done
  log "等不到「$1」"; return 1
}
tap_once() {
  adbs shell uiautomator dump /sdcard/u.xml >/dev/null 2>&1
  local b
  b=$(adbs shell cat /sdcard/u.xml | grep -o "\(text\|content-desc\)=\"$1\"[^>]*bounds=\"[^\"]*\"" | head -1 | grep -o '\[[0-9]*,[0-9]*\]\[[0-9]*,[0-9]*\]' || true)
  [ -n "$b" ] || return 1
  set -- $(echo "$b" | tr '[],' '   ')
  adbs shell input tap $(( ($1 + $3) / 2 )) $(( ($2 + $4) / 2 ))
}
shot() { dismiss_anr; adbs exec-out screencap -p > "${OUT}/$1.png"; log "存了 $1.png"; }

start_core() {  # $@ 传给 comm_demo_core.py（--off / --gone）
  [ -n "$CORE_PID" ] && { kill "$CORE_PID" 2>/dev/null || true; sleep 1; }
  rm -rf "${DATA}"
  (cd "$ROOT/core" && exec uv run python scripts/comm_demo_core.py --data "${DATA}" --port "${PORT}" "$@") > /tmp/pam-comm-shots-core.log 2>&1 &
  CORE_PID=$!
  for _ in $(seq 1 40); do curl -sf "http://127.0.0.1:${PORT}/v1/health" >/dev/null && return 0; sleep 0.5; done
  log "临时 Core 没起来"; tail -20 /tmp/pam-comm-shots-core.log >&2; exit 1
}
relaunch() {  # 重开 App：override 包只认临时 Core，旧令牌换不到就免口令重登；不 pm clear，不删别的分支留下的数据
  adbs shell am force-stop "$PKG"
  adbs shell monkey -p "$PKG" -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1
  sleep 8; dismiss_anr
  # 首次引导（新装才有；装过的直接进聊天）
  if tap_once "继续"; then sleep 3; tap_once "Don’t allow" || tap_once "Don't allow" || true; sleep 1; tap "完成" || true; fi
  wait_text "让写周报和查资料那边一起把周报补完"  # 等聊天加载出来（开着、关着都有这一句）
  sleep 1
}

lsof -nP -iTCP:"${PORT}" -sTCP:LISTEN >/dev/null && { log "端口 ${PORT} 已被占用，先停掉占用者"; exit 1; }
mkdir -p "${OUT}"

# 1. 包：只连本机临时 Core
log "打包（-PpamCoreUrl=http://10.0.2.2:${PORT}）"
(cd "$ROOT/android" && ./gradlew --console=plain -q assembleCnDebug -PpamCoreUrl="http://10.0.2.2:${PORT}")
grep -q "CORE_URL_OVERRIDE = \"http://10.0.2.2:${PORT}\"" "$ROOT/android/app/build/generated/source/buildConfig/cn/debug/dev/yoli/pam/BuildConfig.java" \
  || { log "包里的 Core 地址不对，不装"; exit 1; }
APK=$ROOT/android/app/build/outputs/apk/cn/debug/app-cn-debug.apk

# 2. 模拟器：已在跑就复用，没跑就起，谁起的谁关
for s in $("$ADB" devices | awk '/^emulator-/{print $1}'); do
  [ "$("$ADB" -s "$s" emu avd name 2>/dev/null | head -1 | tr -d '\r')" = "${AVD}" ] && SERIAL=$s
done
if [ -z "${SERIAL}" ]; then
  log "起模拟器 ${AVD}"
  "$SDK/emulator/emulator" -avd "${AVD}" -no-window -no-audio -no-snapshot-save -no-boot-anim > /tmp/pam-comm-shots-emu.log 2>&1 &
  STARTED_EMU=1
  for _ in $(seq 1 60); do
    sleep 3
    SERIAL=$("$ADB" devices | awk '/^emulator-/{print $1}' | while read -r s; do
      [ "$("$ADB" -s "$s" emu avd name 2>/dev/null | head -1 | tr -d '\r')" = "${AVD}" ] && echo "$s"; done | head -1)
    [ -n "${SERIAL}" ] && break
  done
  [ -n "${SERIAL}" ] || { log "模拟器没起来"; exit 1; }
fi
for _ in $(seq 1 80); do [ "$(adbs shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ] && break; sleep 3; done
log "装包到 ${SERIAL}"
adbs install -r "$APK" >/dev/null

# 3. 截图：模块开着
start_core
relaunch
shot 01-group-collapsed
tap "3 条会话间消息"; sleep 2; shot 02-group-expanded
tap "会话信息"; sleep 3; shot 03-info-panel
tap "写周报"; sleep 3; shot 04-open-from-panel

# 来源会话已删
start_core --gone
relaunch
tap "3 条会话间消息"; sleep 2
tap "来自 查资料"; sleep 1.2; shot 05-source-deleted

# 模块关着
start_core --off
relaunch
shot 06-module-off
log "完成：${OUT}"
