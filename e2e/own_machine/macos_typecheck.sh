#!/bin/bash
# 对整个 Mac App（macos/Sources/PamMac/*.swift）做一次 swiftc -typecheck：只做类型检查，不链接、不出 .app。
# 怎么跑：bash e2e/own_machine/macos_typecheck.sh
# 编译参数照 macos/scripts/build_app.sh 的 swiftc 退路（同 target、同 vfsoverlay），所以这里过了，build_app.sh 也能编过。

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)/macos"
MIN_MACOS="$(sed -n 's/^MIN_MACOS="\(.*\)"/\1/p' "$ROOT/scripts/build_app.sh")"
OUT="$(mktemp -d)"; trap 'rm -rf "$OUT"' EXIT

ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' \
    "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi

n=$(ls "$ROOT"/Sources/PamMac/*.swift | wc -l | tr -d ' ')
start=$(date +%s)
if swiftc -typecheck -parse-as-library -swift-version 5 -target "arm64-apple-macosx${MIN_MACOS}" "${ARGS[@]}" \
     -module-name PamMac "$ROOT"/Sources/PamMac/*.swift >"$OUT/tc.log" 2>&1; then
  warn=$(grep -c ": warning:" "$OUT/tc.log" || true)
  echo "  ✓ swiftc -typecheck 整个 App：${n} 个文件，$(( $(date +%s) - start ))s，${warn} 条 warning"
else
  echo "  ✗ swiftc -typecheck 整个 App 失败（${n} 个文件）："
  grep ": error:" "$OUT/tc.log" | sed "s#$ROOT/##" | sort -u | head -30 | sed 's/^/      /'
  exit 1
fi
