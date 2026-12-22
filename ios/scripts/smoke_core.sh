#!/bin/bash
# iPhone 端协议冒烟：FamiliarKit + scripts/smoke_core.swift 编成 Mac 可执行文件，对一台 Core 登录（platform=ios）、连长连接、查设备、发一条消息。
# 会在那台 Core 的设备列表里留下一台「冒烟 iPhone」：用临时数据目录起的 Core 跑，别对着自己在用的 Core。
# 跑法：bash ios/scripts/smoke_core.sh http://127.0.0.1:<port>
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${TMPDIR:-/tmp}/pam-smoke-ios-core"
mkdir -p "$OUT"
cp scripts/smoke_core.swift "$OUT/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
SRC=()
while IFS= read -r f; do SRC+=("$f"); done < <(find FamiliarKit/Sources -name '*.swift' | sort)
swiftc -swift-version 5 ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" "${SRC[@]}" "$OUT/main.swift"
"$OUT/run" "$@"
