#!/bin/bash
# 凭据持久化的门禁：KeychainGate（旧凭据库闸门）+ SecretsFile（应用专属 0600 文件主路径 + 最多迁移一次）单测，
# 加一段真进程的 HOME 隔离取证，加接线静态核对。
#
# 用户要求：这台机器上就不应该再出现任何钥匙串请求。所以这里锁死三件事：
#   1. 主路径只读文件，零 SecItem（迁移读取点全部注入成计数器，次数被 assert）；
#   2. 旧凭据库给出明确答复后才写标记 2，暂时不可用不能把空标记写死；
#   3. -34018 / -25308 / -128 / -25391 / -25291 / -25294 一律判不可用 → 跳过迁移、不重试、不弹错误；-25300 正常放过。
#
# 跑法：bash macos/scripts/test_keychain_gate.sh
# 不碰任何真钥匙串：真进程那一段用 HOME=$OUT/nohome（里面没有 Library/Keychains），跑完删临时目录。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-secrets.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT/home"
export HOME="$OUT/home" CFFIXED_USER_HOME="$OUT/home" TMPDIR="$OUT/home/"

for t in KeychainGateTests SecretsFileTests; do
  { echo "import Foundation"; echo "import Security"
    grep -v -e "^import XCTest" -e "^@testable import PamMac" "Tests/PamMacTests/$t.swift"; } >"$OUT/$t.swift"
done

