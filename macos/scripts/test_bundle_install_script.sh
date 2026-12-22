#!/bin/bash
# 测试打包相关的两处脚本逻辑（都只 source 函数，不编译、不打包、不访问网络）：
#   1. build_app.sh 的 copy_install_core：核对两处资源入口与配置档绑定，不安装。
#   2. build_app.sh 的二进制缓存锁 / 缓存裁剪：抢占形状、回收死锁（无 pid、进程没了、pid 被复用）、活锁不抢、等锁超时、
#      裁剪跳过 .lock 与正在用的 KEY。
#   3. package_core.sh 的 copy_web：英文包（PAM_LOCALE=en）的 Core/web 必须来自 web/dist-en，缺 dist-en 直接失败。
# 用法：macos/scripts/test_bundle_install_script.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_ROOT="$(cd "$ROOT/.." && pwd)"

# 直接 source，拿 copy_install_core 函数定义
# shellcheck source=build_app.sh
source "$SCRIPT_DIR/build_app.sh"
unset FAMILIAR_PROFILE_JSON

PASS=0; FAIL=0
ok()   { echo "  ✓ $*"; PASS=$(( PASS + 1 )); }
fail() { echo "  ✗ $*" >&2; FAIL=$(( FAIL + 1 )); }

SANDBOX="$(mktemp -d)"
trap 'rm -rf "$SANDBOX"' EXIT

# run_with_timeout <秒> <命令...>：超过秒数就 kill -9（退出码 137），用来断言"没有忙等挂死"（macOS 没有 /usr/bin/timeout）
run_with_timeout() {
  local secs="$1" pid wd rc file fired
  shift
  file="$(mktemp "$SANDBOX/timeout.XXXXXX")"
  "$@" >"$file" 2>&1 &
  pid=$!
  # 看门狗的 fd 要切断：否则 $(...) 会一直等它的 sleep 结束才拿到输出（整个测试白等 5 秒）
  ( sleep "$secs"; : >"$file.fired"; kill -9 "$pid" 2>/dev/null ) >/dev/null 2>&1 </dev/null &
  wd=$!
  if wait "$pid"; then rc=0; else rc=$?; fi
  kill "$wd" 2>/dev/null || true   # 不等看门狗退出（它会带着 sleep 再活几秒，无害）
  cat "$file"
  [ ! -e "$file.fired" ] || rc=137
  return "$rc"
}

# ── 测试 1：源文件不存在时不报错，bundle 里无该文件 ─────
echo "=== 测试 1：源文件缺失时，函数不报错（exit 0）==="
T1="$SANDBOX/t1"; mkdir -p "$T1/app" "$T1/core"
if output="$(copy_install_core "$T1/app" "$T1/core" 2>&1)"; then
  ok "函数 exit 0（源文件不存在时不失败）"
else
  fail "函数异常退出（exit $?）"
fi
echo "$output" | grep -q "警告" && ok "打印了警告信息" || fail "未见警告信息（output: ${output}）"
if [ ! -f "$T1/app/Contents/Resources/own_machine/install_core.sh" ]; then
  ok "bundle 里没有 install_core.sh（符合预期）"
else
  fail "bundle 里意外出现了 install_core.sh"
fi

# ── 测试 2：源文件存在时，文件被复制且权限 0755 ─────────
echo ""
echo "=== 测试 2：源文件存在时，文件被复制且权限 0755 ==="
T2="$SANDBOX/t2"; mkdir -p "$T2/app" "$T2/core"
cat >"$T2/core/install_core.sh" <<'SH'
#!/bin/bash
echo "fake install_core"
SH
chmod 0644 "$T2/core/install_core.sh"   # 故意 644，验证函数改成 755

copy_install_core "$T2/app" "$T2/core" 2>&1
DST="$T2/app/Contents/Resources/own_machine/install_core.sh"
if [ -f "$DST" ]; then
  ok "install_core.sh 已出现在 bundle 里"
else
  fail "install_core.sh 不在 bundle 里（路径：${DST}）"
fi
# GNU stat 的 -f 是「显示文件系统」而不是「指定格式」，`stat -f '%OLp' 文件` 在 Linux 上会把 '%OLp' 当文件、
# 连同目标一起输出成两段文字（断言因此永远不等于 755）。先试 GNU 的 -c，再退回 BSD/macOS 的 -f。
PERM="$(stat -c '%a' "$DST" 2>/dev/null || stat -f '%OLp' "$DST" 2>/dev/null)"
if [ "$PERM" = "755" ]; then
  ok "权限正确：0755"
