#!/bin/bash
# OwnMachineInstaller + 真 SSHConnection 冒烟（scripts/smoke_own_machine_ssh.swift）：真的 /usr/bin/ssh，不需要服务器账号、不发真实密码。
# 跑法：bash macos/scripts/smoke_own_machine_ssh.sh；需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-smoke-own-machine-ssh.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cp scripts/smoke_own_machine_ssh.swift "$OUT/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -swift-version 5 -module-name PamMac -target arm64-apple-macosx14.0 ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" \
  Sources/PamMac/L.swift Sources/PamMac/SSHConnection.swift Sources/PamMac/InstallProgressParser.swift Sources/PamMac/ControlCharGuard.swift Sources/PamMac/OwnMachineEnginePlan.swift Sources/PamMac/OwnMachineInstaller.swift \
  Sources/PamMac/Endpoints.swift Sources/PamMac/Variant.swift Sources/PamMac/RelayPairing.swift "$OUT/main.swift"
"$OUT/run"
