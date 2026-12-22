#!/bin/bash
# P5 回归（凭据零丢失）：真实源码（SecretsFile.swift + 它引用到的 KeychainGate / Variant）用 swiftc 编成可执行文件跑，
# 钥匙串读取点全部注入，一次 SecItem 都不打、也不碰真实 ~/Library/Application Support。
#
# 覆盖的四条（就是 0.6.1 实机上「重启就掉登录」的那条链）：
#   ① 钥匙串不可用（-25294 / -34018 / 用户拒绝）时**一个字节都不落盘**：不许再把空文件标成 migrated_from_keychain:1
#      （旧行为：写死了标记 → 下次启动读到「已迁过」→ 再也不读旧库 → 老令牌还在，用户永久登出）；
#   ② 下一次启动（钥匙串又能用了）照旧补迁一次，老令牌找得回来；
#   ③ 磁盘上已经是旧版写空的 `migrated_from_keychain: 1`：钥匙串可用时补迁并升到 2；
#   ④ 旧库这次仍不可用：文件原样不动（还是 1），绝不改成 2。
# 跑：bash macos/scripts/test_secrets_p5.sh
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-secrets-p5.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT

# 只提供 FirstRun.keychainService（真实实现在 FirstRun.swift，会把 Store / AppState 一大串拖进来）
cat >"$OUT/stub.swift" <<'STUB'
enum FirstRun {
    static func keychainService(_ base: String = "dev.yoli.pam.refresh_token", bundleID: String) -> String {
        bundleID.isEmpty || bundleID == "dev.yoli.pam.mac" ? base : base + "." + bundleID
    }
}
STUB

cat >"$OUT/main.swift" <<'TEST'
import Foundation
import Security

var failed = 0
func check(_ name: String, _ ok: Bool) { print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 } }

let home = NSTemporaryDirectory() + "pam-p5-" + UUID().uuidString
SecretFile.homeOverride = home
SecretFile.supportDirOverride = "FamiliarTest"
SecretFile.logSink = { _ in }
KeychainGate.logSink = { _ in }
let bundle = "dev.yoli.pam.p5.unittest"
// 旧凭据库里的服务名按 FirstRun.keychainService 拼（非正式 bundle id 会带后缀），别写死
let svc = FirstRun.keychainService(bundleID: bundle)
let svcSecret = svc + ".device_secret"
let path = SecretFile.url("session").path
var reads = 0

/// 起一个「新进程」：清掉进程内记忆，并把钥匙串状态 / 读取点换成这一轮的桩
func launch(usable: Bool, found: [String: String] = [:]) {
    SecretSession.resetForTests()
    KeychainGate.logSink = { _ in }
    KeychainGate.loginKeychainProbe = { usable }
    _ = KeychainGate.isUsable            // 不可用就在这里判掉（免得后面每处各判一次）
    reads = 0
    LegacyKeychain.readOne = { service in
        reads += 1
        if let v = found[service] { return .found(v) }
        return .missing
    }
    LegacyKeychain.readAll = { _ in reads += 1; return ([:], true) }
}
func marker() -> Int? { (SecretFile.read("session")?["migrated_from_keychain"] as? NSNumber)?.intValue }
func wipe() { _ = SecretFile.remove("session"); _ = SecretFile.remove("vault") }

// ① 钥匙串不可用：不写文件、不读旧库
wipe()
launch(usable: false)
var s = SecretSession.load(bundleID: bundle)
check("钥匙串不可用：一次旧库都不读", reads == 0)
check("钥匙串不可用：不写 session.json（不写死空标记）", !FileManager.default.fileExists(atPath: path))
check("钥匙串不可用：本次按未登录处理", s.refresh == nil && s.secret == nil)

