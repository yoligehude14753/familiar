#!/bin/bash
# Wave 5 T2 real-device smoke for Android Option A (React WebView shell).
# Usage: bash android/scripts/e2e_webview_shell.sh [debug-apk]
# Requires adb (defaults to $ANDROID_HOME/platform-tools/adb, then PATH) and a debug build
# (assembleCnDebug / assembleGlobalDebug) with web/dist staged by syncWebAssets.
# This script never touches production hosts/ports; point PAM_CORE_URL at an isolated Core.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ADB="${ADB:-}"
if [ -z "$ADB" ]; then
  for cand in "${ANDROID_HOME:-}/platform-tools/adb" "/home/ai/android-build/sdk/platform-tools/adb" "$(command -v adb || true)"; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then ADB="$cand"; break; fi
  done
fi
[ -n "$ADB" ] || { echo "adb not found (set ADB=... or ANDROID_HOME)" >&2; exit 2; }
APK="${1:-}"
if [ -z "$APK" ]; then
  APK="$(ls -1t "$ROOT"/android/app/build/outputs/apk/*/debug/*.apk 2>/dev/null | head -1 || true)"
fi
[ -n "$APK" ] && [ -f "$APK" ] || { echo "debug APK not found; run ./gradlew :app:assembleCnDebug first" >&2; exit 2; }
PKG="${PAM_PACKAGE:-dev.yoli.pam}"
"$ADB" get-state >/dev/null
echo "== install $APK"
"$ADB" install -r "$APK" >/dev/null
"$ADB" logcat -c
"$ADB" shell am force-stop "$PKG" || true
"$ADB" shell am start -n "$PKG/dev.yoli.pam.MainActivity" >/dev/null
sleep 6
echo "== foreground activity"
"$ADB" shell dumpsys activity activities | grep -E "mResumedActivity|topResumedActivity" | head -3
echo "== WebView shell / service log"
"$ADB" logcat -d -s PamWebView:* ActivityManager:I | tail -40 || true
echo "== asset staging checks (host side)"
for d in "$ROOT/web/dist/index.html" "$ROOT/web/dist/version.json"; do
  [ -f "$d" ] || echo "note: $d not present on host (CI may omit web assets)" >&2
done
echo "Manual checks per blueprint §T2 E2E:"
echo " 1) FirstOpen in WebView joins isolated Core; devices.list shows platform=android; only one native WS."
echo " 2) IME / back gesture / file chooser upload / mic prompt / notification action / rotation."
echo " 3) phone.use / phone.task still works with FGS in background (MainScaffold unreachable)."
echo " 4) Settings logout: localStorage['pam.boot.v1'] gone, SecureStore session/device_secret cleared, participant key preserved."