else
  fail "权限错误：${PERM}（期望 755）"
fi
if diff -q "$T2/core/install_core.sh" "$DST" >/dev/null 2>&1; then
  ok "文件内容与源一致"
else
  fail "文件内容与源不一致"
fi

# ── 测试 3：真实仓库里的 core/scripts/install_core.sh（若存在）──
echo ""
echo "=== 测试 3：真实源文件（若存在）==="
REAL_SRC="$REPO_ROOT/core/scripts/install_core.sh"
if [ -f "$REAL_SRC" ]; then
  T3="$SANDBOX/t3"; mkdir -p "$T3/app"
  copy_install_core "$T3/app" "$REPO_ROOT/core/scripts" 2>&1
  DST3="$T3/app/Contents/Resources/own_machine/install_core.sh"
  [ -f "$DST3" ] && ok "真实文件已打入 bundle" || fail "真实文件未打入 bundle"
  PERM3="$(stat -c '%a' "$DST3" 2>/dev/null || stat -f '%OLp' "$DST3" 2>/dev/null)"
  [ "$PERM3" = "755" ] && ok "真实文件权限 0755" || fail "真实文件权限 $PERM3"
else
  echo "  ⊘ SKIP：core/scripts/install_core.sh 在仓库里尚不存在（符合预期）"
fi

# ── 测试 4：档身份写入两处入口，不复制网络口令 ──────────
for profile in open official-cn official-global internal parallel; do
  T4="$SANDBOX/$profile"; mkdir -p "$T4/app"
  FAMILIAR_OVERLAY_DIR="$REPO_ROOT/profiles/testdata/overlay" python3 "$REPO_ROOT/profiles/compile.py" --profile "$profile" --out "$T4" --quiet
  FAMILIAR_PROFILE_JSON="$T4/$profile.json" copy_install_core "$T4/app" "$REPO_ROOT/core/scripts"
  DST4="$T4/app/Contents/Resources/own_machine/install_core.sh"
  if diff -q "$DST4" "$T4/app/Contents/Resources/install_core.sh" >/dev/null; then ok "$profile 两处入口一致"; else fail "$profile 两处入口不同"; fi
  if python3 -I - "$T4/$profile.json" "$DST4" "$REAL_SRC" <<'PY'
import json, pathlib, subprocess, sys
doc = json.loads(pathlib.Path(sys.argv[1]).read_text())
text = pathlib.Path(sys.argv[2]).read_text()
channel = doc['core']['ota_channel']
if channel:
    assert f'BOOTSTRAP_PROFILE="{doc["id"]}"' in text
    assert f'BOOTSTRAP_CORE_CHANNEL="{channel}"' in text
    expected = pathlib.Path(sys.argv[3]).read_text().replace('BOOTSTRAP_PROFILE=""', f'BOOTSTRAP_PROFILE="{doc["id"]}"').replace('BOOTSTRAP_CORE_CHANNEL=""', f'BOOTSTRAP_CORE_CHANNEL="{channel}"')
    assert text == expected, '除了公开身份字段，不应写入其他档配置或口令'
else:
    result = subprocess.run(['bash', sys.argv[2]], capture_output=True, text=True)
    assert result.returncode == 2 and '未提供远程 Core 安装包' in result.stderr
PY
  then ok "$profile 身份绑定 / 禁止不支持的远程安装"; else fail "$profile 身份绑定错误"; fi
done

# ── 测试 5：英文包的前端来自 web/dist-en，不是中文 web/dist ──────
echo ""
echo "=== 测试 5：英文包托管英文 Web（PAM_LOCALE=en → web/dist-en）==="
# shellcheck source=package_core.sh
source "$SCRIPT_DIR/package_core.sh"
sha() { shasum -a 256 "$1" | awk '{print $1}'; }

WEBFIX="$SANDBOX/webfix"
mkdir -p "$WEBFIX/web/dist/assets" "$WEBFIX/web/dist-en/assets"
printf '<html>中文构建</html>\n' >"$WEBFIX/web/dist/index.html"
printf '<html>english build</html>\n' >"$WEBFIX/web/dist-en/index.html"
printf 'zh\n' >"$WEBFIX/web/dist/assets/app.js"
printf 'en\n' >"$WEBFIX/web/dist-en/assets/app.js"
ZH_INDEX="$(sha "$WEBFIX/web/dist/index.html")"
EN_INDEX="$(sha "$WEBFIX/web/dist-en/index.html")"

