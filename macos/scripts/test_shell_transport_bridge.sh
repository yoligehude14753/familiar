#!/bin/bash
# 统一 Native Transport Bridge（ShellTransportBridge.swift）单元测试：
# 协议版本 / status 形状、事件缓冲与去重、session.save / session.clear 的精确 ack 与落盘清理、
# 请求头清洗 / 错误码映射、中继 / 本机入口解析（CoreClient.resolveHTTPTarget）。
# 跑法：bash macos/scripts/test_shell_transport_bridge.sh；需要 Command Line Tools 的 swiftc。
# 临时 HOME 隔离会话 / 凭据文件。真实直连 WebSocket 握手仅监听 127.0.0.1，覆盖拒绝和子协议协商。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-shell-transport.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT/home"
export HOME="$OUT/home" CFFIXED_USER_HOME="$OUT/home" TMPDIR="$OUT/home/"

T=Tests/PamMacTests/ShellTransportBridgeTests.swift
SRCS=()
for f in Sources/PamMac/*.swift; do
  if grep -q "^@main" "$f"; then sed 's/^@main//' "$f" >"$OUT/$(basename "$f")"; SRCS+=("$OUT/$(basename "$f")"); else SRCS+=("$f"); fi
done
{ echo "import Foundation"; grep -v -e "^import XCTest" -e "^@testable import PamMac" "$T"; } >"$OUT/ShellTransportBridgeTests.swift"
grep -v -e "^import XCTest" -e "^@testable import PamMac" Tests/PamMacTests/UpdaterTransportTests.swift >"$OUT/UpdaterTransportTests.swift"

cat >"$OUT/XCTestShim.swift" <<'SHIM'
import Foundation
var failures = 0
class XCTestCase { required init() {}; func setUp() {}; func tearDown() {} }
func XCTAssertEqual<T: Equatable>(_ a: T, _ b: T, _ m: String = "", line: Int = #line) { if a != b { failures += 1; print("FAIL line \(line): \(a) != \(b) \(m)") } }
func XCTAssertNil(_ a: Any?, _ m: String = "", line: Int = #line) { if let a { failures += 1; print("FAIL line \(line): \(a) 不是 nil \(m)") } }
func XCTAssertNotNil(_ a: Any?, _ m: String = "", line: Int = #line) { if a == nil { failures += 1; print("FAIL line \(line): 是 nil \(m)") } }
func XCTAssertTrue(_ a: Bool, _ m: String = "", line: Int = #line) { if !a { failures += 1; print("FAIL line \(line): 应为 true \(m)") } }
func XCTAssertFalse(_ a: Bool, _ m: String = "", line: Int = #line) { if a { failures += 1; print("FAIL line \(line): 应为 false \(m)") } }
func XCTFail(_ m: String = "", line: Int = #line) { failures += 1; print("FAIL line \(line): \(m)") }
SHIM

{
  echo 'import Foundation'
  echo 'let cases: [(String, () async throws -> Void)] = ['
  grep -o 'func test[A-Za-z0-9_]*' "$T" | sed 's/func \(.*\)/  ("\1", { try await ShellTransportBridgeTests().\1() }),/'
  echo '  ("testTokenReadFromCoreJSON", { try UpdaterTransportTests().testTokenReadFromCoreJSON() }),'
  echo '  ("testLocalCoreDetection", { UpdaterTransportTests().testLocalCoreDetection() }),'
  echo ']'
  cat <<'MAIN'
let start = Date()
for (name, f) in cases {
  let before = failures
  do { try await f() } catch { failures += 1; print("FAIL \(name): 抛出 \(error)") }
  print(failures == before ? "ok   \(name)" : "FAIL \(name)")
}
print("─────────────────────────────────────────────────")
print(failures == 0 ? "全部通过（\(cases.count) 个用例，\(String(format: "%.1f", Date().timeIntervalSince(start)))s）" : "\(failures) 处失败")
exit(failures == 0 ? 0 : 1)
MAIN
} >"$OUT/main.swift"

ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -swift-version 5 -module-name PamMac -target arm64-apple-macosx14.0 "${ARGS[@]+"${ARGS[@]}"}" \
  -o "$OUT/run" "${SRCS[@]}" "$OUT/XCTestShim.swift" "$OUT/ShellTransportBridgeTests.swift" "$OUT/UpdaterTransportTests.swift" "$OUT/main.swift"
"$OUT/run"
