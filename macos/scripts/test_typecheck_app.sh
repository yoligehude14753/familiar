#!/bin/bash
# 整个 Mac App 的类型检查：swiftc -typecheck macos/Sources/PamMac/*.swift（全部文件，一个不漏）。
# 合并别的分支、改共用类型之后先跑它；单个功能的 test_*.sh 只编几个文件，查不出跨文件的重复声明 / 签名不一致。
# 跑法：bash macos/scripts/test_typecheck_app.sh；需要 Command Line Tools 的 swiftc，不生成产物。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-typecheck-app.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
FILES=(Sources/PamMac/*.swift)
if swiftc -typecheck -parse-as-library -swift-version 5 -module-name PamMac -target arm64-apple-macosx14.0 \
     ${ARGS[@]+"${ARGS[@]}"} "${FILES[@]}" 2>"$OUT/typecheck.log"; then
  echo "App typecheck 通过（${#FILES[@]} 个文件）"
else
  grep -E "error:" -A3 "$OUT/typecheck.log" | head -60
  echo "App typecheck 失败（${#FILES[@]} 个文件，完整输出 $OUT/typecheck.log）"
  exit 1
fi
