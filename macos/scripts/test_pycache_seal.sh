#!/usr/bin/env bash
# 用途：FIX-PYCACHE-SEAL 的回归——接管 Core 的那一进程必须把字节码缓存落在包外，打包不能带运行期副产物。
#   起因：包内 Core 的 PYTHONPATH 指着 <App>/Contents/Resources/Core/**，Core 一跑就在封印范围里写 __pycache__/*.pyc，
#   codesign --verify --deep --strict 立刻「a sealed resource is missing or invalid」（主控机实测 504 个 .pyc / 72 个
#   __pycache__），自动更新的新包校验与包完整性自检全红。
#   断言：
#     1. 四处拉起处都有落点变量（macos/scripts/run_core.sh、windows/src/local-core.ts、core/scripts/install_core.sh 的两条起法）；
#     2. run_core.sh 里那句 export 在第一处 python 调用之前（写在后面等于没写）；
#     3. 行为：桩 uv + 桩 core_env.py 真跑一遍 run_core.sh，抓 Core 进程看到的 env（落点在 runtime 下、不在 Core 树里）；
#     4. 打包：真跑 macos/scripts/package_core.sh，产物里 __pycache__ / *.pyc / *.pyo / .pytest_cache 必须是 0 个；
#     5. windows/scripts/package_core.mjs 的拷贝过滤表同样排掉这些（静态）。
# 跑法：bash macos/scripts/test_pycache_seal.sh
# 依赖：bash、python3、rsync、uv（打包那一段要；没装 uv 就只跳这一段的打包实跑，其余照跑）。不联网、不碰 ~/.pam-solo、
#       不碰 /Applications、不写仓库里的任何文件（打包产物落在临时目录）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/pam-pycache-seal.XXXXXX")"
trap 'rm -rf "$T"' EXIT
PASS=0
ok() { echo "  ✓ $*"; PASS=$((PASS + 1)); }
fail() { echo "  ✗ $*" >&2; exit 1; }

JUNK=( -name '__pycache__' -o -name '*.pyc' -o -name '*.pyo' -o -name '.pytest_cache' )

echo "=== 1. 四处拉起 Core 的地方都有字节码缓存落点 ==="
has_env() {  # <文件> <说明>
  [[ -f "$1" ]] || fail "找不到 $1"
  grep -qE 'PYTHONPYCACHEPREFIX|PYTHONDONTWRITEBYTECODE' "$1" \
    || fail "$2 没有 PYTHONPYCACHEPREFIX / PYTHONDONTWRITEBYTECODE：Core 会把 .pyc 写进包内的 Core 树（签名封印就坏了）"
  ok "$2"
}
has_env "$ROOT/macos/scripts/run_core.sh" "macOS 拉起处 macos/scripts/run_core.sh"
has_env "$ROOT/windows/src/local-core.ts" "Windows / Electron Linux 拉起处 windows/src/local-core.ts"
has_env "$ROOT/core/scripts/install_core.sh" "Linux 原生安装 core/scripts/install_core.sh"
# systemd 单元与 nohup 两条起 Core 的路都要带上（只写一条 = 另一条起法的 Core 照样往安装目录写字节码）
unit_line="$(grep -E '^[^#]*Environment=' "$ROOT/core/scripts/install_core.sh" || true)"
[[ "$unit_line" == *PYTHONPYCACHEPREFIX* || "$unit_line" == *pycache_env* ]] \
  || fail "core/scripts/install_core.sh 的 systemd 单元没有字节码缓存落点（systemd 起的 Core 会把 .pyc 写进安装目录）"
# 单元文本是拼出来的，所以再验一次 pycache_env 的定义本身
grep -qE '^pycache_env\(\) *\{.*PYTHONPYCACHEPREFIX' "$ROOT/core/scripts/install_core.sh" \
  || fail "core/scripts/install_core.sh 里 pycache_env（单元文本与 nohup 那条共用的唯一口径）没定义 PYTHONPYCACHEPREFIX"
ok "systemd 单元带 Environment=\$(pycache_env)（定义里有 PYTHONPYCACHEPREFIX）"
grep -qE 'nohup .venv/bin/pam serve' "$ROOT/core/scripts/install_core.sh" \
  || fail "core/scripts/install_core.sh 里找不到 nohup 起 Core 的那一条"
