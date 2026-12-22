#!/bin/bash
# P8 回归（每次首装多下 16.8 MiB cpython）：install-core（core/scripts/deploy_mac_local.sh 装成的 Core/install-core）
# 在 apply 路径上**一个字节都不联网**。用假的 Core 目录 + 假 uv + 假种子里的假解释器跑，不碰真 launchd、不碰 ~/Library。
#
# 覆盖：
#   ① 包里有离线种子 → 用种子里的 python 跑 install_core.py，uv 一次都不调用（以前是 `uv run --managed-python`，会下 cpython）；
#   ② 种子里解出来的 python 落在 $PAM_RUNTIME_DIR/seed-python 并写 .lock-hash：第二次安装直接复用，不再解一遍；
#   ③ 没有种子但 uv 已经装好了 managed python（`python find --no-python-downloads` 能找到）→ 用它；
#   ④ 既没种子也没有 managed python → 退回系统 python3（install_core.py 只用标准库）；
#   ⑤ 解释器拿到的 PAM_RUNTIME_DIR 与 run_core.sh / install_core.py 同源（写进 launchd plist 的同一个值）。
# 用法：bash macos/scripts/test_install_core_p8.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
REAL_PY="$(command -v python3)"
T="$(mktemp -d /tmp/pam-install-core-p8-XXXXXX)"
trap 'rm -rf "$T"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

CORE="$T/Familiar.app/Contents/Resources/Core"
LOG="$T/calls.log"
RT="$T/runtime"          # PAM_RUNTIME_DIR
HOMEDIR="$T/home"
mkdir -p "$CORE/bin" "$CORE/core" "$HOMEDIR/Library/LaunchAgents"
printf 'lock-%s\n' "$(date +%s)" > "$CORE/core/uv.lock"
LOCK_HASH="$(shasum -a 256 "$CORE/core/uv.lock" | cut -c1-12)"
cp "$ROOT/core/scripts/deploy_mac_local.sh" "$CORE/install-core"
chmod +x "$CORE/install-core"
# 真的 install_core.py 放在旁边（被 exec 到，这里不该真跑起来：假解释器会把参数记下来就退出 0）
cp "$ROOT/macos/scripts/install_core.py" "$CORE/install_core.py"

# 假 uv：python find 由 $UV_FIND 决定输出；任何调用都记进 LOG（用来断言「一个字节都没下」）
cat > "$CORE/bin/uv" <<EOF
#!/bin/bash
echo "UV \$*" >> "$LOG"
case "\$1 \$2" in
  "python find") [[ -n "\${UV_FIND:-}" ]] && { echo "\$UV_FIND"; exit 0; }; exit 1 ;;
esac
exit 1
EOF
chmod +x "$CORE/bin/uv"

# 假的种子 python：只把「我是谁、拿到了哪些参数、PAM_RUNTIME_DIR 是什么」记下来
make_seed() {  # <python_rel>
  local rel="$1" dir="$T/seed"
  rm -rf "$dir"; mkdir -p "$dir/$(dirname "$rel")"
  cat > "$dir/$rel" <<'EOF'
#!/bin/bash
echo "PY $0 $*" >> "${PY_LOG:?}"
echo "PAM_RUNTIME_DIR ${PAM_RUNTIME_DIR:-}" >> "${PY_LOG:?}"
exit 0
EOF
  chmod +x "$dir/$rel"
  printf '{\n "platform": "darwin",\n "arch": "arm64",\n "lock_hash": "%s",\n "python_rel": "%s"\n}\n' \
    "$LOCK_HASH" "$rel" > "$dir/manifest.json"
  tar -czf "$CORE/runtime-seed.tar.gz" -C "$dir" manifest.json "$rel"
}
# UV_FIND 用 export 设（`VAR=x 函数名` 的前缀赋值在函数体里不可靠，见下面的注释）
run_with() { export UV_FIND="$1"; run; }

run() {  # run：跑一次 install-core --apply
  # UV_FIND 必须显式放进子进程的环境：`VAR=x 函数名` 的赋值只在函数作用域里，不会导出给 bash 子进程
  PATH="/usr/bin:/bin:/usr/sbin:/sbin" PY_LOG="$LOG" PAM_RUNTIME_DIR="$RT" HOME="$HOMEDIR" \
    UV_FIND="${UV_FIND:-}" bash "$CORE/install-core" --apply >>"$LOG" 2>&1 \
    || { cat "$LOG"; fail "install-core 退出非 0"; }
}

