#!/bin/bash
# 纯中继 Core 前端回落单测：名册只剩中继（局域网不通、没有公网 https 域名）时，已有会话的 macOS 壳不能没有前端候选，
# 必须回落到包内 app://familiar/index.html，并且按「已登录会话页」启动（firstOpen=false、session.base=中继），
# 不是未登录首屏。顺带钉住：从包内会话页回家切回局域网入口时带上 hash 路由、包内页来源受 ShellTrust 放行、
# firstopen.entry 不会把中继 URL 当成网页入口或拿它去探 HTTP health。
# 跑法：bash macos/scripts/test_relay_front_fallback.sh；需要 Command Line Tools 的 swiftc 与 python3。
# 编译产物在 $TMPDIR/pam-test-relay-front.XXXXXX（私有目录，跑完自动删）。
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="$(mktemp -d "${TMPDIR:-/tmp}/pam-test-relay-front.XXXXXX")"; trap 'rm -rf "$OUT"' EXIT
mkdir -p "$OUT"
cat >"$OUT/main.swift" <<'MAIN'
import Foundation
var fails = 0
func eq<T: Equatable>(_ a: T, _ b: T, _ what: String) { if a != b { fails += 1; print("FAIL \(what)：\(a) != \(b)") } }
let relay = "https://relay.yoliyoli.uk/h/egkcnouvxxqy3fjy"
let lan = "http://10.10.11.198:18810"
let cf = "https://familiar.yoliyoli.uk"
let app = "app://familiar/index.html"
let rosterOnlyRelay = [lan, relay]
let rosterPublic = [lan, cf, relay]

// ── 纯中继 Core：FrontEntries.candidates 为空（中继不托管 HTML、局域网不是 https 公网页）→ 回落包内前端 ──
eq(FrontEntries.candidates(active: relay, roster: rosterOnlyRelay, onLocal: false), [], "纯中继：没有可托管的页面候选")
eq(FrontEntries.pageCandidates(active: relay, roster: rosterOnlyRelay, onLocal: false, hasSession: true, firstOpen: false, bundledReady: true),
   [app], "纯中继 + 有效会话 + 包内前端在：回落 app://familiar/index.html")
eq(FrontEntries.pageCandidates(active: relay + "/", roster: rosterOnlyRelay, onLocal: false, hasSession: true, firstOpen: false, bundledReady: true),
   [app], "中继带尾斜杠也回落")
eq(FrontEntries.pageCandidates(active: relay, roster: [lan, "https://relay2.example/h/abcdefghijklmnop"], onLocal: false, hasSession: true, firstOpen: false, bundledReady: true),
   [app], "名册只有中继（多条）也回落")
eq(FrontEntries.pageCandidates(active: relay, roster: rosterOnlyRelay, onLocal: false, hasSession: true, firstOpen: false, bundledReady: false),
   [], "包内前端不在：不假造候选（加载时走诚实错误路径）")
eq(FrontEntries.pageCandidates(active: relay, roster: rosterOnlyRelay, onLocal: false, hasSession: false, firstOpen: false, bundledReady: true),
   [], "没有会话：不加载已登录包内页")
eq(FrontEntries.pageCandidates(active: "", roster: [], onLocal: false, hasSession: false, firstOpen: false, bundledReady: true),
   [], "入口还没定：没有候选")
eq(FrontEntries.pageCandidates(active: "", roster: rosterOnlyRelay, onLocal: false, hasSession: true, firstOpen: false, bundledReady: true),
   [], "入口为空：即使带会话也不造候选")
// 有公网 https 域名时仍按原顺序走 Core 托管页面，但包内会话页始终在候选末尾（https 不可达时 fallThrough 立刻落地）
eq(FrontEntries.pageCandidates(active: relay, roster: rosterPublic, onLocal: false, hasSession: true, firstOpen: false, bundledReady: true),
   [cf + "/", app], "有公网 https：先公网页面，末尾仍含包内会话页")
eq(FrontEntries.pageCandidates(active: cf, roster: rosterOnlyRelay, onLocal: false, hasSession: true, firstOpen: false, bundledReady: true),
   [cf + "/", app], "当前核心本身就是公网：末尾仍含包内会话页")
