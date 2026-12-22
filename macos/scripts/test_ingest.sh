#!/bin/bash
# C0 摄取层（Ingest*.swift：调度与游标、硬拒绝、Safari / Chromium / 书签、Mail、iMessage、日历提醒通讯录差分、文件、屏幕 AX 摘要）的纯逻辑测试：
# 和测试主程序一起 swiftc 编译后运行。每个源用临时 SQLite / 临时目录造的样本，不读真实的浏览器、邮件、信息库，不需要授权。
# 跑法：bash macos/scripts/test_ingest.sh；需要 Xcode 命令行工具里的 swiftc。
set -e
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-ingest.XXXXXX")"; trap 'rm -rf "$out"' EXIT
mkdir -p "$out"
cp scripts/test_ingest.swift "$out/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$out/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$out/empty.modulemap" >"$out/vfs.yaml"
  ARGS+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi
swiftc -Onone ${ARGS[@]+"${ARGS[@]}"} -o "$out/run" $(python3 -I scripts/lib/swift_deps.py --stub "$out/main.swift" Sources/PamMac/IngestCore.swift Sources/PamMac/IngestDeny.swift Sources/PamMac/IngestSQLite.swift Sources/PamMac/IngestBrowser.swift Sources/PamMac/IngestMIME.swift Sources/PamMac/IngestMail.swift Sources/PamMac/IngestMessages.swift Sources/PamMac/IngestPIM.swift Sources/PamMac/IngestFiles.swift Sources/PamMac/IngestScreen.swift Sources/PamMac/BlockedPaths.swift Sources/PamMac/ScreenModel.swift) \
 \
 \
  "$out/main.swift"
"$out/run"