# ── ① + ② 有种子：用种子里的 python，uv 一次都不调
make_seed "python/bin/python3.12"
: > "$LOG"
run_with ""
grep -q "^PY .*python/bin/python3.12 -I .*install_core.py" "$LOG" \
  || { cat "$LOG"; fail "① 没有用种子里的 python 跑 install_core.py"; }
# 只允许 `uv python find --no-python-downloads`（纯本地探测）；下载类（python install / run --managed-python）一概不许
grep -qE "^UV (python install|run )" "$LOG" && { cat "$LOG"; fail "① 调用了会下载 cpython 的 uv 子命令"; }
(grep -q "^PAM_RUNTIME_DIR $RT$" "$LOG") || { cat "$LOG"; fail "⑤ 解释器没拿到同源的 PAM_RUNTIME_DIR"; }
[ -f "$RT/seed-python/.lock-hash" ] || fail "② 没有写下种子缓存标记 .lock-hash"
[ "$(cat "$RT/seed-python/.lock-hash")" = "$LOCK_HASH" ] || fail "② 缓存标记不是当前 uv.lock 的哈希"
echo "ok   ① 有种子：用种子里的 python 跑 install-core，uv 零调用"
echo "ok   ② 种子 python 解到 \$PAM_RUNTIME_DIR/seed-python 并写下 .lock-hash"
echo "ok   ⑤ PAM_RUNTIME_DIR 与 run_core.sh / install_core.py 同源"

# ②-b 第二次：缓存命中，不再从 tar 里解（把 tar 换成一个假的坏文件，能跑通就说明没用它）
: > "$LOG"
printf 'not a tar' > "$CORE/runtime-seed.tar.gz"
run_with ""
grep -q "^PY .*seed-python/.*python3.12" "$LOG" || { cat "$LOG"; fail "②-b 第二次没有复用 seed-python 缓存"; }
echo "ok   ②-b 第二次安装复用缓存（tar 换成坏文件照样跑通）"

# ── ③ 没有种子，但 uv 里有装好的 managed python
rm -f "$CORE/runtime-seed.tar.gz"; rm -rf "$RT/seed-python"
FAKE_PY="$T/managed/bin/python3.12"; mkdir -p "$T/managed/bin"
cat > "$FAKE_PY" <<'EOF'
#!/bin/bash
echo "PY $0 $*" >> "${PY_LOG:?}"
exit 0
EOF
chmod +x "$FAKE_PY"
: > "$LOG"
run_with "$FAKE_PY"
grep -q "^PY $FAKE_PY -I .*install_core.py" "$LOG" || { cat "$LOG"; fail "③ 没有用 uv 里现成的 managed python"; }
grep -q "^UV python find --managed-python --no-python-downloads 3.12" "$LOG" \
  || { cat "$LOG"; fail "③ 找 python 时没带 --no-python-downloads（那就可能联网下载）"; }
grep -q "^UV run " "$LOG" && { cat "$LOG"; fail "③ 走到了 uv run --managed-python（会下载）"; }
echo "ok   ③ 没有种子：用 uv 里现成的 managed python（--no-python-downloads，不下 cpython）"

# ── ④ 什么都没有：退回系统 python3
: > "$LOG"
PY_LOG="$LOG" PAM_RUNTIME_DIR="$RT" HOME="$HOMEDIR" UV_FIND="" \
  PATH="/usr/bin:/bin:/usr/sbin:/sbin" bash "$CORE/install-core" --apply >>"$LOG" 2>&1 || true
# 系统 python3 是真解释器（不是桩），所以看 install-core 自己报的「用现成解释器：…」那一行
grep -q "用现成解释器：/usr/bin/python3" "$LOG" || { cat "$LOG"; fail "④ 没有退回系统 python3"; }
grep -qE "^UV (run |python install)" "$LOG" && { cat "$LOG"; fail "④ 走到了会下载 cpython 的 uv 路径"; }
echo "ok   ④ 没有种子也没有 managed python：退回系统 python3（install_core.py 只用标准库）"

echo "PASS test_install_core_p8.sh"
