#!/bin/bash
# DevOverride.swift 的回归测试：release 构建必须忽略 web_override（正式版不能被测试残留的覆盖地址带去亮「连不上」），debug 构建照常生效。
# 跑法：bash macos/scripts/test_dev_override.sh；需要 Command Line Tools 的 swiftc。按 build_app.sh 的 swiftc 参数各编一次（release 不带 -D DEBUG）。
# 编译产物在 $TMPDIR/pam-test-dev-override.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-dev-override.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
let wantOn = CommandLine.arguments[1] == "debug"
var fails = 0
func check(_ got: String, _ want: String, _ what: String) { if got != want { fails += 1; print("FAIL \(what)：得到 '\(got)'，应为 '\(want)'") } }
check(DevOverride.effective("https://familiar.yoliyoli.uk/"), wantOn ? "https://familiar.yoliyoli.uk/" : "", "公网覆盖")
check(DevOverride.effective("http://127.0.0.1:5173/"), wantOn ? "http://127.0.0.1:5173/" : "", "Vite 覆盖")
check(DevOverride.effective(nil), "", "没存")
print(fails == 0 ? "ok   \(CommandLine.arguments[1])" : "\(CommandLine.arguments[1]) 有 \(fails) 处失败")
exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
# 读 web_override 只许经 DevOverride（Store.webOverride 的 getter），别处直接读原始值就绕过了 release 忽略
raw=$(grep -n 'forKey: "web_override")' Sources/PamMac/*.swift | grep -v 'DevOverride.effective' | grep -v 'd.set(' || true)
[ -z "$raw" ] || { echo "FAIL 绕过 DevOverride 直接读 web_override：$raw"; exit 1; }
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/release" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/DevOverride.swift) "$OUT/main.swift"
swiftc -Onone -D DEBUG ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/debug" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/DevOverride.swift) "$OUT/main.swift"
"$OUT/release" release && "$OUT/debug" debug && echo "全部通过"