eq(FrontEntries.pageCandidates(active: "http://127.0.0.1:18820", roster: rosterOnlyRelay, onLocal: true, hasSession: true, firstOpen: false, bundledReady: true),
   ["http://127.0.0.1:18820/", app], "本机核：先本机入口，末尾仍含包内会话页")
// 有 session + 不可达 https + 中继：候选末尾必有包内会话页，fallThrough 不会空候选死循环
let deadHttps = "https://unreachable.example"
eq(FrontEntries.pageCandidates(active: relay, roster: [lan, deadHttps, relay], onLocal: false, hasSession: true, firstOpen: false, bundledReady: true),
   [deadHttps + "/", app], "有会话 + 不可达 https + 中继：候选末尾含 app://familiar/index.html")
eq(FrontEntries.pageCandidates(active: cf, roster: [lan, deadHttps, relay], onLocal: false, hasSession: true, firstOpen: false, bundledReady: true),
   [cf + "/", deadHttps + "/", app], "当前公网入口在前、名册其它 https 其次、包内会话页兜底")
// 覆盖地址仍排第一；覆盖失败后落到包内回落（不是空候选）
eq(FrontEntries.pageCandidates(active: relay, roster: rosterOnlyRelay, onLocal: false, hasSession: true, firstOpen: false, bundledReady: true, overrideURL: "http://localhost:5173/"),
   ["http://localhost:5173/", app], "覆盖地址 → 包内回落")
eq(FrontEntries.pageCandidates(active: cf, roster: rosterOnlyRelay, onLocal: false, hasSession: true, firstOpen: false, bundledReady: true, overrideURL: "http://localhost:5173/"),
   ["http://localhost:5173/", cf + "/", app], "覆盖地址 + 公网页面：末尾仍含包内回落")
// 未登录首屏 / 重新加入 / 被移除（firstOpen=true）：无论有没有会话、包内是否探测为 ready，都只有包内前端
eq(FrontEntries.pageCandidates(active: relay, roster: rosterOnlyRelay, onLocal: false, hasSession: false, firstOpen: true, bundledReady: true),
   [app], "首屏：只有包内前端（firstOpen=true）")
eq(FrontEntries.pageCandidates(active: relay, roster: rosterOnlyRelay, onLocal: false, hasSession: true, firstOpen: true, bundledReady: false),
   [app], "首屏不依赖会话 / bundledReady 探测")

// ── 包内会话页切回局域网 / 公网入口：带上 hash 路由；#join= 这类首屏载荷不带 ──
eq(FrontEntries.carryRoute(from: URL(string: app + "#/chat?s=ses_1"), to: cf + "/"), cf + "/#/chat?s=ses_1", "包内会话页 → 公网：带聊天路由")
eq(FrontEntries.carryRoute(from: URL(string: app + "#/settings/permissions"), to: lan + "/"), lan + "/#/settings/permissions", "包内会话页 → 局域网：带设置路由")
eq(FrontEntries.carryRoute(from: URL(string: app + "#join=abc"), to: cf + "/"), cf + "/", "包内页 #join= 首屏载荷不带进会话页")
eq(FrontEntries.carryRoute(from: URL(string: "app://evil/index.html#/chat?s=1"), to: cf + "/"), cf + "/", "别的 app host 不当包内页")
eq(FrontEntries.carryRoute(from: URL(string: "about:blank"), to: cf + "/"), cf + "/", "兜底页不带")
eq(FrontEntries.carryRoute(from: URL(string: lan + "/#/chat?s=s_1"), to: cf + "/"), cf + "/#/chat?s=s_1", "http 入口照旧带路由")

// ── 包内会话页也记聊天路由（冷启动回到上次会话） ──
eq(ColdStart.chatRoute(URL(string: app + "#/chat?s=ses_abc123")), "chat?s=ses_abc123", "包内会话页记旁聊")
eq(ColdStart.chatRoute(URL(string: app + "#/chat")), "chat", "包内会话页主聊天")
eq(ColdStart.chatRoute(URL(string: app + "#/chat?s=new")), nil, "包内新旁聊草稿不记")
eq(ColdStart.chatRoute(URL(string: app + "#/settings")), nil, "包内别的页面不改记下的")
eq(ColdStart.chatRoute(URL(string: app + "#join=abc")), nil, "#join= 不是聊天路由")
eq(ColdStart.chatRoute(URL(string: "about:blank")), nil, "兜底页不记")
eq(ColdStart.resumeScript("chat?s=ses_abc123")?.isEmpty, false, "冷启动恢复脚本照常生成")