copy_web "$WEBFIX" "$SANDBOX/core-zh" zh
if [ "$(sha "$SANDBOX/core-zh/web/index.html" 2>/dev/null || true)" = "$ZH_INDEX" ]; then
  ok "locale=zh：Core/web/index.html 来自 web/dist"
else
  fail "locale=zh：Core/web/index.html 不是 web/dist 的内容"
fi

copy_web "$WEBFIX" "$SANDBOX/core-en" en
EN_GOT="$(sha "$SANDBOX/core-en/web/index.html" 2>/dev/null || true)"
if [ "$EN_GOT" = "$EN_INDEX" ]; then
  ok "locale=en：Core/web/index.html 与 web/dist-en 同哈希"
else
  fail "locale=en：Core/web/index.html 哈希 ${EN_GOT:-缺失}，期望 ${EN_INDEX}"
fi
if [ "$EN_GOT" != "$ZH_INDEX" ]; then
  ok "locale=en：没有拿中文 web/dist 顶替"
else
  fail "locale=en：拿中文 web/dist 顶替了 dist-en"
fi
if [ "$(sha "$SANDBOX/core-en/web/assets/app.js" 2>/dev/null || true)" = "$(sha "$WEBFIX/web/dist-en/assets/app.js")" ]; then
  ok "locale=en：静态资源也来自 web/dist-en"
else
  fail "locale=en：静态资源不是 web/dist-en 的"
fi
if grep -q 'PAM_LOCALE="$LOCALE"' "$SCRIPT_DIR/build_app.sh"; then
  ok "build_app.sh 把 PAM_LOCALE=\$LOCALE 传给 package_core.sh"
else
  fail "build_app.sh 没把 PAM_LOCALE 传给 package_core.sh（英文包会退成中文 Web）"
fi

# dist-en 不存在：必须 exit 2 且报中文错误，不能静默复制中文 Web
NOEN="$SANDBOX/web-noen"; mkdir -p "$NOEN/web/dist"
printf 'zh\n' >"$NOEN/web/dist/index.html"
if err="$(copy_web "$NOEN" "$SANDBOX/core-en-missing" en 2>&1)"; then
  fail "dist-en 缺失时没有失败（静默把中文 Web 装进了英文包？）"
else
  rc=$?
  if [ "$rc" -eq 2 ]; then ok "dist-en 缺失 → exit 2"; else fail "dist-en 缺失 → exit ${rc}（期望 2）"; fi
  case "$err" in
    *"缺少英文前端构建"*) ok "错误信息说明缺英文前端构建" ;;
    *) fail "错误信息不清楚：${err}" ;;
  esac
fi
if [ ! -e "$SANDBOX/core-en-missing/web" ]; then
  ok "失败时没有留下中文 Core/web"
else
  fail "失败时仍写了 Core/web"
fi

# 中文包没有 web/dist：保持原行为（跳过，不报错）
NODIST="$SANDBOX/web-nodist"; mkdir -p "$NODIST/web"
if copy_web "$NODIST" "$SANDBOX/core-nodist" zh 2>&1; then
  ok "中文包缺 web/dist 时跳过（原行为）"
else
  fail "中文包缺 web/dist 时异常退出"
fi
if [ ! -e "$SANDBOX/core-nodist/web" ]; then
  ok "缺 dist 时不建空 Core/web"
else
  fail "缺 dist 时建了 Core/web"
fi

# ── 测试 6：二进制缓存锁（原子抢占、回收死锁、活锁不抢、等锁上限）──
echo ""
echo "=== 测试 6：二进制缓存锁与缓存裁剪 ==="
LOCKROOT="$SANDBOX/lock"; mkdir -p "$LOCKROOT"

# 6a 抢占后的形状：.lock 是普通文件，一创建就带着 pid（没有「有锁无 pid」窗口）；释放后不留东西
acquire_cache_lock "$LOCKROOT"
if [ -f "$LOCKROOT/.lock" ] && [ -z "$(find "$LOCKROOT/.lock" -type d 2>/dev/null)" ] \
   && [ "$(cat "$LOCKROOT/.lock" 2>/dev/null || true)" = "$$" ]; then
  ok "抢占成功：.lock 是文件且 pid 已写好（无「有锁无 pid」窗口）"
