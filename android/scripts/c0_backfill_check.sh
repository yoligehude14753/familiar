#!/bin/bash
# 干什么：C0-2 端到端核对——模拟器上装 debug 包连本机临时 Core，往系统通讯录 / 日历各塞几条，授权后启动 App，
#        看手机首次回填是否把它们写进 Core 的 observations（android.contacts / android.calendar）。不截图。
# 怎么跑（仓库根目录）：先打包 cd android && ./gradlew assembleCnDebug -PpamCoreUrl=http://10.0.2.2:18872（重构建要走构建锁），
#        再 ~/Documents/pam-muse-ref/tools/emu_slot.sh bash android/scripts/c0_backfill_check.sh
# 需要：Android SDK、uv、sqlite3；临时 Core 数据目录 /tmp/pam-c0-2-core（每次重建），只连 CORE_PORT，不连任何线上 Core。
set -euo pipefail

AVD=${AVD:-ChubV2Shots}
CORE_PORT=${CORE_PORT:-18872}
PKG=dev.yoli.pam
SDK=${ANDROID_SDK:-$HOME/Library/Android/sdk}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
APK=${APK:-$ROOT/android/app/build/outputs/apk/cn/debug/app-cn-debug.apk}
ADB="$SDK/platform-tools/adb"
CORE_HOME=/tmp/pam-c0-2-core
STARTED_EMU=0; SERIAL=""; CORE_PID=""
NC=${NC:-3}; NE=${NE:-2}

