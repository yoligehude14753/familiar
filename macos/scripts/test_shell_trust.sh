#!/bin/bash
# ShellTrust.swift（壳里「这个页面可不可信」的唯一判定：导航、页面桥、注入 __PAM_NATIVE__、往页面推消息都只调它）的单元测试：
# 跑 Tests/PamMacTests/ShellTrustTests.swift，并核对 WebView.swift 的四个关口都接了它。
# 跑法：bash macos/scripts/test_shell_trust.sh；需要 Command Line Tools 的 swiftc（不需要 Xcode / XCTest：用下面的最小替身）。
# 编译产物在 $TMPDIR/pam-test-shell-trust.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-shell-trust.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
{ echo "import Foundation"; grep -v -e "^import XCTest" -e "^@testable import PamMac" Tests/PamMacTests/ShellTrustTests.swift; } >"$OUT/ShellTrustTests.swift"
cat >"$OUT/XCTestShim.swift" <<'SHIM'
import Foundation
var failures = 0
class XCTestCase { required init() {} ; func setUp() {} ; func tearDown() {} }
func XCTAssertEqual<T: Equatable>(_ a: T, _ b: T, _ m: String = "", line: Int = #line) { if a != b { failures += 1; print("FAIL line \(line): \(a) != \(b) \(m)") } }
func XCTAssertNil(_ a: Any?, _ m: String = "", line: Int = #line) { if let a { failures += 1; print("FAIL line \(line): \(a) 不是 nil \(m)") } }
func XCTAssertTrue(_ a: Bool, _ m: String = "", line: Int = #line) { if !a { failures += 1; print("FAIL line \(line): 应为 true \(m)") } }
func XCTAssertFalse(_ a: Bool, _ m: String = "", line: Int = #line) { if a { failures += 1; print("FAIL line \(line): 应为 false \(m)") } }
SHIM
# 用例名从测试文件里取，新增 func testXxx 不用改这里
{
  echo 'import Foundation'
  echo 'let cases: [(String, (ShellTrustTests) -> () -> Void)] = ['
  grep -o 'func test[A-Za-z0-9_]*' Tests/PamMacTests/ShellTrustTests.swift | sed 's/func \(.*\)/  ("\1", ShellTrustTests.\1),/'
  echo ']'
  cat <<'MAIN'
for (name, f) in cases {
  let before = failures
  let t = ShellTrustTests(); t.setUp(); f(t)(); t.tearDown()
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
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/XCTestShim.swift" --stub "$OUT/ShellTrustTests.swift" --stub "$OUT/main.swift" Sources/PamMac/ShellTrust.swift) "$OUT/XCTestShim.swift" "$OUT/ShellTrustTests.swift" "$OUT/main.swift"
"$OUT/run"
