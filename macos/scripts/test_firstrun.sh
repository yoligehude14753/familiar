#!/bin/bash
# FirstRun + OwnMachineEntry 单测（接线后）
# 测试用独立 UserDefaults suite、临时 HOME（凭据文件落在里面），不碰 dev.yoli.pam.mac 的数据目录与钥匙串。
# 跑法：bash macos/scripts/test_firstrun.sh
set -euo pipefail
cd "$(dirname "$0")/.."

OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-firstrun.XXXXXX")"
mkdir -p "$OUT"

# 真实家目录里的 session.json 只读取证：脚本开头记哈希/不存在状态，退出时断言完全未变（测试必须全程隔离）。
REAL_SESSION="$HOME/Library/Application Support/Familiar/secrets/session.json"
session_sig() {
  if [ -f "$1" ]; then shasum -a 256 "$1" | awk '{print $1}'; else echo "absent"; fi
}
REAL_SESSION_BEFORE="$(session_sig "$REAL_SESSION")"
cleanup() {
  local rc=$?
  local after
  after="$(session_sig "$REAL_SESSION")"
  if [ "$after" = "$REAL_SESSION_BEFORE" ]; then
    echo "✓ 真实 session.json 未受影响（${REAL_SESSION_BEFORE}）"
  else
    echo "✗ 真实 session.json 被改动：前 ${REAL_SESSION_BEFORE} 后 ${after}" >&2
    rc=1
  fi
  rm -rf "$OUT"
  exit "$rc"
}
trap cleanup EXIT

# ── CLT VFS 覆盖 ──────────────────────────────────────────────────────────
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' \
    "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi

cat >"$OUT/main.swift" <<'MAIN'
import Foundation
import Security

// ── RosterEntry 最小 stub（真正的在 DesktopCore.swift，需要 Store，测试里不引入）──
struct RosterEntry: Codable, Equatable {
    static let localID = "mac-local"
    var core_id: String
    var url: String
    var priority: Int
    var kind: String? = nil
    static func kindOf(_ u: String) -> String? { u.hasPrefix("https") ? "public" : "lan" }
    static func isPublic(_ u: String) -> Bool { kindOf(u) == "public" }
    /// 同 DesktopCore.swift 的真实现：OwnMachineEntry.accepts 用它认「本机核」接管记录
    static func isLoopback(_ u: String) -> Bool {
        guard let h = URL(string: u)?.host?.trimmingCharacters(in: CharacterSet(charactersIn: "[]")) else { return false }
        return h == "127.0.0.1" || h == "localhost" || h == "::1"
    }
}

// ── 测试隔离 ────────────────────────────────────────────────────────────────
let testBundleID = "dev.yoli.pam.firstrun_unittest_\(Int.random(in: 100000...999999))"
let testService  = FirstRun.keychainService(bundleID: testBundleID)
let emptyUD      = UserDefaults(suiteName: "dev.yoli.pam.firstrun_test.empty")!
let rosterUD     = UserDefaults(suiteName: "dev.yoli.pam.firstrun_test.roster")!
let adoptedUD    = UserDefaults(suiteName: "dev.yoli.pam.firstrun_test.adopted")!

var fails = 0
func ok(_ cond: Bool, _ label: String) {
    if cond { print("  ✓ \(label)") } else { print("  ✗ \(label)"); fails += 1 }
}

/// 凭据文件：临时 HOME + 旧凭据库明确不可用（隔离 HOME 里没有登录钥匙串），一次 SecItem 都不打
let secretsHome = NSTemporaryDirectory() + "pam-firstrun-secrets-" + UUID().uuidString
func secretsSetUp() {
    SecretFile.homeOverride = secretsHome
    SecretFile.supportDirOverride = "FamiliarTest"
    SecretFile.logSink = { _ in }
    KeychainGate.logSink = { _ in }
    KeychainGate.reset()
    KeychainGate.loginKeychainProbe = { false }   // 没有登录钥匙串 → 迁移静默跳过，不碰 secd
    LegacyKeychain.readOne = { _ in .missing }
    LegacyKeychain.readAll = { _ in (items: [:], decisive: true) }
    SecretSession.resetForTests()
}
func tokenWrite(_ token: String) { _ = SecretSession.setToken(token, bundleID: testBundleID) }
func tokenClear() { _ = SecretSession.clearSession(bundleID: testBundleID) }

