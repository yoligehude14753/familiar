#!/bin/bash
# 验证中继只承担连接，所有路线的页面、会话桥与冷启路由均使用包内入口。
# 跑法：bash macos/scripts/test_relay_front_fallback.sh。需要 Command Line Tools 的 swiftc 与 python3。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-relay-front.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let relay = "https://relay.example/h/abcdefghijklmnop"
let lan = "http://192.168.1.8:18810"
let loop = "http://127.0.0.1:18820"
let app = AppSchemeHandler.entryURL
let root = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let html = Data("<!doctype html><title>bundled</title>".utf8)
try html.write(to: root.appendingPathComponent("index.html"))

eq(app.absoluteString, "app://familiar/index.html", "唯一包内入口")
eq(FirstOpen.parseEntry(relay + "/#core_pub=test"), FirstOpen.Entry(url: relay, hostId: "abcdefghijklmnop", corePub: "test"), "中继解析出主机和公钥")
eq(ColdStart.webRoster([loop, relay], onLocal: false, isLocal: FirstOpen.isLoopback), [relay], "远端名册只剩中继仍能交给 Web")
for base in [relay, relay + "/", lan, loop, "http://100.87.251.9:18810", "https://core.example"] {
    let url = URL(string: base)
    eq(ShellTrust.isEntry(url), false, "Core 不能作为主页面 \(base)")
    eq(ShellTrust.allowsMessage("session.save", from: url, showingError: false), false, "Core 页面不能使用会话桥 \(base)")
    eq(AppSchemeHandler.reply(for: url, root: root).status, 404, "包内处理器拒绝远端 URL \(base)")
    let reply = AppSchemeHandler.reply(for: app, root: root, coreURLs: [base])
    eq(reply.status, 200, "从包内加载首页 \(base)")
    eq(reply.body, html, "首页正文只来自本地文件 \(base)")
    let policy = reply.headers["Content-Security-Policy"] ?? ""
    eq(policy.contains("script-src 'self' 'unsafe-inline' blob:;"), true, "脚本只来自包内（内联卡片 / blob AudioWorklet 放行）")
    eq(policy.contains("frame-src") && policy.contains("https://player.bilibili.com"), true, "Feed 的 B 站播放器 iframe 放行")
    eq(policy.contains("relay.example"), false, "中继不能直接供给媒体或预览页")
}
let retry = URL(string: app.absoluteString + "?_r=2#/chat?s=ses_abc123&m=old")
eq(ShellTrust.isEntry(retry), true, "重试后仍是包内入口")
eq(ShellTrust.allowsMessage("ready", from: retry, showingError: false), true, "重试后仍能回报就绪")
eq(ColdStart.chatRoute(retry), "chat?s=ses_abc123", "记住旁聊，去掉消息定位")
eq(ColdStart.resumeScript(ColdStart.chatRoute(retry))?.isEmpty, false, "冷启恢复旁聊")
for (hash, route) in [("#/chat", "chat" as String?), ("#/chat?s=new", nil), ("#/settings", nil), ("#join=abc", nil)] {
    eq(ColdStart.chatRoute(URL(string: app.absoluteString + hash)), route, "冷启路由 \(hash)")
}
eq(ColdStart.chatRoute(URL(string: "about:blank")), nil, "错误页不覆盖聊天路由")
try FileManager.default.removeItem(at: root.appendingPathComponent("index.html"))
eq(AppSchemeHandler.reply(for: app, root: root, coreURLs: [lan, relay]).status, 404, "包内缺页不能改从 Core 加载")
print(fails == 0 ? "包内入口及中继分流全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
. scripts/lib/clt_overlay.sh
clt_overlay "$OUT"
swiftc ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/AppSchemeHandler.swift Sources/PamMac/FirstOpen.swift Sources/PamMac/ColdStart.swift) "$OUT/main.swift"
HOME="$OUT" CFFIXED_USER_HOME="$OUT" "$OUT/run" "$OUT"
