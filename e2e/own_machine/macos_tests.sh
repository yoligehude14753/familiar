#!/bin/bash
# 依次跑 macos/scripts/test_*.sh（和没有 .sh 外壳、首行 #!/usr/bin/env swift 的 test_*.swift），每个单独记 ✓ / ✗，最后汇总；失败的把输出最后几行打出来。
# 怎么跑：bash e2e/own_machine/macos_tests.sh   （KEEP=1 保留每个脚本的完整输出）
# 需要：macOS + swiftc（Xcode 命令行工具）。不需要 Xcode 工程、真 SSH 或网络。

set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="$(mktemp -d)"
trap '[[ -n "${KEEP:-}" ]] && echo "日志目录：$OUT" || rm -rf "$OUT"' EXIT

pass=0; fail=0; failed=()
# test_x.sh 自己负责编译 test_x.swift；没有同名 .sh 的 test_*.swift（自带 #!/usr/bin/env swift 的独立脚本）直接 swift 跑
tests=("$ROOT"/macos/scripts/test_*.sh)
for s in "$ROOT"/macos/scripts/test_*.swift; do
  # 只认首行是 #!/usr/bin/env swift 的；别的 .swift 是给某个 .sh 拼进去编译的片段（如 test_desktop_core.swift）
  [[ -e "${s%.swift}.sh" ]] || [[ "$(head -1 "$s")" != "#!/usr/bin/env swift" ]] || tests+=("$s")
done
for t in "${tests[@]}"; do
  name="$(basename "$t")"
  start=$(date +%s)
  if [[ "$t" == *.swift ]]; then run=(swift "$t"); else run=(bash "$t"); fi
  if "${run[@]}" >"$OUT/$name.log" 2>&1; then
    printf '  ✓ %-36s %3ss\n' "$name" "$(( $(date +%s) - start ))"; pass=$((pass + 1))
  else
    rc=$?
    printf '  ✗ %-36s %3ss  exit=%s\n' "$name" "$(( $(date +%s) - start ))" "$rc"; fail=$((fail + 1)); failed+=("$name")
    tail -8 "$OUT/$name.log" | sed 's/^/      /'
  fi
done
echo
echo " macOS 脚本：${pass} ✓、${fail} ✗（共 $((pass + fail)) 个）"
[[ $fail -eq 0 ]] || { echo " 失败：${failed[*]}"; exit 1; }