let now = Date().timeIntervalSince1970
// 必须最先建立隔离凭据目录：在此之前绝不能调用任何 SecretSession.* / SecretFile.*（tokenClear 也算）
secretsSetUp()
ok(SecretFile.directory.path.hasPrefix(secretsHome), "凭据目录落在隔离临时目录内（绝不碰真实 session.json）")

// 清理（都在隔离目录内）
[emptyUD, rosterUD, adoptedUD].forEach {
    $0.removeObject(forKey: "roster"); $0.removeObject(forKey: OwnMachineEntry.key); $0.synchronize()
}
let sessionPath = SecretFile.url(SecretSession.fileName).path
ok(!FileManager.default.fileExists(atPath: sessionPath), "隔离凭据目录初始没有 session.json")
tokenClear()
ok(!FileManager.default.fileExists(atPath: sessionPath), "目标文件不存在时 clearSession 不新建空文件")

// ── 0. keychainService：中英文正式包不共用条目（bugs-0.3.7 B2）────────────────
print("\n── 0. FirstRun.keychainService")
ok(FirstRun.keychainService(bundleID: "dev.yoli.pam.mac") == "dev.yoli.pam.refresh_token",            "中文包沿用旧条目名")
ok(FirstRun.keychainService(bundleID: "") == "dev.yoli.pam.refresh_token",                            "裸二进制按中文包算")
ok(FirstRun.keychainService(bundleID: "dev.yoli.pam.mac.global") == "dev.yoli.pam.refresh_token.dev.yoli.pam.mac.global", "英文包用自己的条目")
ok(FirstRun.keychainService("dev.yoli.pam.vault", bundleID: "dev.yoli.pam.mac") == "dev.yoli.pam.vault",  "凭据库：中文包沿用旧名")
ok(FirstRun.keychainService("dev.yoli.pam.vault", bundleID: "dev.yoli.pam.mac.global") == "dev.yoli.pam.vault.dev.yoli.pam.mac.global", "凭据库：英文包分开")
ok(testService == "dev.yoli.pam.refresh_token." + testBundleID,                                       "测试构建各用各的")

// ── 1. FirstRun.detect（roster + keychain）───────────────────────────────────
print("\n── 1. FirstRun.detect")
emptyUD.removeObject(forKey: "roster"); emptyUD.synchronize()
ok( FirstRun.detect(defaults: emptyUD, bundleID: testBundleID),  "无 roster + 无 token → 首次")

rosterUD.set(Data("[]".utf8), forKey: "roster"); rosterUD.synchronize()
ok(!FirstRun.detect(defaults: rosterUD, bundleID: testBundleID), "有 roster → 非首次")
rosterUD.removeObject(forKey: "roster"); rosterUD.synchronize()

tokenWrite("tok")
ok(!FirstRun.detect(defaults: emptyUD, bundleID: testBundleID),  "凭据文件里有令牌 → 非首次")
_ = SecretSession.setSecret("pds-only", bundleID: testBundleID)
_ = SecretSession.clearToken(bundleID: testBundleID)  // 只留 device_secret，去掉 refresh_token
let credsOnlySecret = FirstRun.credentialState(bundleID: testBundleID)
ok(credsOnlySecret.hasDeviceSecret && !credsOnlySecret.hasRefreshToken, "只写 device_secret：凭据状态认得出来")
ok(FirstRun.hasSavedCredential(bundleID: testBundleID), "只有 device_secret 也算可恢复凭据")
ok(!FirstRun.detect(defaults: emptyUD, bundleID: testBundleID), "只有 device_secret（无 refresh_token）→ 非首次")
tokenClear()
ok( FirstRun.detect(defaults: emptyUD, bundleID: testBundleID),  "登出清空后 → 又是首次（文件里没有令牌了）")

