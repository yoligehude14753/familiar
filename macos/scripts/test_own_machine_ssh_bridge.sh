#!/bin/bash
# OwnMachine React 桥（OwnMachineSSHBridge.swift）单元测试：
# 服务器文本解析（原 FirstRunView 纯逻辑）、ownmachine.ssh.event 形状 / status 字段、引擎计划 / 跳过 / 测试模型 / finish、
# BrowserSelfCheck 纯逻辑；真 OwnMachineInstaller + 假 SSH / 中继 / deps。
# 跑法：bash macos/scripts/test_own_machine_ssh_bridge.sh；需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-own-machine-bridge.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT/home"
export HOME="$OUT/home" CFFIXED_USER_HOME="$OUT/home" TMPDIR="$OUT/home/"

T=Tests/PamMacTests/OwnMachineSSHBridgeTests.swift
M1=Tests/PamMacTests/OwnMachineInstallerTests.swift
M2=Tests/PamMacTests/OwnMachineModelTests.swift
SRCS=()
for f in Sources/PamMac/*.swift; do
  if grep -q "^@main" "$f"; then sed 's/^@main//' "$f" >"$OUT/$(basename "$f")"; SRCS+=("$OUT/$(basename "$f")"); else SRCS+=("$f"); fi
done
{ echo "import Foundation"; grep -v -e "^import XCTest" -e "^@testable import PamMac" "$T"; } >"$OUT/OwnMachineSSHBridgeTests.swift"
{ echo "import Foundation"; grep -v -e "^import XCTest" -e "^@testable import PamMac" "$M1"; } >"$OUT/OwnMachineInstallerTests.swift"
{ echo "import Foundation"; grep -v -e "^import XCTest" -e "^@testable import PamMac" "$M2"; } >"$OUT/OwnMachineModelTests.swift"

cat >"$OUT/OwnMachineBridgeControlCharTests.swift" <<'SWIFT'
import Foundation

class OwnMachineBridgeControlCharTests: XCTestCase {
    @MainActor func testControlCharsInUserRejectedBeforeSSH() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        let bridge = OwnMachineSSHBridge(emit: { _ in }, deps: fake.deps, makeInstaller: { h in
            OwnMachineInstaller(host: h, remote: remote, relay: MockRelay(), script: fakeScript, engineScript: fakeScript,
                                claimGen: { testClaim }, waitDeadline: 5, retryDelayNs: 1_000_000,
                                enginePollNs: 1_000_000, engineDeadline: 0.2)
        })
        let badUsers = ["u\rname", "u\nname", "u\r\nname", "u\0name"]
        for u in badUsers {
            let reply = await bridge.start(host: "ubuntu@10.0.0.5:2222", port: nil, user: u, password: "pw")
            XCTAssertEqual(reply["ok"] as? Bool, false)
            XCTAssertEqual((reply["error"] as? [String: Any])?["code"] as? String, "badInput")
            XCTAssertEqual(bridge.status()["phase"] as? String, "form")
            XCTAssertTrue(await remote.calls.isEmpty, "no SSH call for user \(u.debugDescription)")
        }
        for text in ["10.0.0.5\r\n", "10.0.0.5\n", "u\r@host:22", "u\0@host:22"] {
            XCTAssertNil(OwnMachineTarget.parse(text), "control chars must be rejected: \(text.debugDescription)")
        }
    }
}
SWIFT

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
  grep -o 'func test[A-Za-z0-9_]*' "$T" | sed 's/func \(.*\)/  ("\1", { try await OwnMachineSSHBridgeTests().\1() }),/'
  grep -o 'func test[A-Za-z0-9_]*' "$OUT/OwnMachineBridgeControlCharTests.swift" | sed 's/func \(.*\)/  ("\1", { try await OwnMachineBridgeControlCharTests().\1() }),/'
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
  -o "$OUT/run" "${SRCS[@]}" "$OUT/XCTestShim.swift" \
  "$OUT/OwnMachineInstallerTests.swift" "$OUT/OwnMachineModelTests.swift" "$OUT/OwnMachineSSHBridgeTests.swift" \
  "$OUT/OwnMachineBridgeControlCharTests.swift" "$OUT/main.swift"
"$OUT/run"

# 静态核对：ownmachine.open 兼容返回 deprecated；React 桥消息全部在 WebView 分发（不依赖界面）
python3 - <<'PY'
import pathlib, sys
wv = pathlib.Path("Sources/PamMac/WebView.swift").read_text(encoding="utf-8")
missing = [m for m in ("ownmachine.ssh.status", "ownmachine.ssh.start", "ownmachine.ssh.engine_plan",
                       "ownmachine.ssh.model_test", "ownmachine.ssh.finish", "ownmachine.open")
           if f'"{m}"' not in wv]
if "deprecated" not in wv:
    missing.append("ownmachine.open deprecated")
if missing:
    print("FAIL WebView 缺少 OwnMachine 桥消息:", ", ".join(missing)); sys.exit(1)
print("ok   WebView ownmachine.ssh.* / deprecated 兼容")
PY
