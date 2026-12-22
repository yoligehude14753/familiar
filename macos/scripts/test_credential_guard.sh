#!/bin/bash
# 节点碰凭证的拒绝（CredentialGuard.swift）的本机回归测试：和 IngestDeny / BlockedPaths 一起编译后运行，包括真跑一次 sandbox-exec。
# 跑法：bash macos/scripts/test_credential_guard.sh；需要 Xcode 命令行工具里的 swiftc。只在临时目录里建文件，跑完删掉。
set -e
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-credential-guard.XXXXXX")"; trap 'rm -rf "$out"' EXIT
mkdir -p "$out"
cp scripts/test_credential_guard.swift "$out/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$out/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$out/empty.modulemap" >"$out/vfs.yaml"
  ARGS+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi
swiftc -O "${ARGS[@]}" -o "$out/run" $(python3 -I scripts/lib/swift_deps.py --stub "$out/main.swift" Sources/PamMac/BlockedPaths.swift Sources/PamMac/IngestDeny.swift Sources/PamMac/CredentialGuard.swift) "$out/main.swift"
"$out/run"