// clearDangling 不清掉有效 device_secret
_ = SecretSession.setToken("rt-valid", bundleID: testBundleID)
_ = SecretSession.setSecret("pds-valid", bundleID: testBundleID)
_ = SecretSession.clearDangling(bundleID: testBundleID)
let afterDangling = SecretSession.load(bundleID: testBundleID)
ok(afterDangling.secret == "pds-valid", "clearDangling 保留有效 device_secret")
ok(afterDangling.refresh == nil, "clearDangling 清掉 refresh_token 残骸")
tokenClear()

// ── 2. OwnMachineEntry.isFirstRun ────────────────────────────────────────────
print("\n── 2. OwnMachineEntry.isFirstRun")
ok( OwnMachineEntry.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil),
    "全空 → 首次")
ok(!OwnMachineEntry.isFirstRun(hasSession: true,  hasRefreshToken: false, hasRoster: false, adopted: nil),
    "有 session → 非首次")
ok(!OwnMachineEntry.isFirstRun(hasSession: false, hasRefreshToken: true,  hasRoster: false, adopted: nil),
    "有 refreshToken → 非首次")
ok(!OwnMachineEntry.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true,  adopted: nil, localCorePresent: true),
    "有 roster + 本机核还在 → 非首次")
ok(OwnMachineEntry.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true,  adopted: nil, localCorePresent: false),
    "只剩本机 loopback 悬挂 roster、无凭据且本机核不在 → 干净首次态")
ok(!OwnMachineEntry.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: nil, hasDeviceSecret: true),
    "只有 device_secret → 有可恢复凭据，非首次")
ok(!OwnMachineEntry.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil, localCorePresent: false, hasDeviceSecret: true),
    "只有 device_secret + 悬挂 roster → 不清，非首次")
ok(!OwnMachineEntry.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil,
                                                localCorePresent: false, hasDeviceSecret: true),
    "只有 device_secret → 启动清理不动 roster")
ok(!OwnMachineEntry.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil,
                               localCorePresent: false, hasExternalBinding: true),
    "无凭据但有外部绑定 → 非首次（交给 reverify）")
ok(!OwnMachineEntry.shouldCleanDanglingStartup(hasSession: false, hasRefreshToken: false, hasRoster: true, adopted: nil,
                                                localCorePresent: false, hasExternalBinding: true),
    "无凭据但有外部绑定 → 不清理残骸 / 不调 forgetCore")

// ── 3. 连过一次后重启不出首次页（adopted != nil）────────────────────────────
print("\n── 3. 连过一次后重启不出首次页")
let adopted = AdoptedMachine(hostId: "abc123", corePub: "pub1", relayURL: "https://relay.example.com",
                              coreId: "own-abc123", adoptedAt: now, lastOkURL: "http://10.0.1.5:18810")
ok(!OwnMachineEntry.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: adopted),
    "adopted 非 nil → 非首次")

// save/load 往返
OwnMachineEntry.save(adopted, adoptedUD)
let loaded = OwnMachineEntry.load(adoptedUD)
ok(loaded == adopted, "save/load 往返一致")
ok(!OwnMachineEntry.isFirstRun(hasSession: false, hasRefreshToken: false, hasRoster: false, adopted: loaded),
    "重启后 load 到的 adopted → isFirstRun=false")

// ── 4. markReachable 更新 lastOkURL ─────────────────────────────────────────
print("\n── 4. markReachable")
let adoptedNoLast = AdoptedMachine(hostId: "def456", corePub: "pub2", relayURL: "https://relay.example.com",
                                    coreId: nil, adoptedAt: now, lastOkURL: nil)