nohup_line="$(grep -nE 'nohup .venv/bin/pam serve' "$ROOT/core/scripts/install_core.sh" | head -1 | cut -d: -f1)"
nohup_text="$(sed -n "${nohup_line}p" "$ROOT/core/scripts/install_core.sh")"
[[ "$nohup_text" == *PYTHONPYCACHEPREFIX* || "$nohup_text" == *pycache_env* ]] \
  || fail "--no-systemd 的 nohup 那条没带 pycache_env（这条起法的 Core 会把 .pyc 写进安装目录）"
ok "nohup 那条带 pycache_env"

echo "=== 2. run_core.sh：export 必须在第一处 python 调用之前 ==="
env_line="$(grep -nE '^[^#]*export PYTHONPYCACHEPREFIX' "$ROOT/macos/scripts/run_core.sh" | head -1 | cut -d: -f1)"
[[ -n "$env_line" ]] || fail "run_core.sh 里没有 export PYTHONPYCACHEPREFIX"
# 「第一处 python 调用」= 拿 $PY / $UV 跑 python（find_python 的 uv python find 不算：那条不 import 包内源码）
first_py="$(grep -nE '"\$PY" -I|"\$ENV_PY" -m|exec "\$ENV_PY"' "$ROOT/macos/scripts/run_core.sh" | head -1 | cut -d: -f1)"
[[ -n "$first_py" ]] || fail "run_core.sh 里找不到起 python 的那几行（脚本结构变了，这条断言要跟着改）"
(( env_line < first_py )) || fail "export PYTHONPYCACHEPREFIX 在第 ${env_line} 行、晚于第 ${first_py} 行的 python 调用：写晚了等于没写"
ok "export 在第 ${env_line} 行，早于第一条 python 调用（第 ${first_py} 行）"

echo "=== 3. 行为：真跑 run_core.sh，看 Core 进程拿到的 env ==="
CORE="$T/Core"
mkdir -p "$CORE/bin" "$CORE/core/src/pam" "$CORE/diary/src"
cp "$ROOT/macos/scripts/run_core.sh" "$CORE/run-core"
echo 'version = 1' > "$CORE/core/uv.lock"
REAL_PY="$(command -v python3)" || fail "没有 python3"
# uv 桩：只回答 python find（run_core 拿它找解释器）
cat > "$CORE/bin/uv" <<EOF
#!/bin/bash
case "\$1 \$2" in "python find") echo "$REAL_PY" ;; *) exit 0 ;; esac
EOF
chmod +x "$CORE/bin/uv"
# core_env.py 桩：run_core 用 "\$PY" -I 跑它，它只吐「起 Core 用哪个 python」（真身要联网装依赖，这一步不测它）
ENVPY="$T/env-python"
cat > "$ENVPY" <<'EOF'
#!/bin/bash
# 桩：模拟被 run_core exec 的 Core 进程，把当时的 env 记下来
env | grep -E '^(PYTHONPYCACHEPREFIX|PAM_HOME|PAM_RUNTIME_DIR|PYTHONDONTWRITEBYTECODE)=' | sort > "$SEAL_CAPTURE"
exit 0
EOF
chmod +x "$ENVPY"
printf 'print("%s")\n' "$ENVPY" > "$CORE/core/src/pam/core_env.py"
run_core() {  # <capture 文件> [预设的 PYTHONPYCACHEPREFIX]
  SEAL_CAPTURE="$1" PAM_STANDALONE=1 PAM_HOME="$T/data" PAM_RUNTIME_DIR="$T/runtime" PAM_PORT=1 \
    PAM_CAFFEINATE="$T/no-caffeinate" PAM_UV="$CORE/bin/uv" PYTHONPYCACHEPREFIX="${2:-}" \
    bash "$CORE/run-core" serve --port 1 >/dev/null 2>&1 || true
}
run_core "$T/env.txt"
[[ -s "$T/env.txt" ]] || fail "run_core.sh 没跑起来（桩布局变了？），env 没抓到"
want="PYTHONPYCACHEPREFIX=$T/runtime/pycache"
grep -qx "$want" "$T/env.txt" || { echo "--- 抓到的是：" >&2; cat "$T/env.txt" >&2; fail "Core 进程的 PYTHONPYCACHEPREFIX 不是 <runtime>/pycache（应该是 ${want}）"; }
ok "Core 进程 env 里 PYTHONPYCACHEPREFIX=<runtime>/pycache"
grep -q "PYTHONPYCACHEPREFIX=$CORE" "$T/env.txt" && fail "落点还在 Core 树（包内）里：$CORE"
ok "落点不在 Core 树（包内）里"
grep -qx "PAM_RUNTIME_DIR=$T/runtime" "$T/env.txt" || fail "PAM_RUNTIME_DIR 没传到 Core 进程"
ok "PAM_RUNTIME_DIR 与 pycache 同一个根（机器本地 runtime，不进数据目录）"
# 外面已经给了 PYTHONPYCACHEPREFIX（开发机自己设的）：照它的来，不覆盖用户的选择
run_core "$T/env2.txt" "$T/custom-prefix"
grep -qx "PYTHONPYCACHEPREFIX=$T/custom-prefix" "$T/env2.txt" || fail "外面设了的 PYTHONPYCACHEPREFIX 被覆盖了"
ok "外部已设的 PYTHONPYCACHEPREFIX 不被覆盖"

