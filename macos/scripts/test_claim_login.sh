#!/bin/bash
# ClaimLogin（一次性 claim 首次登录）自检：swiftc 把 ClaimLogin.swift + Noise.swift + 测试编成一个可执行文件跑，假 Core 打桩，不联网。
# 跑法：bash macos/scripts/test_claim_login.sh；需要 Command Line Tools 的 swiftc。
set -e
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-claim-login.XXXXXX")"; trap 'rm -rf "$out"' EXIT
mkdir -p "$out"
cp scripts/test_claim_login.swift "$out/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$out/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$out/empty.modulemap" >"$out/vfs.yaml"
  ARGS+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi
swiftc -swift-version 5 "${ARGS[@]}" -o "$out/run" $(python3 -I scripts/lib/swift_deps.py --stub "$out/main.swift" Sources/PamMac/SslipDns.swift Sources/PamMac/Noise.swift Sources/PamMac/ClaimLogin.swift) "$out/main.swift"
"$out/run"
