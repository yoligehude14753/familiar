#!/bin/bash
# 读图数据源（IngestImages.swift：截图 / 照片分类、敏感规则、扫描与已读记录、挑图顺序与水位、先截图后照片）的纯逻辑测试：
# 和测试主程序一起 swiftc 编译后运行。图片是临时目录里的假文件，取文字 / 缩图 / 传图都用假的闭包，不读真实图片、不联网、不需要授权。
# 跑法：bash macos/scripts/test_ingest_images.sh；需要 Xcode 命令行工具里的 swiftc。
set -e
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-ingest-images.XXXXXX")"; trap 'rm -rf "$out"' EXIT
mkdir -p "$out"
cp scripts/test_ingest_images.swift "$out/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$out/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$out/empty.modulemap" >"$out/vfs.yaml"
  ARGS+=(-vfsoverlay "$out/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$out/vfs.yaml")
fi
swiftc -Onone ${ARGS[@]+"${ARGS[@]}"} -o "$out/run" $(python3 -I scripts/lib/swift_deps.py --stub "$out/main.swift" Sources/PamMac/IngestCore.swift Sources/PamMac/IngestDeny.swift Sources/PamMac/BlockedPaths.swift Sources/PamMac/IngestImages.swift) \
 "$out/main.swift"
"$out/run"
