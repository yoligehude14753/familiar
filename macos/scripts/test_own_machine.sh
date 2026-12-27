#!/bin/bash
# OwnMachineInstaller / OwnMachineModel 单元测试（Tests/PamMacTests/OwnMachineInstallerTests.swift、OwnMachineModelTests.swift）。
# 不需要 Xcode / 真 SSH / 网络；用 XCTest 最小替身。跑法：bash macos/scripts/test_own_machine.sh
set -euo pipefail
cd "$(dirname "$0")/.."

T=Tests/PamMacTests/OwnMachineInstallerTests.swift
T2=Tests/PamMacTests/OwnMachineModelTests.swift
T3=Tests/PamMacTests/EndpointsTests.swift
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-own-machine.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT

# 整个模块（OwnMachineModel 用到 CoreClient / NoiseXX / RosterEntry 等）；带 @main 的 App 入口文件里还有共用类型，拷一份去掉 @main
SRCS=()
for f in Sources/PamMac/*.swift; do
  if grep -q "^@main" "$f"; then sed 's/^@main//' "$f" >"$OUT/$(basename "$f")"; SRCS+=("$OUT/$(basename "$f")"); else SRCS+=("$f"); fi
done

# XCTest 替身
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

# @testable import PamMac → strip；import XCTest → 用 shim
{ echo "import Foundation"; grep -v -e "^import XCTest" -e "^@testable import PamMac" "$T"; } >"$OUT/OwnMachineInstallerTests.swift"
{ echo "import Foundation"; grep -v -e "^import XCTest" -e "^@testable import PamMac" "$T2"; } >"$OUT/OwnMachineModelTests.swift"
{ echo "import Foundation"; grep -v -e "^import XCTest" -e "^@testable import PamMac" "$T3"; } >"$OUT/EndpointsTests.swift"

# Control-char user rejection before any SSH call
cat >"$OUT/OwnMachineControlCharTests.swift" <<'SWIFT'
import Foundation

class OwnMachineControlCharTests: XCTestCase {
    func testControlCharsInUserRejectedBeforeSSH() async throws {
        let badUsers = ["u\rname", "u\nname", "u\r\nname", "u\0name"]
        for u in badUsers {
            let host = MockHost(), remote = MockRemote()
            do {
                _ = try await makeInstaller(host, remote, MockRelay()).start(host: "10.0.0.5", port: 22, user: u, password: "pw")
                XCTFail("user control chars must be rejected: \(u.debugDescription)")
            } catch {
                guard let failure = error as? InstallFailure, case .badInput = failure else {
                    XCTFail("expected badInput, got \(error)")
                    continue
                }
            }
            XCTAssertTrue(await remote.calls.isEmpty, "no SSH call for user \(u.debugDescription)")
            XCTAssertEqual(await host.codes, ["badInput"])
        }
    }
}
SWIFT

# main：用例名从测试文件里取
{
  echo 'import Foundation'
  echo 'let cases: [(String, () async throws -> Void)] = ['
  grep -o 'func test[A-Za-z0-9_]*' "$T" | sed 's/func \(.*\)/  ("\1", { try await OwnMachineInstallerTests().\1() }),/'
  grep -o 'func test[A-Za-z0-9_]*' "$T2" | sed 's/func \(.*\)/  ("\1", { try await OwnMachineModelTests().\1() }),/'
  grep -o 'func test[A-Za-z0-9_]*' "$T3" | sed 's/func \(.*\)/  ("\1", { try await EndpointsTests().\1() }),/'
  grep -o 'func test[A-Za-z0-9_]*' "$OUT/OwnMachineControlCharTests.swift" | sed 's/func \(.*\)/  ("\1", { try await OwnMachineControlCharTests().\1() }),/'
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
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' \
    "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi

swiftc -swift-version 5 -module-name PamMac \
  -target arm64-apple-macosx14.0 "${ARGS[@]+"${ARGS[@]}"}" \
  -o "$OUT/run" \
  "${SRCS[@]}" \
  "$OUT/XCTestShim.swift" \
  "$OUT/OwnMachineInstallerTests.swift" \
  "$OUT/OwnMachineModelTests.swift" \
  "$OUT/EndpointsTests.swift" \
  "$OUT/OwnMachineControlCharTests.swift" \
  "$OUT/main.swift"

"$OUT/run"
