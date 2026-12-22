#!/bin/bash
# ColdStart.swift 的回归测试：冷启动登录 / 刷新先打探通的和上次连上的入口、记过不通的放最后；web 名册不含本机回环；
# 第一次加载页面用缓存的入口页、缓存页是旧构建时认得出来；冷启动回到上次打开的会话（记哪个路由、注入脚本）。
# 跑法：bash macos/scripts/test_cold_start.sh；需要 Command Line Tools 的 swiftc。编译产物在 $TMPDIR/pam-test-cold-start.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-cold-start.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let lan = "http://192.168.199.118:18810", ts = "http://100.118.107.41:18810", cf = "https://familiar.yoliyoli.uk"
let edge = "https://familiar.203-0-113-7.sslip.io:8443", loop = "http://127.0.0.1:18810"
let bases = [lan, ts, cf, edge, loop]
// 登录 / 刷新顺序
eq(ColdStart.authOrder(bases, prefer: [], unreachable: { _ in false }), bases, "没有偏好：名册顺序")
eq(ColdStart.authOrder(bases, prefer: [ts], unreachable: { _ in false }), [ts, lan, cf, edge, loop], "探通的 tailnet 先试，不先等局域网 10 s")
eq(ColdStart.authOrder(bases, prefer: [ts, cf], unreachable: { _ in false }), [ts, cf, lan, edge, loop], "探通的在前，其次上次连上的")
eq(ColdStart.authOrder(bases, prefer: [], unreachable: { $0 == lan }), [ts, cf, edge, loop, lan], "记过不通的局域网放最后")
eq(ColdStart.authOrder(bases, prefer: [lan], unreachable: { $0 == lan }), bases, "偏好里的不因记过不通被挪走")
eq(ColdStart.authOrder(bases, prefer: ["https://gone.example", ts, ts], unreachable: { _ in false }), [ts, lan, cf, edge, loop], "偏好不在名册里的忽略、重复去掉")
// web 名册
struct E: Equatable { let url: String; let local: Bool }
let roster = [E(url: lan, local: false), E(url: cf, local: false), E(url: loop, local: true)]
eq(ColdStart.webRoster(roster, onLocal: false, isLocal: \.local), Array(roster.prefix(2)), "连云端：去掉本机回环")
eq(ColdStart.webRoster(roster, onLocal: true, isLocal: \.local), roster, "连本地核：名册原样")
// 页面请求
let u = URL(string: cf + "/")!
eq(ColdStart.pageRequest(u, firstLoad: true).cachePolicy, .returnCacheDataElseLoad, "第一次加载先用缓存")
eq(ColdStart.pageRequest(u, firstLoad: false).cachePolicy, .useProtocolCachePolicy, "之后照常回源")
// 旧构建识别
let html = { (h: String) in "<!doctype html><script type=\"module\" crossorigin src=\"./assets/index-\(h).js\"></script><link href=\"./assets/index-x1.css\">" }
eq(ColdStart.indexScript(html("Bq3_x-9")), "index-Bq3_x-9.js", "认出主脚本")
eq(ColdStart.stale(loadedScript: cf + "/assets/index-AAA.js", freshHTML: html("AAA")), false, "同一构建")
eq(ColdStart.stale(loadedScript: cf + "/assets/index-AAA.js", freshHTML: html("BBB")), true, "Core 发了新版")
eq(ColdStart.stale(loadedScript: "", freshHTML: html("BBB")), false, "页面没主脚本：不动")
eq(ColdStart.stale(loadedScript: cf + "/assets/index-AAA.js", freshHTML: "<html>502</html>"), false, "取回的不是入口页：不动")
// 回到上次打开的会话（M16）
let r = { (s: String) in ColdStart.chatRoute(URL(string: s)) }
eq(r(cf + "/#/chat?s=ses_abc123"), "chat?s=ses_abc123", "旁聊记会话")
eq(r(cf + "/#/chat?s=ses_abc123&m=msg_9"), "chat?s=ses_abc123", "去掉消息定位")
eq(r(cf + "/#/chat?m=msg_9&s=ses_x"), "chat?s=ses_x", "参数顺序无关")
eq(r(cf + "/#/chat"), "chat", "主聊天")
eq(r(cf + "/#/chat?s=main"), "chat", "s=main 也是主聊天")
eq(r(cf + "/#/chat?s=new"), nil, "新旁聊草稿不记")
eq(r(cf + "/#/settings?p=notify"), nil, "别的页面不改记下的")
eq(r(cf + "/#/chats"), nil, "前缀相同的别的页面")
eq(r(cf + "/"), nil, "没有路由")
eq(r("about:blank"), nil, "兜底页")
eq(r(cf + "/#/chat?s=" + "a%26b"), "chat?s=a%26b", "会话 id 里的特殊字符保持编码")
eq(ColdStart.resumeScript(nil), nil, "没记过：不注入")
eq(ColdStart.resumeScript("chat"), nil, "上次在主聊天：不用换")
let js = ColdStart.resumeScript("chat?s=ses_abc123") ?? ""
eq(js.contains("\"#\\/chat?s=ses_abc123\"") || js.contains("\"#/chat?s=ses_abc123\""), true, "注入的路由")
eq(js.contains("if(!c||c==='#'||c==='#/')"), true, "页面自己带了路由（点通知冷启动）就不动")
eq(ColdStart.resumeScript("settings"), nil, "只认聊天路由")
print(fails == 0 ? "全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/ColdStart.swift) "$OUT/main.swift"
"$OUT/run"