else
  fail "抢占后 .lock 形状不对：$(ls -la "$LOCKROOT" | tr '\n' ' ')"
fi
release_cache_lock
if [ ! -e "$LOCKROOT/.lock" ] && [ ! -L "$LOCKROOT/.lock" ] && ! compgen -G "$LOCKROOT/.lock.*" >/dev/null; then
  ok "释放后锁文件清理干净"
else
  fail "释放后残留：$(ls -a "$LOCKROOT" | tr '\n' ' ')"
fi

# 6b 旧形状的死锁：目录里没有 pid（老版本 mkdir 之后被杀）→ 不能永久等
mkdir -p "$LOCKROOT/.lock"
if cache_lock_alive "$LOCKROOT/.lock"; then
  fail "无 pid 的锁被判成还活着（会永久卡在等待）"
else
  ok "无 pid 的旧锁判成死锁"
fi
acquire_cache_lock "$LOCKROOT"
if [ -f "$LOCKROOT/.lock" ] && [ "$(cat "$LOCKROOT/.lock" 2>/dev/null || true)" = "$$" ]; then
  ok "无 pid 的旧锁被回收并抢到"
else
  fail "无 pid 的旧锁没被回收"
fi
release_cache_lock

# 6b2 锁被别人接管后，释放时不能删别人的锁（否则三个人时可能双持锁）
printf '999999\n' >"$LOCKROOT/.lock"
CACHE_LOCK_HELD="$LOCKROOT/.lock"
release_cache_lock
if [ -e "$LOCKROOT/.lock" ] && [ "$(cat "$LOCKROOT/.lock")" = "999999" ]; then
  ok "释放时只删自己的锁，不删别人接管后的锁"
else
  fail "释放时把别人接管的锁删了"
fi
rm -f "$LOCKROOT/.lock"

# 6c pid 指向不存在的进程（被杀 / 重启）→ 死锁；旧形状（目录 + pid 文件）与新形状（pid 文件）都认
mkdir -p "$LOCKROOT/.lock"; printf '999999\n' >"$LOCKROOT/.lock/pid"
if cache_lock_alive "$LOCKROOT/.lock"; then
  fail "进程不存在（旧形状）仍判成活着"
else
  ok "进程不存在的旧形状锁判成死锁"
fi
acquire_cache_lock "$LOCKROOT"
if [ -f "$LOCKROOT/.lock" ] && [ "$(cat "$LOCKROOT/.lock" 2>/dev/null || true)" = "$$" ]; then
  ok "旧形状死锁被回收并抢到"
else
  fail "旧形状死锁没被回收"
fi
release_cache_lock

printf '999999\n' >"$LOCKROOT/.lock"
if cache_lock_alive "$LOCKROOT/.lock"; then
  fail "进程不存在（新形状）仍判成活着"
else
  ok "进程不存在的新形状锁判成死锁"
fi
acquire_cache_lock "$LOCKROOT"
if [ "$(cat "$LOCKROOT/.lock" 2>/dev/null || true)" = "$$" ]; then
  ok "新形状死锁被回收并抢到"
else
  fail "新形状死锁没被回收"
fi
release_cache_lock

# 6d pid 被复用（重启后低位 pid 撞上别的进程；kill -0 会成功）→ 按命令名判成死锁
sleep 30 &
REUSED=$!
printf '%s\n' "$REUSED" >"$LOCKROOT/.lock"
if cache_lock_alive "$LOCKROOT/.lock"; then
  fail "pid 被别的进程（sleep）复用仍判成活着：重启后会永久卡死"
else
  ok "pid 被复用（命令名不是 bash）判成死锁"
fi
acquire_cache_lock "$LOCKROOT"
if [ "$(cat "$LOCKROOT/.lock" 2>/dev/null || true)" = "$$" ]; then
  ok "被复用 pid 的锁被回收并抢到"
else
  fail "被复用 pid 的锁没被回收"
fi
release_cache_lock
kill "$REUSED" 2>/dev/null || true; wait "$REUSED" 2>/dev/null || true