// ② 下一次启动、钥匙串可用：补迁成功，标记升到 2
launch(usable: true, found: [svc: "rt-old", svcSecret: "pds-old"])
s = SecretSession.load(bundleID: bundle)
check("第二次启动：老令牌找回来了", s.refresh == "rt-old" && s.secret == "pds-old")
check("第二次启动：标记写成 2（= 明确答复）", marker() == SecretSession.markerDecided)
check("第二次启动：两条都问过", reads == 2)

// 重启后仍零 SecItem（标记 2 别回头再读旧库）
launch(usable: true, found: [svc: "rt-should-never-be-read"])
_ = SecretSession.load(bundleID: bundle)
check("标记 2 之后：重启也不读旧库", reads == 0)

// ③ 旧版写空的 v1 文件：钥匙串可用 → 自愈补迁，标记升到 2
wipe()
_ = SecretFile.write("session", ["version": 1, SecretSession.markerKey: SecretSession.markerLegacyOnce])
check("先造出旧版的空 v1 文件", marker() == SecretSession.markerLegacyOnce)
launch(usable: true, found: [svc: "rt-healed", svcSecret: "pds-healed"])
s = SecretSession.load(bundleID: bundle)
check("v1 空文件自愈：令牌补回来了", s.refresh == "rt-healed" && s.secret == "pds-healed")
check("v1 空文件自愈：标记升到 2", marker() == SecretSession.markerDecided)
_ = SecretSession.load(bundleID: bundle)
check("v1 空文件自愈：同进程不重复问钥匙串", reads == 2)

// ④ 旧库仍不可用：文件原样（还是 1），绝不改成 2
wipe()
_ = SecretFile.write("session", ["version": 1, SecretSession.markerKey: SecretSession.markerLegacyOnce])
launch(usable: false)
s = SecretSession.load(bundleID: bundle)
check("v1 空文件 + 钥匙串不可用：还是没有令牌", s.refresh == nil)
check("v1 空文件 + 钥匙串不可用：文件没被动过（还是旧标记 1）", marker() == SecretSession.markerLegacyOnce)

// ⑤ 旧库确实没有（明确答复 .notFound）：升到 2，之后不再白打 secd
wipe()
_ = SecretFile.write("session", ["version": 1, SecretSession.markerKey: SecretSession.markerLegacyOnce])
launch(usable: true)
s = SecretSession.load(bundleID: bundle)
check("旧库确实没有：查过就记 2", marker() == SecretSession.markerDecided && s.isEmpty)
launch(usable: true)
_ = SecretSession.load(bundleID: bundle)
check("旧库确实没有：之后不再读旧库", reads == 0)

// ⑥ 用户手动登录之后，旧令牌绝不覆盖新登录
wipe()
launch(usable: false)
_ = SecretSession.load(bundleID: bundle)
_ = SecretSession.setToken("rt-new", bundleID: bundle)
check("登录后标记也是 2", marker() == SecretSession.markerDecided)
launch(usable: true, found: [svc: "rt-stale"])
check("旧令牌不覆盖新登录", SecretSession.load(bundleID: bundle).refresh == "rt-new")
check("旧令牌不覆盖新登录：一条旧库都没读", reads == 0)

// ⑦ 服务器密码同一个修法：没有明确答复就不写带标记的空 vault.json
wipe()
launch(usable: false)
check("vault：没有明确答复时是空的", SecretVault.items(service: "v").isEmpty)
check("vault：不写死空文件", !FileManager.default.fileExists(atPath: SecretFile.url("vault").path))

try? FileManager.default.removeItem(atPath: home)
exit(failed == 0 ? 0 : 1)
TEST

# CLT 残留的 module.modulemap 重复定义 SwiftBridging：同 build_app.sh 用 vfsoverlay 遮成空文件
CLT="$(xcode-select -p)"; STALE="$CLT/usr/include/swift/module.modulemap"; ARGS=()
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s/empty.modulemap"}]}\n' "$STALE" "$OUT" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" \
  $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/stub.swift" Sources/PamMac/SecretsFile.swift) \
  "$OUT/stub.swift" "$OUT/main.swift"
"$OUT/run"