// ── ShellTrust：包内 app://familiar/* 来源可信（注入/preload 推送/桥）；包内页不能导航去中继页面 ──
eq(ShellTrust.trusted(URL(string: app), base: app), true, "包内页导航自身可信")
eq(ShellTrust.trusted(URL(string: app + "#/chat?s=1"), base: app), true, "包内页路由可信")
eq(ShellTrust.trusted(URL(string: "app://familiar/assets/index-abc.js"), base: app), true, "包内资源可信")
eq(ShellTrust.trusted(URL(string: relay), base: app), false, "中继不是网页来源（不能被当页面加载 / 导航）")
eq(ShellTrust.trusted(URL(string: "app://evil/index.html"), base: app), false, "别的 app host 不可信")
eq(ShellTrust.nativeAssignment(json: "{\"firstOpen\":false}", base: app), "", "http(s) 来源注入守卫不适用于 app://（包内由 bundledNativeScript 注入）")
eq(ShellTrust.isBundledPage(URL(string: app)), true, "app://familiar/index.html 识别为包内页")

print(fails == 0 ? "纯逻辑全部通过" : "\(fails) 处失败"); exit(fails == 0 ? 0 : 1)
MAIN
ARGS=()
CLT="$(xcode-select -p)"
STALE="$CLT/usr/include/swift/module.modulemap"
if [ -f "$STALE" ] && [ -f "$CLT/usr/include/swift/bridging.modulemap" ]; then  # 同 build_app.sh：遮掉 CLT 里重复的 modulemap
  : >"$OUT/empty.modulemap"
  printf '{"version":0,"case-sensitive":"false","roots":[{"type":"file","name":"%s","external-contents":"%s"}]}' "$STALE" "$OUT/empty.modulemap" >"$OUT/vfs.yaml"
  ARGS+=(-vfsoverlay "$OUT/vfs.yaml" -Xcc -ivfsoverlay -Xcc "$OUT/vfs.yaml")
fi
swiftc -O ${ARGS[@]+"${ARGS[@]}"} -o "$OUT/run" $(python3 -I scripts/lib/swift_deps.py --stub "$OUT/main.swift" Sources/PamMac/EntryHealth.swift Sources/PamMac/ColdStart.swift Sources/PamMac/ShellTrust.swift) "$OUT/main.swift"
"$OUT/run"

