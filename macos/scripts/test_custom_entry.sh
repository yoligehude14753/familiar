#!/bin/bash
# 自选入口（设置 › 用我自己的机器）持久化和优先级单测：自选入口随绑定快照原子落盘、名册去重、重置后不复活。
# 真实源码 + 测试 main 用 swiftc 编成可执行文件跑，用独立的 UserDefaults 域不碰正式包。跑：bash macos/scripts/test_custom_entry.sh；需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-custom-entry.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/main.swift" <<'TEST'
import Foundation
var failed = 0
func check(_ name: String, _ ok: Bool) { print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 } }
SecretFile.homeOverride = CommandLine.arguments[1]
KeychainGate.loginKeychainProbe = { false }
LegacyKeychain.readOne = { _ in fatalError("不应访问旧钥匙串") }
LegacyKeychain.readAll = { _ in fatalError("不应访问凭据库") }
let d = UserDefaults.standard
let suite = ProcessInfo.processInfo.processName
let dataDir = URL(fileURLWithPath: SecretFile.home).appendingPathComponent(".pam-solo")
func restore() -> ShellBinding.Startup { ShellBinding.restore(defaults: d, bundleID: suite, dataDir: dataDir) }
d.set("https://factory.example.com,https://edge.example.net", forKey: "bootstrap")
let relay = "https://relay.example.net/h/abcdefghijklmnop"
check("没有自选入口：出厂入口在前", Store.customEntry == nil && Store.roster.first?.url == "https://factory.example.com")
let custom = Store.CustomEntry(url: relay, host_id: "abcdefghijklmnop", core_pub: "PUB", saved_at: 1)
d.set(try JSONEncoder().encode(custom), forKey: "custom_entry")
check("旧自选入口缺凭据时进首启", restore() == .unconfigured)
check("写入测试令牌", SecretSession.setToken("test-refresh", bundleID: suite))
check("完整旧入口可恢复并迁移", restore() == .remote && Store.customEntry == custom && d.object(forKey: "custom_entry") == nil)
Store.customEntry = Store.CustomEntry(url: relay + "/", host_id: custom.host_id, core_pub: custom.core_pub, saved_at: 2)
check("新快照去掉尾斜杠并保存", restore() == .remote && Store.customEntry?.url == relay && Store.customEntry?.saved_at == 2)
check("自选入口排第一，出厂入口随后", Store.roster.map(\.url) == [relay, "https://factory.example.com", "https://edge.example.net"])
check("自选入口的 core_id 是 custom", Store.roster.first?.core_id == Store.customID)
// 登录后 AppState 按 Core 给的名册整体写回（含自选入口那一条），快照的名册里不该出现它
Store.roster = [RosterEntry(core_id: "c1", url: "https://edge.example.net", priority: 0), RosterEntry(core_id: Store.customID, url: relay, priority: -2), RosterEntry(core_id: "c1", url: relay, priority: 5)]
check("名册与自选入口一起恢复", restore() == .remote && d.object(forKey: "roster") == nil)
check("快照内的名册不重复存自选入口", ShellBinding.current.roster.map(\.url) == ["https://edge.example.net"])
check("名册里的同一地址只出现一次，仍排第一", Store.roster.map(\.url) == [relay, "https://edge.example.net"])
Store.customEntry = nil
check("清掉自选入口后不残留", restore() == .remote && Store.customEntry == nil && Store.roster.map(\.url) == ["https://edge.example.net"])
Store.customEntry = Store.CustomEntry(url: "  ", host_id: nil, core_pub: nil, saved_at: nil)
check("空地址等于清掉", Store.customEntry == nil)
let seed = ["https://owner.example.com"]
check("新装的 Mac 不认包里的入口", !Store.seedApplies(seed, own: []))
check("连的是别人的 Core 也不认", !Store.seedApplies(seed, own: ["https://friend.example.org"]))
check("连过种子那台 Core 才认（去尾斜杠比）", Store.seedApplies(seed, own: ["http://192.168.1.9:8787", "https://owner.example.com/"]))
// 被移除页「用我自己的 Familiar」：忘掉原来那台 Core 后，包里的入口不再生效
d.removeObject(forKey: "bootstrap")
Store.roster = [RosterEntry(core_id: "c1", url: "https://owner.example.com", priority: 0)]
Store.customEntry = Store.CustomEntry(url: relay, host_id: "abcdefghijklmnop", core_pub: "PUB", saved_at: 1)
Store.deviceRemoved = true
check("连过种子那台：包里入口生效", Store.seedApplies(seed, own: Store.ownURLs))
Store.forgetCore()
check("用我自己的 Familiar 后包里入口不再生效", !Store.seedApplies(seed, own: Store.ownURLs) && Store.customEntry == nil && !Store.deviceRemoved)
check("重置后冷启不会恢复自选入口或凭据", restore() == .unconfigured && Store.customEntry == nil && SecretSession.load(bundleID: suite).isEmpty)
d.removePersistentDomain(forName: suite)
print(failed == 0 ? "ALL PASS" : "\(failed) FAILED"); exit(failed > 0 ? 1 : 0)
TEST
ARGS=()
. scripts/lib/clt_overlay.sh
clt_overlay "$OUT"
STUB=scripts/lib/stubs/StoreDeps.swift
BIN="$OUT/pam-custom-entry-$(uuidgen)"
swiftc ${ARGS[@]+"${ARGS[@]}"} -module-name PamMac -o "$BIN" "$STUB" \
  $(python3 -I scripts/lib/swift_deps.py --stub "$STUB" Sources/PamMac/Store.swift) "$OUT/main.swift"
HOME="$OUT" CFFIXED_USER_HOME="$OUT" "$BIN" "$OUT"
