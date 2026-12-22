#!/bin/bash
# 自选入口（设置 › 用我自己的机器）持久化和优先级单测：Store.customEntry 落 UserDefaults、Store.roster 里排第一、写回名册时不混进 roster 键、清掉后不残留。
# 真实源码 + 测试 main 用 swiftc 编成可执行文件跑，用独立的 UserDefaults 域不碰正式包。跑：bash macos/scripts/test_custom_entry.sh；需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-custom-entry.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/main.swift" <<'TEST'
import Foundation
var failed = 0
func check(_ name: String, _ ok: Bool) { print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 } }
let d = UserDefaults.standard
for k in ["custom_entry", "roster", "bootstrap", "core_url"] { d.removeObject(forKey: k) }
d.set("https://factory.example.com,https://edge.example.net", forKey: "bootstrap")
let relay = "https://relay.example.net/h/abcdefghijklmnop"
check("没有自选入口：出厂入口在前", Store.customEntry == nil && Store.roster.first?.url == "https://factory.example.com")
Store.customEntry = Store.CustomEntry(url: relay + "/", host_id: "abcdefghijklmnop", core_pub: "PUB", saved_at: 1)
check("自选入口落 UserDefaults（去尾斜杠）", d.data(forKey: "custom_entry") != nil && Store.customEntry?.url == relay)
check("自选入口排第一，出厂入口随后", Store.roster.map(\.url) == [relay, "https://factory.example.com", "https://edge.example.net"])
check("自选入口的 core_id 是 custom", Store.roster.first?.core_id == Store.customID)
// 登录后 AppState 按 Core 给的名册整体写回（含自选入口那一条），roster 键里不该出现它
Store.roster = [RosterEntry(core_id: "c1", url: "https://edge.example.net", priority: 0), RosterEntry(core_id: Store.customID, url: relay, priority: -2), RosterEntry(core_id: "c1", url: relay, priority: 5)]
let saved = (d.data(forKey: "roster").flatMap { try? JSONDecoder().decode([RosterEntry].self, from: $0) } ?? []).map(\.url)
check("写回名册不把自选入口存进 roster 键", saved == ["https://edge.example.net"])
check("名册里的同一地址只出现一次，仍排第一", Store.roster.map(\.url) == [relay, "https://edge.example.net"])
Store.customEntry = nil
check("清掉自选入口后不残留", d.data(forKey: "custom_entry") == nil && Store.roster.map(\.url) == ["https://edge.example.net"])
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
for k in ["custom_entry", "roster", "bootstrap"] { d.removeObject(forKey: k) }
print(failed == 0 ? "ALL PASS" : "\(failed) FAILED"); exit(failed > 0 ? 1 : 0)
TEST
ARGS=(); CLT="$(xcode-select -p)"; STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}\n' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O "${ARGS[@]}" -module-name PamMac -o "$OUT/run" scripts/lib/stubs/StoreDeps.swift $(python3 -I scripts/lib/swift_deps.py --stub scripts/lib/stubs/StoreDeps.swift --stub "$OUT/main.swift" Sources/PamMac/DesktopCore.swift Sources/PamMac/Store.swift Sources/PamMac/Variant.swift Sources/PamMac/ConsentOnce.swift Sources/PamMac/FirstRun.swift Sources/PamMac/DevOverride.swift Sources/PamMac/L.swift) "$OUT/main.swift"
"$OUT/run"