echo "=== 4. 打包：macos/scripts/package_core.sh 的产物不带运行期副产物 ==="
if find "$ROOT/core/src" "$ROOT/diary/src" \( -name '__pycache__' -o -name '*.pyc' \) -print -quit 2>/dev/null | grep -q .; then
  src_junk="$(find "$ROOT/core/src" "$ROOT/diary/src" \( -name '__pycache__' -o -name '*.pyc' \) | wc -l | tr -d ' ')"
  ok "源树里确实有 ${src_junk} 个 __pycache__ / *.pyc（排除表有活干）"
else
  echo "  · 源树里没有 __pycache__ / *.pyc：打包那段只能证「不加也不会有」，排除表本身按静态断言过"
fi
grep -q "CORE_TREE_EXCLUDES" "$ROOT/macos/scripts/package_core.sh" || fail "package_core.sh 没有 CORE_TREE_EXCLUDES（拷贝表各写一套了）"
for pat in "'__pycache__'" "'*.pyc'" "'*.pyo'" "'.pytest_cache'"; do
  grep -Fq -- "--exclude $pat" "$ROOT/macos/scripts/package_core.sh" || fail "CORE_TREE_EXCLUDES 少了 --exclude $pat"
done
ok "package_core.sh 的排除表带 __pycache__ / *.pyc / *.pyo / .pytest_cache"
if UV_BIN="$(command -v uv)"; then
  OUT="$T/pkg/Core"
  PAM_UV_BIN="$UV_BIN" bash "$ROOT/macos/scripts/package_core.sh" "$OUT" --group 1 >"$T/pack.log" 2>&1 \
    || { tail -20 "$T/pack.log" >&2; fail "package_core.sh 打包失败"; }
  leaked="$(find "$OUT" \( -name '__pycache__' -o -name '*.pyc' -o -name '*.pyo' -o -name '.pytest_cache' \) | wc -l | tr -d ' ')"
  [[ "$leaked" == 0 ]] || { find "$OUT" \( -name '__pycache__' -o -name '*.pyc' \) | head -5 >&2; fail "打包产物里有 ${leaked} 个运行期副产物"; }
  ok "打包产物里 __pycache__ / *.pyc / *.pyo / .pytest_cache 计数 0（$(du -sh "$OUT" | cut -f1)）"
else
  echo "  · 没有 uv：跳过打包实跑（package_core.sh 的兜底断言与排除表已按静态断言过）"
fi

echo "=== 5. windows/scripts/package_core.mjs 的拷贝过滤表 ==="
grep -q '__pycache__' "$ROOT/windows/scripts/package_core.mjs" || fail "package_core.mjs 的 skip 没排 __pycache__"
grep -qE '\\.py\[co\]' "$ROOT/windows/scripts/package_core.mjs" || fail "package_core.mjs 的 skip 没排 *.pyc / *.pyo"
grep -q 'pytest_cache' "$ROOT/windows/scripts/package_core.mjs" || fail "package_core.mjs 的 skip 没排 .pytest_cache"
ok "package_core.mjs 的 skip 排掉 __pycache__ / *.pyc / *.pyo / .pytest_cache"

echo "PYCACHE-SEAL 回归通过（${PASS} 项）"