log() { echo "[c0-2] $*" >&2; }
adbs() { "$ADB" -s "${SERIAL}" "$@"; }
cleanup() {
  [ -n "$CORE_PID" ] && kill "$CORE_PID" 2>/dev/null || true
  if [ -n "${SERIAL}" ] && [ "$STARTED_EMU" = 1 ]; then adbs emu kill >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT

grep -q "CORE_URL_OVERRIDE = \"http://10.0.2.2:${CORE_PORT}\"" "$ROOT/android/app/build/generated/source/buildConfig/cn/debug/dev/yoli/pam/BuildConfig.java" \
  || { log "包里的 Core 地址不是 10.0.2.2:${CORE_PORT}，先按说明打包"; exit 1; }

# 1. 临时 Core：phone 模块打开（device.data 归它），ingest 默认开
rm -rf "$CORE_HOME"; mkdir -p "$CORE_HOME"
(cd "$ROOT/core" && PAM_HOME="$CORE_HOME" uv run python -c "from pam.conf.config import load_config; load_config()" >/dev/null)
sed -i '' 's/^\[modules\]$/[modules]\nphone = true/' "$CORE_HOME/config.toml"
(cd "$ROOT/core" && PAM_HOME="$CORE_HOME" nice -n 15 uv run pam serve --host 127.0.0.1 --port "$CORE_PORT" > /tmp/pam-c0-2-core.log 2>&1) &
CORE_PID=$!
for _ in $(seq 1 60); do curl -sf "http://127.0.0.1:${CORE_PORT}/v1/health" >/dev/null && break; sleep 2; done
curl -sf "http://127.0.0.1:${CORE_PORT}/v1/health" >/dev/null || { log "临时 Core 没起来，看 /tmp/pam-c0-2-core.log"; exit 1; }

# 2. 模拟器：只认 $AVD；已在跑就复用，没跑就起，谁起的谁关
for s in $("$ADB" devices | awk '/^emulator-/{print $1}'); do
  [ "$("$ADB" -s "$s" emu avd name 2>/dev/null | head -1 | tr -d '\r')" = "${AVD}" ] && SERIAL=$s
done
if [ -z "${SERIAL}" ]; then
  log "起模拟器 ${AVD}"
  "$SDK/emulator/emulator" -avd "${AVD}" -no-window -no-audio -no-snapshot-save -no-boot-anim > /tmp/pam-c0-2-emu.log 2>&1 &
  STARTED_EMU=1
  for _ in $(seq 1 80); do
    sleep 3
    SERIAL=$("$ADB" devices | awk '/^emulator-/{print $1}' | while read -r s; do
      [ "$("$ADB" -s "$s" emu avd name 2>/dev/null | head -1 | tr -d '\r')" = "${AVD}" ] && echo "$s"; done | head -1 || true)
    [ -n "${SERIAL}" ] && break
  done
  [ -n "${SERIAL}" ] || { log "模拟器没起来"; exit 1; }
fi
for _ in $(seq 1 100); do [ "$(adbs shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ] && break; sleep 3; done
log "设备 ${SERIAL}"

# 3. 装包、预授权（通讯录 / 日历读写，便于塞测试数据）、跳过首启引导
adbs uninstall "$PKG" >/dev/null 2>&1 || true
adbs install -r "$APK" >/dev/null
for p in READ_CONTACTS WRITE_CONTACTS READ_CALENDAR WRITE_CALENDAR POST_NOTIFICATIONS; do adbs shell pm grant "$PKG" "android.permission.$p" || true; done
printf '<?xml version="1.0" encoding="utf-8" standalone="yes" ?>\n<map>\n    <boolean name="onboarded" value="true" />\n</map>\n' > /tmp/pam-c0-2-plain.xml
adbs push /tmp/pam-c0-2-plain.xml /data/local/tmp/pam_plain.xml >/dev/null
adbs shell run-as "$PKG" mkdir -p shared_prefs
adbs shell run-as "$PKG" cp /data/local/tmp/pam_plain.xml shared_prefs/pam_plain.xml

# 4. 塞测试数据：NC 个联系人、本地日历上 NE 个事件（今天起每天一个）
TAG="c0chk$(date +%s)"
for i in $(seq 1 "$NC"); do
  adbs shell content insert --uri content://com.android.contacts/raw_contacts --bind account_type:n: --bind account_name:n: >/dev/null
  RID=$(adbs shell content query --uri content://com.android.contacts/raw_contacts --projection _id --sort "'_id DESC'" | head -1 | sed -E 's/.*_id=([0-9]+).*/\1/' | tr -d '\r')
  adbs shell content insert --uri content://com.android.contacts/data --bind raw_contact_id:i:"$RID" --bind mimetype:s:vnd.android.cursor.item/name --bind data1:s:"${TAG}_person_$i" >/dev/null
  adbs shell content insert --uri content://com.android.contacts/data --bind raw_contact_id:i:"$RID" --bind mimetype:s:vnd.android.cursor.item/phone_v2 --bind data1:s:"1380013800$i" --bind data2:i:2 >/dev/null
done
adbs shell "content insert --uri 'content://com.android.calendar/calendars?caller_is_syncadapter=true&account_name=${TAG}&account_type=LOCAL' --bind account_name:s:${TAG} --bind account_type:s:LOCAL --bind name:s:${TAG} --bind calendar_displayName:s:${TAG} --bind calendar_access_level:i:700 --bind ownerAccount:s:${TAG} --bind visible:i:1 --bind sync_events:i:1" >/dev/null
CID=$(adbs shell content query --uri content://com.android.calendar/calendars --projection _id:name | grep "name=${TAG}" | sed -E 's/.*_id=([0-9]+).*/\1/' | tr -d '\r')
NOW=$(( $(date +%s) * 1000 ))
for i in $(seq 1 "$NE"); do
  S=$(( NOW + i * 86400000 )); E=$(( S + 3600000 ))
  adbs shell content insert --uri content://com.android.calendar/events --bind calendar_id:i:"$CID" --bind title:s:"${TAG}_event_$i" --bind dtstart:l:"$S" --bind dtend:l:"$E" --bind eventTimezone:s:UTC >/dev/null
done
log "塞了 ${NC} 个联系人、${NE} 个日程（标记 ${TAG}，日历 ${CID}）"

# 5. 启动 App，等回填进 Core
adbs shell am start -n "$PKG/.MainActivity" >/dev/null
DB=$(find "$CORE_HOME" -name pam.db | head -1)
q() { sqlite3 "$DB" "$1" 2>/dev/null || echo 0; }
for _ in $(seq 1 90); do
  [ -n "$DB" ] || DB=$(find "$CORE_HOME" -name pam.db | head -1)
  c=$(q "SELECT COUNT(*) FROM observations WHERE source='android.contacts' AND text LIKE '%${TAG}_person_%'")
  e=$(q "SELECT COUNT(*) FROM observations WHERE source='android.calendar' AND text LIKE '%${TAG}_event_%'")
  [ "${c:-0}" -ge "$NC" ] && [ "${e:-0}" -ge "$NE" ] && break
  sleep 3
done
log "observations 按源："; sqlite3 -header -column "$DB" "SELECT source, COUNT(*) AS n FROM observations GROUP BY source" >&2 || true
log "ingest_sources："; sqlite3 -header -column "$DB" "SELECT source, permission, items_count, cursor FROM ingest_sources WHERE source IN ('android.contacts','android.calendar')" >&2 || true
log "样例："; sqlite3 "$DB" "SELECT source, text FROM observations WHERE text LIKE '%${TAG}%' LIMIT 5" >&2 || true
echo "contacts=${c:-0}/$NC calendar=${e:-0}/$NE"
[ "${c:-0}" -ge "$NC" ] && [ "${e:-0}" -ge "$NE" ] || { log "回填没到齐；Core 日志 /tmp/pam-c0-2-core.log"; adbs logcat -d -s PamDataBackfill:W PamDataSources:W | tail -20 >&2 || true; exit 1; }
log "通过"
