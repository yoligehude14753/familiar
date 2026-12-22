#!/bin/bash
# 更新什么时候自动装、什么时候发「新版本准备好了」、「稍后」管多久（UpdatePolicy.swift，docs/design/ota-sync.md）：真实源码 + 测试 main 用 swiftc 编成可执行文件跑。
# 跑：bash macos/scripts/test_update_policy.sh；需要 Command Line Tools 的 swiftc。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-update-policy.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/main.swift" <<'TEST'
import Foundation
var failed = 0
func check(_ name: String, _ ok: Bool) { print(ok ? "ok   \(name)" : "FAIL \(name)"); if !ok { failed += 1 } }
typealias P = UpdatePolicy
let hour = P.autoInstallAfter, idle = P.idleBeforeInstall

check("不在前台、没在用、下好够久：自动装", P.autoInstall(active: false, idle: idle, readyFor: hour, blocked: false))
check("Familiar 在前台：不自动装（弹窗问）", !P.autoInstall(active: true, idle: idle, readyFor: hour, blocked: false))
check("正在用电脑：不装", !P.autoInstall(active: false, idle: idle - 1, readyFor: hour, blocked: false))
check("刚下好：先等（线上可能回滚、发版工具可能正在换包）", !P.autoInstall(active: false, idle: idle, readyFor: hour - 1, blocked: false))
check("装不进去：不自动装", !P.autoInstall(active: false, idle: idle, readyFor: hour, blocked: true))

check("装不进去：马上发通知", P.notify(active: false, readyFor: 0, blocked: true, build: 2, notifiedBuild: 1))
check("装得进去：先等自动装，不发", !P.notify(active: false, readyFor: hour - 1, blocked: false, build: 2, notifiedBuild: 1))
check("一直在用别的程序、过了自动装的时间：发", P.notify(active: false, readyFor: hour, blocked: false, build: 2, notifiedBuild: 1))
check("同一版只发一次", !P.notify(active: false, readyFor: hour, blocked: true, build: 2, notifiedBuild: 2))
check("在前台不发（弹窗）", !P.notify(active: true, readyFor: hour, blocked: true, build: 2, notifiedBuild: 1))

check("没点过稍后：问", P.ask(build: 2, snoozedBuild: 0, snoozedFor: 0, leftSince: false))
check("稍后之后没离开过：不问", !P.ask(build: 2, snoozedBuild: 2, snoozedFor: P.snoozeAtLeast, leftSince: false))
check("离开过但太快：不问", !P.ask(build: 2, snoozedBuild: 2, snoozedFor: P.snoozeAtLeast - 1, leftSince: true))
check("离开过、过了半小时：再问", P.ask(build: 2, snoozedBuild: 2, snoozedFor: P.snoozeAtLeast, leftSince: true))
check("更新的一版：马上问", P.ask(build: 3, snoozedBuild: 2, snoozedFor: 0, leftSince: false))

check("1 分钟内只自动查一次", P.autoThrottled(now: 100 + P.autoGap - 1, last: 100) && !P.autoThrottled(now: 100 + P.autoGap, last: 100))
check("第一次不拦", !P.autoThrottled(now: 5, last: -.infinity))
check("时钟往回走不拦", !P.autoThrottled(now: 50, last: 100))

// Core 回的 404 是不是「这个安装没有更新服务」（不是检查失败）：关于页据此说「不提供自动更新」，不给重试
func body(_ s: String) -> Data { s.data(using: .utf8)! }
check("清单回 no_update_service：没有服务，带上原因码", P.noServiceReason(code: 404, body: body(#"{"error":{"code":"no_update_service","reason":"dev_build"}}"#)) == "dev_build")
check("没有原因码也认（空串 → 端上说通用的那句）", P.noServiceReason(code: 404, body: body(#"{"error":{"code":"no_update_service"}}"#)) == "")
check("有渠道只是连不上（not_found）：还是检查失败", P.noServiceReason(code: 404, body: body(#"{"error":{"code":"not_found","message":"没有 macos-zh 的安装包"}}"#)) == nil)
check("404 但不是 JSON：还是检查失败", P.noServiceReason(code: 404, body: body("nope")) == nil)
check("200 的清单不当作没有服务", P.noServiceReason(code: 200, body: body(#"{"error":{"code":"no_update_service"}}"#)) == nil)

// E7：更新地址只认 https 与「回环 / 局域网 / tailscale」的 http（公网明文一律不认）
check("https 清单 / 包：认", P.transportAllowed("https://dl.example.com/v1/app/i/abc/x.zip"))
check("本机核 http://127.0.0.1:18820：认", P.transportAllowed("http://127.0.0.1:18820/v1/app/x.zip"))
check("局域网 http://192.168.1.20:18820：认（家里那台必须能更新）", P.transportAllowed("http://192.168.1.20:18820/x.zip"))
check("tailscale 100.64/10：认", P.transportAllowed("http://100.88.1.2:18820/x.zip"))
check("公网明文 http 域名：不认", !P.transportAllowed("http://dl.example.com/x.zip"))
check("公网明文 http IP：不认", !P.transportAllowed("http://59.110.42.197:28810/x.zip"))
check("ftp / file / 空：不认", !P.transportAllowed("ftp://e.com/x") && !P.transportAllowed("file:///x") && !P.transportAllowed(""))

// E7：远端 build 必须严格大于本机（相等 = 装完还是同号 = 无限更新循环；更小 = 降级包）
check("build 大 1：是升级", P.isUpgrade(remote: 11, local: 10))
check("build 相等：不是升级（防循环）", !P.isUpgrade(remote: 10, local: 10))
check("build 更小：不是升级（防降级）", !P.isUpgrade(remote: 9, local: 10))
check("本机 build 读不到：不升级", !P.isUpgrade(remote: 11, local: 0))

// 更新判定：逐条跑三端共用的 proto/vectors/ota-decide.json（脚本已 cd 到 macos/）
let vec = try! JSONSerialization.jsonObject(with: Data(contentsOf: URL(fileURLWithPath: "../proto/vectors/ota-decide.json"))) as! [String: Any]
for c in vec["cases"] as! [[String: Any]] {
    let i = c["input"] as! [String: Any], e = c["expect"] as! [String: Any]
    let d = P.decide(manifest: i["manifest_build"] as? Int, current: i["current_build"] as! Int, ready: i["ready_build"] as? Int)
    check("ota-decide: \(c["name"] as! String)", d.next.rawValue == e["next"] as! String && d.keepReady == e["keep_ready"] as! Bool)
}
exit(failed == 0 ? 0 : 1)
TEST
# CLT 残留的 module.modulemap 重复定义 SwiftBridging：同 build_app.sh 用 vfsoverlay 遮成空文件
CLT="$(xcode-select -p)"; STALE="$CLT/usr/include/swift/module.modulemap"; ARGS=()
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s/empty.modulemap"}]}\n' "$STALE" "$OUT" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/UpdatePolicy.swift) "$OUT/main.swift"
"$OUT/run"