# 6e 真的活着的构建（bash 持锁）：不抢；等满上限 exit 3 并给清除命令
bash -c 'sleep 30; :' &
LIVE=$!
printf '%s\n' "$LIVE" >"$LOCKROOT/.lock"
if cache_lock_alive "$LOCKROOT/.lock"; then
  ok "活着的构建（bash 持锁）判成活着，不抢"
else
  fail "把活着的构建判成死锁：会双持锁"
fi
CACHE_LOCK_TRIES=1; CACHE_LOCK_SLEEP=0
if out="$(acquire_cache_lock "$LOCKROOT" 2>&1)"; then
  fail "抢到了别人正在用的锁"
else
  rc=$?
  if [ "$rc" -eq 3 ]; then ok "等锁超时 → exit 3（不再无限等待）"; else fail "等锁超时 → exit ${rc}（期望 3）"; fi
  case "$out" in
    *"等缓存锁超时"*) ok "超时信息说明在等锁" ;;
    *) fail "超时信息缺失：${out}" ;;
  esac
  case "$out" in
    *"rm -rf"*) ok "超时信息给了可照抄的清除命令" ;;
    *) fail "超时信息没有清除命令：${out}" ;;
  esac
fi
CACHE_LOCK_TRIES=300; CACHE_LOCK_SLEEP=2
if [ "$(cat "$LOCKROOT/.lock" 2>/dev/null || true)" = "$LIVE" ]; then
  ok "超时后没有动别人正在用的锁"
else
  fail "超时后把别人的锁删了"
fi
rm -f "$LOCKROOT/.lock"
kill "$LIVE" 2>/dev/null || true; wait "$LIVE" 2>/dev/null || true

# 6f 裁剪：留 3 份（含正在用的 KEY），跳过 .lock*（含旧版本留下的 .lock.<pid>/），不删正在用的缓存
PRUNE="$SANDBOX/prune"; mkdir -p "$PRUNE"
for d in key-old key-4 key-3 key-2 key-1; do mkdir -p "$PRUNE/$d"; done
touch -t 202001010101 "$PRUNE/key-old"
touch -t 202001010102 "$PRUNE/key-4"
touch -t 202001010103 "$PRUNE/key-3"
touch -t 202001010104 "$PRUNE/key-2"
touch -t 202001010105 "$PRUNE/key-1"   # key-1 最新
printf '%s\n' "$$" >"$PRUNE/.lock"
mkdir -p "$PRUNE/.lock.12345"; printf '%s\n' "12345" >"$PRUNE/.lock.12345/pid"
prune_bin_cache "$PRUNE" key-2          # 假装 key-2 是正在用的缓存（故意不是最新）
if [ -d "$PRUNE/key-1" ] && [ -d "$PRUNE/key-3" ]; then
  ok "裁剪留下最近 2 份旧缓存（共 3 份含当前 KEY）"
else
  fail "裁剪留下的是：$(ls -a "$PRUNE" | tr '\n' ' ')"
fi
if [ -d "$PRUNE/key-2" ]; then
  ok "裁剪没有删正在用的 KEY"
else
  fail "裁剪删了正在用的 KEY"
fi
if [ -e "$PRUNE/.lock" ] && [ -d "$PRUNE/.lock.12345" ]; then
  ok "裁剪跳过 .lock 与旧的 .lock.<pid>/"
else
  fail "裁剪把锁删了：$(ls -a "$PRUNE" | tr '\n' ' ')"
fi
if [ ! -e "$PRUNE/key-4" ] && [ ! -e "$PRUNE/key-old" ]; then
  ok "裁剪删掉了更旧的缓存"
else
  fail "更旧的缓存没删：$(ls -a "$PRUNE" | tr '\n' ' ')"
fi
PRUNE2="$SANDBOX/prune2"; mkdir -p "$PRUNE2/cur"; printf '%s\n' "$$" >"$PRUNE2/.lock"
prune_bin_cache "$PRUNE2" cur
if [ -d "$PRUNE2/cur" ] && [ -e "$PRUNE2/.lock" ]; then
  ok "只有当前缓存时裁剪什么都不删"
else
  fail "空缓存目录被裁坏了：$(ls -a "$PRUNE2" | tr '\n' ' ')"
fi

