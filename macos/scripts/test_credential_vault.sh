#!/bin/bash
# CredentialVault.swift（服务器凭据库）的单元测试：跑 Tests/PamMacTests/CredentialVaultTests.swift。
# 跑法：bash macos/scripts/test_credential_vault.sh；需要 Command Line Tools 的 swiftc（不需要 Xcode / XCTest：用下面的最小替身）。
# 只用临时 UserDefaults suite 和测试专用钥匙串 service，跑完删掉；编译产物在 $TMPDIR/pam-test-vault.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-vault.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
{ echo "import Foundation"; grep -v -e "^import XCTest" -e "^@testable import PamMac" Tests/PamMacTests/CredentialVaultTests.swift; } >"$OUT/CredentialVaultTests.swift"
cat >"$OUT/XCTestShim.swift" <<'SHIM'
import Foundation
var failures = 0
class XCTestCase { required init() {} ; func setUp() {} ; func tearDown() {} }
func XCTAssertEqual<T: Equatable>(_ a: T, _ b: T, _ m: String = "", line: Int = #line) { if a != b { failures += 1; print("FAIL line \(line): \(a) != \(b) \(m)") } }
func XCTAssertNil(_ a: Any?, _ m: String = "", line: Int = #line) { if let a { failures += 1; print("FAIL line \(line): \(a) 不是 nil \(m)") } }
func XCTAssertTrue(_ a: Bool, _ m: String = "", line: Int = #line) { if !a { failures += 1; print("FAIL line \(line): 应为 true \(m)") } }
func XCTAssertThrowsError<T>(_ e: @autoclosure () throws -> T, _ m: String = "", line: Int = #line) { if (try? e()) != nil { failures += 1; print("FAIL line \(line): 应抛错 \(m)") } }
func XCTAssertFalse(_ a: Bool, _ m: String = "", line: Int = #line) { if a { failures += 1; print("FAIL line \(line): 应为 false \(m)") } }
SHIM
# 用例名从测试文件里取，新增 func testXxx 不用改这里
{
  echo 'import Foundation'
  echo 'let cases: [(String, (CredentialVaultTests) -> () throws -> Void)] = ['
  grep -o 'func test[A-Za-z0-9_]*' Tests/PamMacTests/CredentialVaultTests.swift | sed 's/func \(.*\)/  ("\1", CredentialVaultTests.\1),/'
  echo ']'
  cat <<'MAIN'
for (name, f) in cases {
  let before = failures
  let t = CredentialVaultTests(); t.setUp(); do { try f(t)() } catch { failures += 1; print("FAIL 抛错 \(error)") }; t.tearDown()
  print(failures == before ? "ok   \(name)" : "FAIL \(name)")
}
print(failures == 0 ? "全部通过（\(cases.count) 个用例）" : "\(failures) 处失败")
exit(failures == 0 ? 0 : 1)
MAIN
} >"$OUT/main.swift"
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/XCTestShim.swift" --stub "$OUT/CredentialVaultTests.swift" --stub "$OUT/main.swift" Sources/PamMac/CredentialVault.swift Sources/PamMac/FirstRun.swift Sources/PamMac/L.swift) "$OUT/XCTestShim.swift" "$OUT/CredentialVaultTests.swift" "$OUT/main.swift"
"$OUT/run"
