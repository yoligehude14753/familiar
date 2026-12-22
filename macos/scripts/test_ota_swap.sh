#!/bin/bash
# 测试 Updater.swift 的替换脚本（swapScript）：新包整份放进去之前不删旧包；放不进去时旧包原样留着、记下失败、打开旧包。
# 策略：从 Updater.swift 里取出 swapScript 原文，在临时目录里造假的 .app 跑；codesign / open / xattr 用 PATH 里的桩代替。
# 用法：macos/scripts/test_ota_swap.sh
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SRC="$SCRIPT_DIR/../Sources/PamMac/Updater.swift"
SANDBOX="$(mktemp -d)"
trap 'chmod -R u+w "$SANDBOX" 2>/dev/null; rm -rf "$SANDBOX"' EXIT

PASS=0; FAIL=0
ok()   { echo "  ✓ $*"; PASS=$(( PASS + 1 )); }
fail() { echo "  ✗ $*" >&2; FAIL=$(( FAIL + 1 )); }
check() { if eval "$2"; then ok "$1"; else fail "$1"; fi }

# swapScript = """ 到下一行单独的 """ 之间，去掉 4 格缩进，Swift 的 \\ 还原成 \
awk '/static let swapScript = """/{on=1; next} on && /^    """$/{exit} on' "$SRC" | sed -e 's/^    //' -e 's/\\\\$/\\/' > "$SANDBOX/swap.sh"
grep -q 'kill -0' "$SANDBOX/swap.sh" || { echo "取不到 swapScript"; exit 1; }

BIN="$SANDBOX/bin"; mkdir -p "$BIN"
printf '#!/bin/sh\n[ -f "$4/Contents/bad" ] && exit 1\nexit 0\n' > "$BIN/codesign"   # 包里放 bad 当签名坏了
printf '#!/bin/sh\necho "$1" > "%s/opened"\n' "$SANDBOX" > "$BIN/open"
printf '#!/bin/sh\nexit 0\n' > "$BIN/xattr"
chmod +x "$BIN"/*

true & DEAD=$!; wait $DEAD  # 已经退出的 pid：脚本不用等

mkapp() { mkdir -p "$1/Contents"; echo "$2" > "$1/Contents/version"; }
run() { rm -f "$SANDBOX/opened"; PATH="$BIN:$PATH" /bin/sh "$SANDBOX/swap.sh" "$DEAD" "$1" "$2" "$3" 501 "$SANDBOX/result"; }

echo "=== 1：同名替换成功 ==="
T="$SANDBOX/t1"; mkdir -p "$T/apps" "$T/work"
mkapp "$T/apps/Familiar.app" old; mkapp "$T/work/Familiar.app" new
run "$T/work/Familiar.app" "$T/apps/Familiar.app" "$T/apps/Familiar.app"
check "目标是新包" '[ "$(cat "$T/apps/Familiar.app/Contents/version")" = new ]'
check "没留 .old / .new" '[ ! -e "$T/apps/Familiar.app.old" ] && [ ! -e "$T/apps/Familiar.app.new" ]'
check "下载的新包删掉了" '[ ! -e "$T/work/Familiar.app" ]'
check "没有失败记录" '[ ! -e "$SANDBOX/result" ]'
check "打开的是新包" '[ "$(cat "$SANDBOX/opened")" = "$T/apps/Familiar.app" ]'

echo "=== 2：改名替换成功，旧名字的包装好后才删 ==="
T="$SANDBOX/t2"; mkdir -p "$T/apps" "$T/work"
mkapp "$T/apps/Muse Personal.app" old; mkapp "$T/work/Familiar.app" new
run "$T/work/Familiar.app" "$T/apps/Muse Personal.app" "$T/apps/Familiar.app"
check "新名字是新包" '[ "$(cat "$T/apps/Familiar.app/Contents/version")" = new ]'
check "旧名字的包删了" '[ ! -e "$T/apps/Muse Personal.app" ]'

echo "=== 3：新包验签不过：旧包不动、记下失败、打开旧包 ==="
T="$SANDBOX/t3"; mkdir -p "$T/apps" "$T/work"
mkapp "$T/apps/Familiar.app" old; mkapp "$T/work/Familiar.app" new; touch "$T/work/Familiar.app/Contents/bad"
run "$T/work/Familiar.app" "$T/apps/Familiar.app" "$T/apps/Familiar.app"
check "旧包还在" '[ "$(cat "$T/apps/Familiar.app/Contents/version")" = old ]'
check "没留 .old / .new" '[ ! -e "$T/apps/Familiar.app.old" ] && [ ! -e "$T/apps/Familiar.app.new" ]'
check "记下了要装的 build" '[ "$(cat "$SANDBOX/result")" = 501 ]'
check "打开的是旧包" '[ "$(cat "$SANDBOX/opened")" = "$T/apps/Familiar.app" ]'

echo "=== 4：文件夹写不进：旧包不动、记下失败、打开旧包（改名场景下旧名字的包也不删） ==="
T="$SANDBOX/t4"; mkdir -p "$T/apps" "$T/work"
mkapp "$T/apps/Muse Personal.app" old; mkapp "$T/work/Familiar.app" new
chmod a-w "$T/apps"
run "$T/work/Familiar.app" "$T/apps/Muse Personal.app" "$T/apps/Familiar.app" 2>/dev/null
chmod u+w "$T/apps"
check "旧包还在" '[ "$(cat "$T/apps/Muse Personal.app/Contents/version")" = old ]'
check "没放进半截新包" '[ ! -e "$T/apps/Familiar.app" ] && [ ! -e "$T/apps/Familiar.app.new" ]'
check "记下了失败" '[ "$(cat "$SANDBOX/result")" = 501 ]'
check "打开的是旧包" '[ "$(cat "$SANDBOX/opened")" = "$T/apps/Muse Personal.app" ]'

echo "=== 5：上次的失败记录在成功后清掉 ==="
T="$SANDBOX/t5"; mkdir -p "$T/apps" "$T/work"
mkapp "$T/apps/Familiar.app" old; mkapp "$T/work/Familiar.app" new; echo 400 > "$SANDBOX/result"
run "$T/work/Familiar.app" "$T/apps/Familiar.app" "$T/apps/Familiar.app"
check "失败记录删了" '[ ! -e "$SANDBOX/result" ]'

echo ""
echo "通过 ${PASS}，失败 ${FAIL}"
[ "$FAIL" -eq 0 ]
