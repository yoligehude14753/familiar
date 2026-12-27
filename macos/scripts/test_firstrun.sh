#!/bin/bash
# 运行 ShellBindingTests 的冷启、迁移、切机与重置用例，保留各渠道旧凭据名称约定。
# 跑法：bash macos/scripts/test_firstrun.sh。需要 swiftc 和 python3，使用临时 HOME 与独立偏好域。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-firstrun.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
TESTS=Tests/PamMacTests/ShellBindingTests.swift
grep -v -e '^import XCTest' -e '^@testable import PamMac' "$TESTS" > "$OUT/ShellBindingTests.swift"
cat >"$OUT/XCTestShim.swift" <<'SHIM'
import Foundation
var failures = 0
class XCTestCase { func setUp() {}; func tearDown() {} }
func XCTAssertEqual<T: Equatable>(_ a: T, _ b: T, _ m: String = "", line: Int = #line) {
    if a != b { failures += 1; print("FAIL line \(line) \(m): \(a) != \(b)") }
}
func XCTAssertTrue(_ a: Bool, _ m: String = "", line: Int = #line) { XCTAssertEqual(a, true, m, line: line) }
func XCTAssertFalse(_ a: Bool, _ m: String = "", line: Int = #line) { XCTAssertEqual(a, false, m, line: line) }
func XCTAssertNil(_ a: Any?, _ m: String = "", line: Int = #line) { XCTAssertTrue(a == nil, m, line: line) }
SHIM
{
  echo 'import Foundation'
  echo 'let cases: [(String, (ShellBindingTests) -> () throws -> Void)] = ['
  grep -o 'func test[A-Za-z0-9_]*' "$TESTS" | sed 's/func \(.*\)/  ("\1", ShellBindingTests.\1),/'
  echo ']'
  cat <<'MAIN'
for service in ["dev.yoli.pam.refresh_token", "dev.yoli.pam.vault"] {
    for id in ["dev.yoli.pam.mac", ""] { XCTAssertEqual(FirstRun.keychainService(service, bundleID: id), service) }
    for id in ["dev.yoli.pam.mac.global", "dev.yoli.pam.test"] {
        XCTAssertEqual(FirstRun.keychainService(service, bundleID: id), service + "." + id)
    }
}
for (name, run) in cases {
    let before = failures
    let test = ShellBindingTests()
    test.setUp()
    // setUp 会重置迁移读取器，再补上禁止访问独立凭据库的替身。
    LegacyKeychain.readAll = { _ in fatalError("首启不得读取凭据库") }
    do {
        try run(test)()
    } catch {
        failures += 1
        print("FAIL \(name) threw: \(error)")
    }
    test.tearDown()
    print(failures == before ? "ok   \(name)" : "FAIL \(name)")
}
print(failures == 0 ? "全部通过（\(cases.count) 个冷启用例及渠道命名）" : "\(failures) 处失败")
exit(failures == 0 && !cases.isEmpty ? 0 : 1)
MAIN
} >"$OUT/main.swift"
ARGS=()
. scripts/lib/clt_overlay.sh
clt_overlay "$OUT"
STUB=scripts/lib/stubs/StoreDeps.swift
swiftc ${ARGS[@]+"${ARGS[@]}"} -module-name PamMac -o "$OUT/run" "$STUB" \
  $(python3 -I scripts/lib/swift_deps.py --stub "$STUB" Sources/PamMac/ShellBinding.swift) \
  "$OUT/XCTestShim.swift" "$OUT/ShellBindingTests.swift" "$OUT/main.swift"
HOME="$OUT" CFFIXED_USER_HOME="$OUT" TMPDIR="$OUT/" "$OUT/run"
