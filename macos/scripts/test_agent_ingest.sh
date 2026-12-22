#!/bin/bash
# 读其他 AI 工具会话（IngestAgents.swift：发现、按偏移读整行、裁剪、raw deflate、SQLite 只读打开原库、一轮 plan → diff → push）的纯逻辑测试：
# 和测试主程序一起 swiftc 编译后运行。全部用临时目录造的样本和假 Core，不读真实的 ~/.claude 等，不连 Core。
# 跑法：bash macos/scripts/test_agent_ingest.sh；需要 Xcode 命令行工具里的 swiftc。
set -e
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-agent-ingest.XXXXXX")"; trap 'rm -rf "$out"' EXIT
mkdir -p "$out"
cp scripts/test_agent_ingest.swift "$out/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$out/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$out/empty.modulemap" >"$out/vfs.yaml"
  ARGS+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$out/run" $(python3 -I scripts/lib/swift_deps.py --stub "$out/main.swift" Sources/PamMac/IngestCore.swift Sources/PamMac/IngestDeny.swift Sources/PamMac/IngestSQLite.swift Sources/PamMac/IngestBrowser.swift Sources/PamMac/IngestMIME.swift Sources/PamMac/IngestMail.swift Sources/PamMac/IngestMessages.swift Sources/PamMac/IngestPIM.swift Sources/PamMac/IngestFiles.swift Sources/PamMac/IngestScreen.swift Sources/PamMac/BlockedPaths.swift Sources/PamMac/ScreenModel.swift Sources/PamMac/IngestAgents.swift Sources/PamMac/Zstd.swift) \
 \
 \
  "$out/main.swift"
"$out/run"
