#!/bin/bash
# 「移除这台 Mac 上的 Familiar」的判断与请求（SoloRemoval.swift，docs/design/install-uninstall.md §3.4）：
#   入口什么时候出现；只有连着的就是本机服务（回环 + 18820）才能发 machine.uninstall（它删的是连着的那一台，连着云端 / 别的机器时发了就是误删）；
#   发的是 machine.uninstall_info 取名称 → machine.uninstall {confirm, confirm_name}；通道登记没解除只提示、不算失败；任何一步出错都回 failed。
# 不联网、不碰 launchd 和 ~/.pam-solo。跑法：bash macos/scripts/test_solo_removal.sh；需要 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=$(mktemp -d "${TMPDIR:-/tmp}/pam-test-solo-removal.XXXXXX")
trap 'rm -rf "$OUT"' EXIT
cat > "$OUT/main.swift" <<'SWIFT'
import Darwin
import Foundation

var failed = 0
func check<T: Equatable>(_ name: String, _ got: T, _ want: T) { if got != want { print("FAIL \(name): got \(got) want \(want)"); failed += 1 } }

// 入口：装过本机服务（plist 在）且记成这台 Mac 自己的 Familiar 才有
check("available", SoloRemoval.available(plistExists: true, adoptedHostID: "mac-solo", soloHostID: "mac-solo"), true)
check("no plist", SoloRemoval.available(plistExists: false, adoptedHostID: "mac-solo", soloHostID: "mac-solo"), false)
check("other machine adopted", SoloRemoval.available(plistExists: true, adoptedHostID: "abc123", soloHostID: "mac-solo"), false)
check("nothing adopted", SoloRemoval.available(plistExists: true, adoptedHostID: nil, soloHostID: "mac-solo"), false)

// 只有回环 + 18820 才是这台 Mac 上的本机服务
check("loopback", SoloRemoval.isThisMac("http://127.0.0.1:18820"), true)
check("loopback slash", SoloRemoval.isThisMac("http://127.0.0.1:18820/"), true)
check("localhost", SoloRemoval.isThisMac("http://localhost:18820"), true)
check("other port", SoloRemoval.isThisMac("http://127.0.0.1:18810"), false)
check("cloud", SoloRemoval.isThisMac("https://familiar.yoliyoli.uk"), false)
check("lan", SoloRemoval.isThisMac("http://192.168.1.5:18820"), false)
check("relay", SoloRemoval.isThisMac("https://relay.yoliyoli.uk/h/abcd"), false)
check("nil", SoloRemoval.isThisMac(nil), false)
check("garbage", SoloRemoval.isThisMac("not a url"), false)

// 请求：先取名称再卸载，参数是 confirm + 取到的名称
final class Calls { var list: [(String, [String: Any])] = [] }
struct Boom: Error {}
func run(info: [String: Any]?, uninstall: [String: Any]?, _ calls: Calls = Calls()) async -> SoloRemoval.Outcome {
    await SoloRemoval.run { m, p in
        calls.list.append((m, p))
        if m == "machine.uninstall_info" { if let info { return info }; throw Boom() }
        if let uninstall { return uninstall }
        throw Boom()
    }
}

let calls = Calls()
let ok = await run(info: ["name": "my-mac"], uninstall: ["ok": true, "relay": "released"], calls)
check("removed", ok, .removed(channelKept: false))
check("two calls", calls.list.map { $0.0 }, ["machine.uninstall_info", "machine.uninstall"])
check("confirm", calls.list.last?.1["confirm"] as? String, "uninstall")
check("name", calls.list.last?.1["confirm_name"] as? String, "my-mac")

let r1 = await run(info: ["name": "n"], uninstall: ["ok": true, "relay": "none"])
check("never registered", r1, .removed(channelKept: false))
let r2 = await run(info: ["name": "n"], uninstall: ["ok": true, "relay": "连不上通道（x），通道上的登记没解除"])
check("channel not released", r2, .removed(channelKept: true))
let r3 = await run(info: ["name": "n"], uninstall: ["ok": true])
check("no relay field", r3, .removed(channelKept: false))
let r4 = await run(info: ["name": "n"], uninstall: ["ok": false])
check("ok false", r4, .failed)
let r5 = await run(info: ["name": "n"], uninstall: nil)
check("uninstall throws", r5, .failed)
let r6 = await run(info: nil, uninstall: ["ok": true])
check("info throws", r6, .failed)
let r7 = await run(info: ["name": ""], uninstall: ["ok": true])
check("empty name", r7, .failed)

let none = Calls()
_ = await run(info: nil, uninstall: ["ok": true], none)
check("no uninstall after info failed", none.list.map { $0.0 }, ["machine.uninstall_info"])

if failed > 0 { print("\(failed) failed"); exit(1) }
print("ok")
SWIFT
CLT="$(xcode-select -p)"
ARGS=()
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap（SwiftBridging 重复定义）
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -swift-version 5 -O ${ARGS[@]+"${ARGS[@]}"} "$OUT/main.swift" -o "$OUT/t" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/SoloRemoval.swift Sources/PamMac/Variant.swift)
"$OUT/t"
