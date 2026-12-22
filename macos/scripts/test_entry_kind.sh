#!/bin/bash
# 入口类型判断和公网回退单测（DesktopCore.swift 的 RosterEntry.kindOf / isPublic / publicDirect / httpBases）：真实源码 + 测试 main 用 swiftc 编成可执行文件跑。
# 全用编造的地址：逻辑只看地址类型，不认具体主机。跑：bash macos/scripts/test_entry_kind.sh；需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-entry-kind.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/main.swift" <<'TEST'
import Foundation
var failed = 0
func check(_ name: String, _ ok: Bool) { print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 } }

let lan = "http://192.168.1.20:18810", tail = "http://100.101.102.103:18810", pubA = "https://core.example.com",
    pubB = "https://203.0.113.7:8443", relay = "https://relay.example.net/h/abcdefghijklmnop"
check("局域网 IP", RosterEntry.kindOf(lan) == "lan")
check("http 域名算局域网", RosterEntry.kindOf("http://nas.local:18810") == "lan")
check("100.64/10 tailscale", RosterEntry.kindOf(tail) == "tailscale")
check("https 域名公网", RosterEntry.kindOf(pubA) == "public")
check("公网 IP", RosterEntry.kindOf(pubB) == "public")
check("中继路径", RosterEntry.kindOf(relay) == "relay")
check("回环 local", RosterEntry.kindOf("http://127.0.0.1:18810") == "local")
check("ULA v6 局域网", RosterEntry.kindOf("http://[fd00::5]:18810") == "lan")
check("isPublic：公网 + 中继", [lan, tail, pubA, pubB, relay].filter(RosterEntry.isPublic) == [pubA, pubB, relay])
let known = [lan, tail, pubA, relay, pubB, pubA]
check("publicDirect 按顺序去重、不含中继", RosterEntry.publicDirect(known) == [pubA, pubB])
check("中继的 HTTP 换成每条公网入口", RosterEntry.httpBases(relay, known: known) == [pubA, pubB])
check("公网入口自己", RosterEntry.httpBases(pubB, known: known) == [pubB])
check("局域网自己", RosterEntry.httpBases(lan, known: known) == [lan])
check("没公网入口时中继原样", RosterEntry.httpBases(relay, known: [lan]) == [relay])
UserDefaults.standard.set("\(lan),\(pubA)/", forKey: "bootstrap")
check("出厂入口可覆盖、去尾斜杠", Store.bootstrap == [lan, pubA])
UserDefaults.standard.removeObject(forKey: "bootstrap")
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
