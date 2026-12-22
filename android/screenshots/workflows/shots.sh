#!/bin/bash
# 截工作流的 Android 画面（对照 Figma「9 工作流」370:29），图存到本目录。整段流程：起本机临时 Core + 造数据 → 构建指向它的 debug 包 → 起模拟器装包 → 截图 → 关模拟器和 Core。
# 怎么跑（在仓库根）：~/Documents/pam-muse-ref/tools/emu_slot.sh bash android/screenshots/workflows/shots.sh   （拿到模拟器锁才执行；不连 heyi）
# 需要：Android SDK、Android Studio 自带 JBR、core 的 uv 环境；AVD 用 ChubV2Shots（不碰 Medium_Phone）。参数改下面几行。
set -u
SERIAL=""; CORE_PID=""
AVD=${AVD:-ChubV2Shots}
PORT=${PORT:-18897}
HOME_DIR=${HOME_DIR:-/tmp/wf-shot-android}
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
OUT="$ROOT/android/screenshots/workflows"
SDK=~/Library/Android/sdk
ADB=$SDK/platform-tools/adb
export JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home"
UI="python3 $OUT/ui.py"
shot() { $ADB exec-out screencap -p > "$OUT/$1.png" && echo "截图 $1"; }

cleanup() {
  [ -n "${SERIAL:-}" ] && $ADB -s "$SERIAL" emu kill >/dev/null 2>&1
  [ -n "${CORE_PID:-}" ] && kill "$CORE_PID" 2>/dev/null
}
trap cleanup EXIT

# 1. 本机临时 Core（打开 workflows 模块）+ 造数据
rm -rf "$HOME_DIR" && mkdir -p "$HOME_DIR"
cd "$ROOT/core"
uv run python -c "from pam.conf.config import load_config; load_config('$HOME_DIR')"
python3 - "$HOME_DIR/config.toml" <<'EOF'
import re, sys
p = sys.argv[1]; s = open(p).read()
s = re.sub(r'(?m)^\[modules\]\n', '[modules]\nworkflows = true\n', s, count=1)
open(p, 'w').write(s)
EOF
PAM_HOME="$HOME_DIR" uv run pam serve --host 127.0.0.1 --port "$PORT" --no-scheduler > "$HOME_DIR/serve.log" 2>&1 &
CORE_PID=$!
sleep 6
PAM_HOME="$HOME_DIR" uv run python "$ROOT/prototype/figma-js/collab/workflows/seed_screens.py" || exit 1

# 2. 指向这个 Core 的 debug 包（-PpamCoreUrl：只连这一个地址）
cd "$ROOT/android"
~/Documents/pam-muse-ref/tools/gradle_slot.sh assembleCnDebug -PpamCoreUrl=http://10.0.2.2:$PORT | grep -E '^e:|BUILD' || exit 1

# 3. 模拟器
before=$($ADB devices | awk 'NR>1 && $1 ~ /^emulator-/ {print $1}')
nohup $SDK/emulator/emulator -avd "$AVD" -no-window -no-audio -no-snapshot-save -gpu swiftshader_indirect > "$HOME_DIR/emu.log" 2>&1 &
for i in $(seq 60); do
  SERIAL=$(comm -13 <(echo "$before" | sort) <($ADB devices | awk 'NR>1 && $1 ~ /^emulator-/ {print $1}' | sort) | head -1)
  [ -n "$SERIAL" ] && break; sleep 2
done
export ANDROID_SERIAL=$SERIAL
$ADB wait-for-device
for i in $(seq 90); do [ "$($ADB shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ] && break; sleep 3; done
sleep 25  # 冷启动后系统界面要缓一会儿，太早操作会弹「System UI isn't responding」
$UI tap Wait >/dev/null 2>&1
$ADB shell pm clear dev.yoli.pam >/dev/null 2>&1
$ADB install -r app/build/outputs/apk/cn/debug/app-cn-debug.apk | tail -1
$ADB shell pm grant dev.yoli.pam android.permission.POST_NOTIFICATIONS
$ADB shell monkey -p dev.yoli.pam -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1
$UI wait 继续 120 || exit 1
$UI tap 继续; $UI wait 完成 30 && $UI tap 完成
$UI wait 三方对比 60 || exit 1; sleep 2

# 4. 聊天里的卡（最新在下：审批卡 → 已停止 → 失败 → 完成 → 运行中）
$UI has 始终允许这个工作流 && shot W6-审批卡-已存工作流
$UI has 你停止了这次运行 --contains --scroll 3 --up && shot W4-运行卡-已停止
$UI has 结果两次都不符合要求的格式 --contains --scroll 3 --up && shot W3-运行卡-失败
$UI has 已完成 --scroll 3 --up && shot W2-运行卡-完成
$UI has 运行中 --scroll 3 --up && shot W1-运行卡-运行中
# 5. 抽屉 → 工作流页 → 参数框
$ADB shell input tap 100 145; sleep 2; shot P1-抽屉入口
$UI tap 工作流; sleep 3; shot P2-工作流页
$UI tap 运行…; sleep 2; shot P5-参数框
$ADB shell input keyevent KEYCODE_BACK; sleep 2
# 6. 运行详情：运行中 → 子 agent 会话；失败；已停止
$UI tap 运行中 --contains; sleep 3; shot P6-运行详情-运行中
$UI tap A; sleep 3; shot P9-子agent会话-只读
$ADB shell input keyevent KEYCODE_BACK; sleep 2; $ADB shell input keyevent KEYCODE_BACK; sleep 2
$UI tap 失败 --contains; sleep 3; shot P7-运行详情-失败
$ADB shell input keyevent KEYCODE_BACK; sleep 2
$UI tap 已停止 --contains; sleep 3; shot P8-运行详情-已停止
echo 完成