OwnMachineEntry.save(adoptedNoLast, adoptedUD)
OwnMachineEntry.markReachable(url: "http://192.168.1.100:18810", adoptedUD)
let afterMark = OwnMachineEntry.load(adoptedUD)
ok(afterMark?.lastOkURL == "http://192.168.1.100:18810", "markReachable 写入 lastOkURL")
ok(afterMark?.hostId == "def456",                        "markReachable 不改其他字段")

// 幂等：地址没变时不再写
OwnMachineEntry.markReachable(url: "http://192.168.1.100:18810", adoptedUD)
ok(OwnMachineEntry.load(adoptedUD)?.lastOkURL == "http://192.168.1.100:18810", "markReachable 幂等")

// 没接管过时什么都不做
adoptedUD.removeObject(forKey: OwnMachineEntry.key); adoptedUD.synchronize()
OwnMachineEntry.markReachable(url: "http://1.2.3.4:18810", adoptedUD)
ok(OwnMachineEntry.load(adoptedUD) == nil, "无 adopted 时 markReachable 无操作")

// ── 5. connectionPlan 排序 ───────────────────────────────────────────────────
print("\n── 5. connectionPlan 排序")
let roster = [
    RosterEntry(core_id: "c0", url: "https://familiar.example.com", priority: 0),
    RosterEntry(core_id: "c1", url: "http://10.0.1.5:18810",    priority: 1),
]
// 无 adopted → 原样
let planNil = OwnMachineEntry.connectionPlan(adopted: nil, roster: roster, bootstrap: [])
ok(planNil.map(\.url) == roster.map(\.url), "无 adopted → 顺序不变")

// 有 adopted + lastOkURL → lastOkURL 排首位，出厂地址剔除
let bootstrap = ["https://familiar.example.com"]
let planAdopted = OwnMachineEntry.connectionPlan(adopted: adopted, roster: roster, bootstrap: bootstrap)
ok(planAdopted.first?.url == "http://10.0.1.5:18810", "lastOkURL 排首位")
ok(!planAdopted.contains(where: { $0.url == "https://familiar.example.com" }), "出厂 bootstrap 地址被剔除")
// 中继入口追加
ok(planAdopted.contains(where: { $0.url.contains("/h/abc123") }), "中继入口追加在末尾")

// ── 6. allowsLocalCore ──────────────────────────────────────────────────────
print("\n── 6. allowsLocalCore")
ok( OwnMachineEntry.allowsLocalCore(adopted: nil),     "无 adopted → 允许本地核（老用户不变）")
ok(!OwnMachineEntry.allowsLocalCore(adopted: adopted), "接管外部自有机器 → 不允许本地核（自有机器不回退）")
ok( OwnMachineEntry.allowsLocalCore(adopted: AdoptedMachine(hostId: OwnMachineEntry.soloHostID, corePub: "", relayURL: "", coreId: OwnMachineEntry.soloHostID, adoptedAt: now, lastOkURL: "http://127.0.0.1:18820")),
    "本机核 mac-solo → 允许本地核拉起 / 自愈")

// ── 汇总 ─────────────────────────────────────────────────────────────────────
// 清理
[emptyUD, rosterUD, adoptedUD].forEach {
    $0.removeObject(forKey: "roster"); $0.removeObject(forKey: OwnMachineEntry.key); $0.synchronize()
}
tokenClear()

try? FileManager.default.removeItem(atPath: secretsHome)

print(fails == 0 ? "\n全部通过 ✓" : "\n\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN

echo "编译 FirstRun.swift + OwnMachineEntry.swift + 测试…"
swiftc -O ${ARGS[@]+"${ARGS[@]}"} \
  -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/FirstRun.swift Sources/PamMac/OwnMachineEntry.swift) \
 \
 \
  "$OUT/main.swift"

echo "运行测试（进程级 HOME / CFFIXED_USER_HOME 隔离）："
mkdir -p "$OUT/home"
HOME="$OUT/home" CFFIXED_USER_HOME="$OUT/home" "$OUT/run"