# 6g 锁判死但删不掉（只读缓存目录）：不能忙等，要按上限 exit 3（看门狗兜底，137 = 忙等挂死）
RO="$SANDBOX/lock-ro"; mkdir -p "$RO"
printf '999999\n' >"$RO/.lock"   # 死 pid：会被判死，但 chmod 之后删不掉
chmod 500 "$RO"
CACHE_LOCK_TRIES=2; CACHE_LOCK_SLEEP=0
if out="$(run_with_timeout 5 acquire_cache_lock "$RO")"; then
  fail "只读缓存目录里居然抢到了锁"
else
  rc=$?
  if [ "$rc" -eq 3 ]; then ok "锁删不掉时按上限 exit 3（不是忙等）"; else fail "锁删不掉时退出码 ${rc}（137 = 忙等挂死，期望 3）"; fi
  case "$out" in
    *"缓存锁删不掉"*) ok "说明了锁删不掉的原因" ;;
    *) fail "没说清为什么拿不到锁：${out}" ;;
  esac
  case "$out" in
    *"rm -rf"*) ok "删不掉时也给了清除提示" ;;
    *) fail "删不掉时没有清除提示：${out}" ;;
  esac
fi
CACHE_LOCK_TRIES=300; CACHE_LOCK_SLEEP=2
if [ -e "$RO/.lock" ]; then ok "删不掉时没有把锁弄脏"; else fail "锁被删了"; fi
chmod 700 "$RO"

# 6h 锁属于别的用户：当成活着等（既不抢也不删），等满上限 exit 3 并带上属主
SHIM="$SANDBOX/shim"; mkdir -p "$SHIM"
cat >"$SHIM/ps" <<'SH'
#!/bin/bash
case "$*" in
  *user=*) echo otheruser ;;   # 假装锁的属主是别人
  *) exec /bin/ps "$@" ;;
esac
SH
chmod +x "$SHIM/ps"
sleep 300 &
FPID=$!
printf '%s\n' "$FPID" >"$LOCKROOT/.lock"
SAVED_PATH="$PATH"; PATH="$SHIM:$PATH"
if cache_lock_alive "$LOCKROOT/.lock"; then
  ok "别的用户的锁当成活着（不去抢、不去删）"
else
  fail "别的用户的锁被判成死锁（会白等 / 忙等）"
fi
CACHE_LOCK_TRIES=2; CACHE_LOCK_SLEEP=0
if out="$(run_with_timeout 5 acquire_cache_lock "$LOCKROOT")"; then
  fail "抢到了别的用户正在用的锁"
else
  rc=$?
  if [ "$rc" -eq 3 ]; then ok "别的用户的锁 → 等满上限 exit 3（不是忙等）"; else fail "退出码 ${rc}（137 = 忙等挂死，期望 3）"; fi
  case "$out" in
    *"属主 otheruser"*) ok "超时信息带上了锁的属主" ;;
    *) fail "超时信息没带属主：${out}" ;;
  esac
fi
CACHE_LOCK_TRIES=300; CACHE_LOCK_SLEEP=2
PATH="$SAVED_PATH"
if [ -e "$LOCKROOT/.lock" ]; then ok "没有删别的用户的锁"; else fail "把别的用户的锁删了"; fi
rm -f "$LOCKROOT/.lock"
kill "$FPID" 2>/dev/null || true; wait "$FPID" 2>/dev/null || true

# 6i 锁里是空内容 / 垃圾内容（写了一半被杀）：判死并回收
: >"$LOCKROOT/.lock"
if cache_lock_alive "$LOCKROOT/.lock"; then fail "空 pid 的锁判成活着"; else ok "空 pid 的锁判成死锁"; fi
printf 'garbage\n' >"$LOCKROOT/.lock"
if cache_lock_alive "$LOCKROOT/.lock"; then fail "垃圾 pid 的锁判成活着"; else ok "垃圾 pid 的锁判成死锁"; fi
acquire_cache_lock "$LOCKROOT"
if [ "$(cat "$LOCKROOT/.lock" 2>/dev/null || true)" = "$$" ]; then
  ok "空/垃圾 pid 的锁被回收并抢到"
else
  fail "空/垃圾 pid 的锁没被回收"
fi
release_cache_lock

# ── 汇总 ─────────────────────────────────────────────────
echo ""
echo "════════════════════════════════════════"
echo " 结果：PASS=$PASS  FAIL=$FAIL"
echo "════════════════════════════════════════"
[ "$FAIL" -eq 0 ] && exit 0 || exit 1