cat >"$OUT/XCTestShim.swift" <<'SHIM'
import Foundation
var failures = 0
class XCTestCase {
    required init() {}
    func setUp() {}
    func tearDown() {}
}
func XCTAssertEqual<T: Equatable>(_ a: T, _ b: T, _ m: String = "", line: Int = #line) { if a != b { failures += 1; print("FAIL line \(line): \(a) != \(b) \(m)") } }
func XCTAssertNil(_ a: Any?, _ m: String = "", line: Int = #line) { if let a { failures += 1; print("FAIL line \(line): \(a) 不是 nil \(m)") } }
func XCTAssertNotNil(_ a: Any?, _ m: String = "", line: Int = #line) { if a == nil { failures += 1; print("FAIL line \(line): 是 nil \(m)") } }
func XCTAssertTrue(_ a: Bool, _ m: String = "", line: Int = #line) { if !a { failures += 1; print("FAIL line \(line): 应为 true \(m)") } }
func XCTAssertFalse(_ a: Bool, _ m: String = "", line: Int = #line) { if a { failures += 1; print("FAIL line \(line): 应为 false \(m)") } }
SHIM

{
  echo 'import Foundation'
  echo 'import Security'
  # 用空 HOME 触发产品的预检；若误进入真正迁移读取，断言立即失败。
  cat <<'PROBE'
if CommandLine.arguments.contains("--probe") {
    let home = ProcessInfo.processInfo.environment["HOME"] ?? "?"
    let firstRun = CommandLine.arguments.contains("--first")
    let bundle = "dev.yoli.pam.tests.gate"
    LegacyKeychain.readOne = { _ in fatalError("禁止访问系统凭据") }
    let hasToken = SecretSession.hasToken(bundleID: bundle)
    let file = SecretFile.url(SecretSession.fileName)
    if firstRun {
        guard !hasToken, !FileManager.default.fileExists(atPath: file.path) else {
            fatalError("旧库不可用时不得写死空标记")
        }
        // 模拟随后登录成功。下个进程从文件恢复，不能再查询旧库。
        guard SecretSession.setToken("test-refresh", bundleID: bundle) else { fatalError("登录落盘失败") }
    }
    let mode = ((try? FileManager.default.attributesOfItem(atPath: file.path))?[.posixPermissions] as? NSNumber)?.intValue
    let dirMode = ((try? FileManager.default.attributesOfItem(atPath: SecretFile.directory.path))?[.posixPermissions] as? NSNumber)?.intValue
    let marker = (SecretFile.read(SecretSession.fileName)?[SecretSession.markerKey] as? NSNumber)?.intValue
    var bad = 0
    func ok(_ c: Bool, _ label: String) { print((c ? "ok   " : "FAIL ") + label); if !c { bad += 1 } }
    func oct(_ v: Int?) -> String { v.map { String($0, radix: 8) } ?? "-" }
    print("  HOME=\(home) 凭据目录=\(SecretFile.directory.path)")
    ok(SecretFile.directory.path.hasPrefix(home), "凭据目录落在隔离的 HOME 里（没写真实家目录）")
    ok(hasToken == !firstRun, "首次读不到凭据，写入后下次从文件恢复")
    ok(marker == SecretSession.markerDecided, "登录后写入已决标记 2")
    ok(mode == 0o600, "session.json 权限 0600（实际 \(oct(mode))）")
    ok(dirMode == 0o700, "secrets 目录权限 0700（实际 \(oct(dirMode))）")
    if firstRun {
        ok(!KeychainGate.isUsable && KeychainGate.unavailableStatus == errSecNoSuchKeychain,
           "首次启动：旧凭据库判不可用（-25294），零 SecItem")
        ok(KeychainGate.preflightCount == 0, "判不可用后不再重复预检")
    } else {
        ok(KeychainGate.current == .unknown && KeychainGate.preflightCount == 0,
           "第二次启动：文件在 → 连闸门都没问过（verdict=unknown, preflight=0）")
    }
    exit(bad == 0 ? 0 : 1)
}
PROBE
  cat <<'MAIN'
func runSuite<T: XCTestCase>(_ title: String, _ cases: [(String, (T) -> () throws -> Void)], _ make: @autoclosure () -> T) {
    print("── \(title)")
    for (name, f) in cases {
        let before = failures
        let t = make()
        t.setUp()
        do { try f(t)() } catch { failures += 1; print("FAIL 抛错 \(error)") }
        t.tearDown()
        print(failures == before ? "ok   \(name)" : "FAIL \(name)")
    }
}
MAIN
  echo 'let gateCases: [(String, (KeychainGateTests) -> () throws -> Void)] = ['
  grep -o 'func test[A-Za-z0-9_]*' Tests/PamMacTests/KeychainGateTests.swift | sed 's/func \(.*\)/  ("\1", KeychainGateTests.\1),/'
  echo ']'
  echo 'let secretsCases: [(String, (SecretsFileTests) -> () throws -> Void)] = ['
  grep -o 'func test[A-Za-z0-9_]*' Tests/PamMacTests/SecretsFileTests.swift | sed 's/func \(.*\)/  ("\1", SecretsFileTests.\1),/'
  echo ']'
  cat <<'MAIN'
runSuite("旧凭据库闸门", gateCases, KeychainGateTests())
runSuite("凭据文件主路径", secretsCases, SecretsFileTests())
let total = gateCases.count + secretsCases.count
print(failures == 0 ? "全部通过（\(total) 个用例）" : "\(failures) 处失败")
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
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" \
  $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/XCTestShim.swift" --stub "$OUT/KeychainGateTests.swift" \
      --stub "$OUT/SecretsFileTests.swift" --stub "$OUT/main.swift" Sources/PamMac/SecretsFile.swift) \
  "$OUT/XCTestShim.swift" "$OUT/KeychainGateTests.swift" "$OUT/SecretsFileTests.swift" "$OUT/main.swift"

echo "=== 1：主路径读文件 / 迁移一次 / 不可用跳过 / 登出清空 ==="
"$OUT/run"

echo "=== 2：真进程，HOME 里没有登录钥匙串（隔离 HOME 的副本就是这个形态） ==="
mkdir -p "$OUT/nohome"
HOME="$OUT/nohome" CFFIXED_USER_HOME="$OUT/nohome" "$OUT/run" --probe --first
echo "=== 3：同上，第二次启动（文件已存在 → 不迁移、不问闸门） ==="
HOME="$OUT/nohome" CFFIXED_USER_HOME="$OUT/nohome" "$OUT/run" --probe

echo "=== 4：接线（静态）==="
bad=0
ok()  { echo "  ✓ $*"; }
no()  { echo "  ✗ $*" >&2; bad=$(( bad + 1 )); }
S=Sources/PamMac/Store.swift; B=Sources/PamMac/ShellBinding.swift; V=Sources/PamMac/CredentialVault.swift
SF=Sources/PamMac/SecretsFile.swift; G=Sources/PamMac/KeychainGate.swift; A=Sources/PamMac/AppState.swift

# 整个 App 只剩 SecretsFile.swift 里那两处（defaultReadOne / defaultReadAll）真 SecItem 调用，别处一条都没有
# 只数调用（SecItemXxx( ），注释里提到「SecItem」不算
calls() {
  grep -rn "SecItem[A-Za-z]*(" Sources/PamMac --include=*.swift | awk '{ line=$0; sub(/^[^:]*:[0-9]+:/, "", line); gsub(/^[ \t]+/, "", line); if (line !~ /^\/\//) print $0 }'
}
n=$(calls | grep -v "^Sources/PamMac/SecretsFile.swift:" | wc -l | tr -d ' ' || true)
if [ "$n" -eq 0 ]; then ok "SecItem 调用只剩 SecretsFile.swift（迁移读取器）"; else no "还有 $n 处 SecItem 调用在别处：$(calls | grep -v '^Sources/PamMac/SecretsFile.swift:')"; fi
n=$(calls | grep -c "^Sources/PamMac/SecretsFile.swift:" || true)
[ "$n" -eq 2 ] && ok "SecretsFile.swift 只有 2 处 SecItem 调用（readOne / readAll）" || no "SecretsFile.swift 有 $n 处 SecItem 调用"
grep -q 'nonisolated(unsafe) static var readOne' "$SF" && grep -q 'nonisolated(unsafe) static var readAll' "$SF" \
  && ok "迁移读取点可注入（单测据此断言零调用）" || no "迁移读取点不可注入"

# 主路径：Keychain 读文件，不碰 Security
grep -q 'SecretSession.current()' "$S" && ok "Keychain.get/deviceSecret 读凭据文件" || no "Keychain 没读凭据文件"
grep -q 'import Security' "$S" && no "Store.swift 还 import Security" || ok "Store.swift 不再 import Security"
grep -q 'func signedOutByWeb() { resetThisMac() }' "$A" && grep -q 'ShellBinding.reset(' "$S" \
  && ok "退出登录重置绑定及凭据" || no "退出登录未接入统一重置"
grep -q 'Keychain.set(nil)' "$A" && ok "令牌被拒后清掉刷新令牌" || no "作废令牌没有清掉"
grep -q 'ShellBinding.restore(' "$A" && grep -q 'SecretFile.read(SecretSession.fileName)' "$B" \
  && ok "首启读取绑定快照，旧版文件从凭据层迁移" || no "首启未接入绑定快照"
grep -q 'Keychain.flush()' Sources/PamMac/PamMacApp.swift && ok "退出前 flush 仍在（轮换令牌不丢）" || no "退出前没 flush"

# 服务器密码：文件，且不进 UserDefaults
grep -q 'SecretVault.set(service: legacyService' "$V" && ok "服务器密码写凭据文件" || no "服务器密码没写凭据文件"
[ "$(calls | grep -c "^$V:" || true)" -eq 0 ] && ok "CredentialVault 零 SecItem 调用" || no "CredentialVault 还有 SecItem 调用"

# 闸门：能力类状态码一律判不可用；-25300 正常放过
for code in errSecMissingEntitlement errSecInteractionNotAllowed errSecUserCanceled errSecNotAvailable errSecNoSuchKeychain; do
  grep -q "$code" "$G" || no "闸门漏了 $code"
done
grep -q -- '-25391' "$G" && ok "闸门收了 -25391" || no "闸门没收 -25391"
grep -q 'errSecItemNotFound' "$G" && ok "-25300 当正常语义放过" || no "-25300 没被放过"

# 落盘：0700 / 0600 / 原子写 / 读时收回权限
grep -q '0o700' "$SF" && grep -q '0o600' "$SF" && ok "目录 0700 / 文件 0600" || no "缺 0700 / 0600"
grep -q 'rename(tmp.path, f.path)' "$SF" && ok "原子替换（先写 0600 临时文件再 rename）" || no "不是原子写"
grep -q 'private static func tighten' "$SF" && ok "读时把放宽的权限收回 0600" || no "缺 tighten"

# 日志里不许出现「钥匙串」/「SecItem」/「securityd」：验收口径就是这三个词命中 0 行，
# 自己写日志时带上这些词等于把验收刷成假阳性
n=$(grep -rn 'logSink(\|note("\|logOnce("' "$SF" "$G" | grep -c '钥匙串\|SecItem\|securityd' || true)
[ "$n" -eq 0 ] && ok "日志文案不含 钥匙串 / SecItem / securityd" || no "日志文案里出现 $n 处禁用词"

[ "$bad" -eq 0 ] && echo "接线核对全部通过" || { echo "$bad 处不符" >&2; exit 1; }