# ── WebView / AppState 接线核对：纯逻辑测不到注入脚本与分支，用源码核对把关键契约钉住 ──
python3 -I - <<'PY'
import pathlib, sys
wv = pathlib.Path("Sources/PamMac/WebView.swift").read_text(encoding="utf-8")
app = pathlib.Path("Sources/PamMac/AppState.swift").read_text(encoding="utf-8")
fails = []
def need(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond: fails.append(msg)

core = pathlib.Path("Sources/PamMac/CoreClient.swift").read_text(encoding="utf-8")
reason = pathlib.Path("Sources/PamMac/DisconnectReason.swift").read_text(encoding="utf-8")

# frontCandidates 走纯逻辑 helper：会话、firstOpen、bundledReady、覆盖地址都传进去（不再自己拼候选）
need("FrontEntries.pageCandidates(active: a, roster: rest, onLocal: onLocal, hasSession: hasSession," in wv, "WebView.frontCandidates 调 FrontEntries.pageCandidates")
need("bundledReady: AppSchemeHandler.isReady" in wv, "WebView 回落候选受 AppSchemeHandler.isReady 约束")
need("firstOpen: Self.wantsBundledFirstOpen(state)" in wv, "WebView 用 wantsBundledFirstOpen 决定首屏页")
need('static let firstOpenURL = FrontEntries.bundledEntry' in wv, "包内前端地址单一来源")

# 没有会话 / 候选为空时绝不挂一个没有 beginAttempt 的 loading 黄小鸡；没有令牌且本机核被清掉要回包内首屏
need("if state.hasFiniteConnectionInFlight {" in wv and "beginAttempt(.pageLoad)" in wv,
     "WebView 没有会话时先走 AppState 的有限连接尝试（beginAttempt(.pageLoad)）")
need("if state.fallbackToBundledFirstOpenForMissingSession() {" in wv
     and "func fallbackToBundledFirstOpenForMissingSession()" in app,
     "WebView 无会话且无令牌 / 本机核时切回包内首屏（不再空转黄小鸡）")
need("if !cands.contains(Self.firstOpenURL)" in wv,
     "WebView 候选全部试过后按有没有包内回落走诚实路径，不清 skipped 死循环重试死 https")

# firstopen.entry 的中继无会话保护：不直接 completeFirstRun 把用户推进连接遮罩
need("FirstOpen.relayEntryNeedsSession(hostId: e.hostId" in app and "firstopen.entry 拒绝无会话的中继入口" in app,
     "connectEntryFromWeb 拒绝无会话的中继入口并留在首屏")
need("FirstOpen.relayEntryNeedsSession(hostId: e.host_id" in app,
     "connectEntry 自身也守住中继无会话入口")
need("return ([\"ok\": false, \"error\": \"needs_session\"" in wv,
     "WebView 把明确错误回首屏")

# 纯中继 Noise helloRejected（401 / 4401）与 HTTP 401 同口径收敛
need('finish(.helloRejected(code: "unauthorized", message: "令牌被拒（4401）"))' in core,
     "CoreClient 把 4401 闭码报成 helloRejected（不再落成普通 failure 无限重连）")
need("var isUnauthorizedHello: Bool" in reason and 'c == "4401"' in reason,
     "DisconnectReason 识别 unauthorized / 4401")
need("why.isUnauthorizedHello, Self.isPureRelayEntry(used)" in app and "dropDeadToken()" in app,
     "AppState 纯中继 hello 令牌被拒清令牌并转 reverify")

# 注入内容：firstOpen=false 时带完整 session；pageBase 对包内页留 nil，session.base 落 activeURL（中继）
need(r'\"session\":\(sessionJSON())' in wv and r'\"firstOpen\":\(Self.wantsBundledFirstOpen(state) ? "true" : "false")' in wv,
     "nativeJSON 注入 session 与 firstOpen（纯中继回落时 false）")
need('if let b = pageBase { s["base"] = b }' in wv and "pageBase = bundled ? nil" in wv,
     "包内页 pageBase 留 nil，session.base 沿用 activeURL（中继）")
need(r"window.__PAM_NATIVE__ = \(json)" in wv and r'location.protocol === \"app:\" && location.host === \"familiar\"' in wv,
     "bundledNativeScript 只给 app://familiar 注入完整 nativeJSON")
need("guard Self.wantsBundledFirstOpen(state) else { return }" in wv,
     "openJoinLinkInPage 只把未登录首屏当首屏（包内会话页不换 #join= hash）")
need("if (!bundled || !targetFirstOpen), !pageLoadedOnce, let js = ColdStart.resumeScript(ColdStart.lastChat)" in wv,
     "包内会话页（firstOpen=false）首次加载照常恢复上次聊天路由")
need("loadedFirstOpen != targetFirstOpen" in wv and "let targetFirstOpen = Self.wantsBundledFirstOpen(state)" in wv,
     "同一 app:// 地址在 firstOpen true/false 切换时重新加载文档")
need("lb != Self.firstOpenURL, target != Self.firstOpenURL" in wv,
     "包内页 ↔ 局域网/公网入口换页不走去抖 holdPage（直接顺滑切过去）")
need("navigation === pageNav {\n                pageDone()" in wv and "pushNative(force: true)" in wv,
     "didFinish 后回推会话（ShellTrust.trusted 放行包内页）")
need("guard let web, ShellTrust.trusted(web.url, base: loadedBase) else { return }" in wv,
     "push() 推送到包内页也走 ShellTrust.trusted")

# firstopen.entry：中继 URL 解析出 host_id，不拿中继去打 HTTP health、也不被当成网页入口
need("FirstOpen.parseEntry(text)" in app and "host_id: e.hostId" in app,
     "connectEntryFromWeb 用 FirstOpen.parseEntry 解析（中继 URL 带出 host_id）")

print("源码接线全部通过" if not fails else f"{len(fails)} 处接线问题")
sys.exit(0 if not fails else 1)
PY
