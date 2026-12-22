#!/bin/bash
# FamiliarKit（ios/FamiliarKit/Sources，平台无关的纯 Swift 逻辑）单测：swiftc 把源码和 Tests/main.swift 编成一个 Mac 可执行文件跑，不联网、不要 Xcode。
# App 编译时这些源码直接编进 Familiar target（ios/project.yml），没有单独的模块，所以测试也不 import。
# 跑法：bash ios/scripts/test_familiarkit.sh；需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${TMPDIR:-/tmp}/pam-test-familiarkit"
mkdir -p "$OUT"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 macos/scripts：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
SRC=()
# Tests 下 main.swift 之外的文件只放函数和类型（顶层语句只能在 main.swift）
while IFS= read -r f; do SRC+=("$f"); done < <(find FamiliarKit/Sources FamiliarKit/Tests -name '*.swift' | sort)
swiftc -swift-version 5 ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" "${SRC[@]}"
"$OUT/run"
