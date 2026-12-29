// 真 WKWebView 冷启测试入口。运行 macos/scripts/smoke_shell_webview.sh。
// 使用产品 AppState、PamWebView、CoreWebView.Coordinator，隔离系统剪贴板、外部请求和系统确认框。
// 只在临时测试应用内运行，禁止触及已安装的 Familiar 和用户配置。
import AppKit
import WebKit

@main @MainActor
final class WKShellProbe: NSObject, WKScriptMessageHandlerWithReply {
    static let env = ProcessInfo.processInfo.environment
    static let scenario = CommandLine.arguments[1]
    static var elapsed: Int { Int((ProcessInfo.processInfo.systemUptime - Double(env["PAM_WK_START"]!)!) * 1000) }
    static func main() {
        _ = NSApplication.shared
        NSApp.setActivationPolicy(.prohibited)
        Task { @MainActor in
            do { try await WKShellProbe().run(); exit(0) }
            catch { fputs("FAIL \(scenario) \(elapsed) ms · \(error)\n", stderr); exit(1) }
        }
        NSApp.run()
    }

    private var window: NSPanel!
    private var web: PamWebView!
    private var coordinator: CoreWebView.Coordinator!
    private var ready = 0
    private var hasRetryNotice: Bool { web.subviews.contains { $0.identifier?.rawValue == "familiar.page.retry" } }
    private var sawRetryNotice = false
    private var actions: [String] = []
    private var scenario: String { Self.scenario }
    private var elapsed: Int { Self.elapsed }
    private func check(_ condition: Bool, _ why: String) throws {
        if !condition { throw NSError(domain: "ShellProbe: \(why) [\(actions.joined(separator: ","))]", code: 1) }
    }

    // 仅放行该测试需要的消息。安装、系统剪贴板、外部应用和任何其他原生操作都不执行。
    func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) async -> (Any?, String?) {
        let body = message.body as? [String: Any] ?? [:]
        let kind = (body["type"] ?? body["action"]) as? String ?? "?"
        actions.append("\(kind)@\(elapsed)ms")
        switch kind {
        case "clipboard.share_code": return (["code": NSNull(), "from": NSNull()], nil)
        case "transport.auth.join" where scenario == "slow-link":
            // 统一传输桥接替网页做加入握手：slow-link 场景保持「正在加入」，直到测试点击返回；不真的联网
            try? await Task.sleep(nanoseconds: 15_000_000_000)
            return (["ok": false, "error": ["code": "network", "message": "unreachable"]], nil)
        case "reset" where scenario == "reset" && ShellTrust.isEntry(message.frameInfo.request.url):
            // 模拟用户已确认，只调用真实的重置动作，避免弹系统模态框。
            coordinator.state.resetThisMac()
            coordinator.loadIfNeeded(force: false)
            return (true, nil)
        case "ready", "firstopen", "firstopen.show", "reload", "localcore.progress", "app.get", "update.get":
            // 延迟转交真页面的首次 ready，观察三秒后可重试、迟到的 ready 能恢复同一份文档。
            if kind == "ready", scenario == "slow-ready" {
                while !hasRetryNotice && elapsed < 7_000 { try? await Task.sleep(nanoseconds: 40_000_000) }
                sawRetryNotice = hasRetryNotice
            }
            let answer = await coordinator.userContentController(ucc, didReceive: message)
            if kind == "ready" {
                if answer.1 == nil { ready += 1 }
                else { actions.append("ready-rejected@\(elapsed)ms") }
            }
            if kind.hasPrefix("firstopen") { coordinator.loadIfNeeded(force: false) }
            return answer
        default: return (nil, "测试进程禁止该操作")
        }
    }

    private func prepare() throws {
        let home = URL(fileURLWithPath: SecretFile.home).standardizedFileURL
        let bundle = Bundle.main.bundleIdentifier ?? ""
        try check(bundle.hasPrefix("dev.yoli.pam.wkprobe.") && SoloCore.label == bundle + ".solo" &&
                  home.deletingLastPathComponent() == Bundle.main.bundleURL.deletingLastPathComponent().standardizedFileURL &&
                  SecretFile.supportDir == "ShellProbe" && AppVariant.current.soloHome == ".wk-solo", "临时目录或身份错误")
        KeychainGate.loginKeychainProbe = { false }
        LegacyKeychain.readOne = { _ in fatalError("禁止访问系统钥匙串") }
        if ["clean", "missing-web", "missing-js", "after-reset", "cold-link", "warm-link", "slow-link", "slow-ready"].contains(scenario) { return }
        let remote = ["offline", "reset"].contains(scenario)
        let base = remote ? "https://relay.example.invalid/h/abcdefghijklmnop" : AppVariant.current.soloURL
        let d = UserDefaults.standard
        d.set("mac-wk-probe", forKey: "node_id")
        d.set("abcdefghijklmnop", forKey: "bound_host")
        d.set(!remote, forKey: "bound_local")
        d.set(base, forKey: "pam.coldstart.last_entry")
        d.set(try JSONEncoder().encode([RosterEntry(core_id: "primary", url: base, priority: 0)]), forKey: "roster")
        if remote { d.set("test-public-key", forKey: "core_pub") }
        else {
            let m = AdoptedMachine(hostId: OwnMachineEntry.soloHostID, corePub: "", relayURL: "", coreId: nil, adoptedAt: 1, lastOkURL: base)
            d.set(try JSONEncoder().encode(m), forKey: OwnMachineEntry.key)
        }
        if scenario == "prefs-only" { return }
        if !remote && scenario != "missing-local" {
            try FileManager.default.createDirectory(at: SoloCore.dataURL, withIntermediateDirectories: true)
        }
        var file: [String: Any] = ["version": 1, "migrated_from_keychain": 2]
        if scenario != "missing-token" { file["refresh_token"] = "wk-test-refresh" }
        try check(SecretFile.write(SecretSession.fileName, file), "无法写入测试用绑定")
        if scenario == "corrupt" { try Data("{".utf8).write(to: SecretFile.url(SecretSession.fileName)) }
    }

    private func run() async throws {
        try prepare()
        let state = AppState.shared
        let remote = ["offline", "reset"].contains(scenario)
        // missing-local / missing-token / corrupt 是「本机绑定残缺」夹具：启动时不授权本机核，
        // 也不在 start() 之前直接判成首次分流（缺令牌 / 损坏的随后由恢复流程转 needs_join）。
        let brokenBinding = ["missing-local", "missing-token", "corrupt"].contains(scenario)
        try check(state.showsFirstOpen == (!remote && !brokenBinding) && !ShellBinding.current.ownsLocalCore, "启动模式或本机授权不符")
        if !remote { state.start() } // 无配置应原路返回。离线用例保留会话等待态，不发起登录。
        if ["missing-token", "corrupt"].contains(scenario) {
            // 缺令牌 / 损坏的凭据文件由后台恢复流程转 needs_join（真实窗口里由 SwiftUI 观察状态变化重载）；
            // 这里没有 View 观察者，等状态落定再加载文档，避免按旧 pending 文档判失败。
            for _ in 0..<100 where !state.showsFirstOpen {
                try? await Task.sleep(nanoseconds: 20_000_000)
            }
            try check(state.showsFirstOpen, "损坏的会话没有进入可恢复状态")
        }
        coordinator = CoreWebView.Coordinator(state)
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.setURLSchemeHandler(coordinator.schemeHandler, forURLScheme: AppSchemeHandler.scheme)
        cfg.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "pam")
        let rules = WKContentRuleListStore(url: URL(fileURLWithPath: SecretFile.home))!
        let block = #"[{"trigger":{"url-filter":"^https?://"},"action":{"type":"block"}},{"trigger":{"url-filter":"^wss?://"},"action":{"type":"block"}}]"#
        let list = try await rules.compileContentRuleList(forIdentifier: "offline", encodedContentRuleList: block)!
        cfg.userContentController.add(list)
        web = PamWebView(frame: NSRect(x: 0, y: 0, width: 1100, height: 760), configuration: cfg)
        // 脱离窗口的 WKWebView 冻结合成动画，入口按钮虽在 DOM 中，截图仍是空白。
        window = NSPanel(contentRect: web.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        window.hidesOnDeactivate = false
        window.contentView = web
        window.orderBack(nil)
        web.navigationDelegate = coordinator
        coordinator.web = web
        coordinator.watchRoute(web)
        // 无效端口令兑换立即失败，合法地址在断网下进入等待。均为合成载荷，使用保留域名。
        let address = scenario == "slow-link" ? "https://wk.example.invalid" : "https://wk.example.invalid:99999"
        let payload = Data(#"{"v":1,"t":"wk-dummy","h":"mmg42klgyqzwneis","k":"AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8","r":[{"url":"\#(address)","kind":"public"}]}"#.utf8)
            .base64EncodedString().replacingOccurrences(of: "=", with: "").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "+", with: "-")
        if scenario == "cold-link" {
            let schemes = (Bundle.main.object(forInfoDictionaryKey: "CFBundleURLTypes") as? [[String: Any]])?
                .compactMap { $0["CFBundleURLSchemes"] as? [String] }.flatMap { $0 }
            guard let scheme = schemes?.first else { throw NSError(domain: "ShellProbe", code: 2) }
            state.openShareLink(URL(string: "\(scheme)://join#" + payload)!)
        }
        actions.append("load@\(elapsed)ms")
        coordinator.loadIfNeeded(force: true)
        if scenario == "missing-local" {
            try await wait("btn('立即重试') && window.__PAM_NATIVE__.session_pending && !window.__PAM_NATIVE__.session", requireReady: true)
            try check(!state.showsFirstOpen && Shell.pageReady && ShellTrust.isEntry(web.url), "缺本机数据时不应授权本机或误报首屏")
            try check(!actions.contains(where: { $0.hasPrefix("localcore.install@") }) && !SoloCore.agentPresent, "误启动本机安装")
            print("PASS \(scenario) actionable=\(elapsed)ms page=\(web.url?.absoluteString ?? "nil")")
            return
        }
        if scenario.hasSuffix("-link") {
            if scenario != "cold-link" {
                try await wait("btn('连接我已有')", requireReady: true)
                state.openShareLink(URL(string: "https://wk.example.invalid/#join=" + payload)!)
            }
            let expected = scenario == "slow-link" ? "正在加入" : "未能加入 Familiar"
            try await wait("btn('其他连接方式') && document.body.innerText.includes('\(expected)') && !location.hash.includes('join=')")
            try await wait("['.page-state', '.page-state-col'].every(s => {const e=document.querySelector(s); return e && Number(getComputedStyle(e).opacity) > .98 && e.getAnimations().every(a => a.playState === 'finished')})")
            try check(state.firstOpenJoinLink == nil, "深链未被消费")
            try await snapshot(scenario == "slow-link" ? "-waiting" : "-failed")
            try await click("其他连接方式")
        }
        if ["missing-js", "missing-web"].contains(scenario) {
            try await wait("btn('重试') && btn('复制日志') && !window.__PAM_NATIVE__")
            try check(!Shell.pageReady && ready == 0, "损坏的页面被当作已就绪")
            try await snapshot("-error")
            let root = AppSchemeHandler.root!
            if scenario == "missing-js" { try FileManager.default.removeItem(at: root) }
            try FileManager.default.createSymbolicLink(at: root, withDestinationURL: URL(fileURLWithPath: Self.env["PAM_WK_DIST"]!))
            try await click("重试")
        }
        if remote {
            try await wait("btn('换个地址') && btn('立即重试') && btn('重置本机设置') && window.__PAM_NATIVE__.session_pending", requireReady: true)
            try check(Shell.pageReady && ShellTrust.isEntry(web.url) && state.pendingCoreBase?.contains("/h/") == true, "离线页未使用包内入口")
            let saved = try await web.evaluateJavaScript("localStorage.setItem('wk-probe', 'draft'); localStorage.getItem('wk-probe')")
            try check(saved as? String == "draft", "未能写入测试草稿")
            let before = try Data(contentsOf: SecretFile.url(SecretSession.fileName))
            try await snapshot("-pending")
            try await click(scenario == "reset" ? "重置本机设置" : "换个地址")
            if scenario == "offline" {
                try await wait("btn('连接我已有') && window.__PAM_NATIVE__.firstOpen", requireReady: true)
                let schemes = (Bundle.main.object(forInfoDictionaryKey: "CFBundleURLTypes") as? [[String: Any]])?
                    .compactMap { $0["CFBundleURLSchemes"] as? [String] }.flatMap { $0 }
                guard let scheme = schemes?.first else { throw NSError(domain: "ShellProbe", code: 2) }
                state.openShareLink(URL(string: "\(scheme)://join#" + payload)!)
                try check(state.firstOpenJoinLink != nil, "已主动换地址，仍拒绝系统加入链接")
                try await wait("btn('其他连接方式') && document.body.innerText.includes('未能加入 Familiar') && !location.hash.includes('join=')")
                try check(state.firstOpenJoinLink == nil, "未消费换地址期间的系统加入链接")
                try await click("其他连接方式")
                try await wait("btn('连接我已有') && window.__PAM_NATIVE__.firstOpen", requireReady: true)
                let after = try Data(contentsOf: SecretFile.url(SecretSession.fileName))
                try check(before == after && ShellBinding.current.boundHost == "abcdefghijklmnop", "换地址改写了旧绑定")
            }
        }
        try await wait("btn('连接我已有') && window.__PAM_NATIVE__.firstOpen && !window.__PAM_NATIVE__.session", requireReady: true)
        try check(Shell.pageReady && ready > 0 && ShellTrust.isEntry(web.url), "首屏桥或地址不符")
        if scenario == "slow-ready" {
            try check(sawRetryNotice && !hasRetryNotice && web.url?.query == nil, "慢加载没给重试入口，或迟到回执没有恢复")
        }
        if remote {
            let preserved = try await web.evaluateJavaScript("localStorage.getItem('wk-probe') === 'draft'")
            try check(preserved as? Bool == (scenario == "offline"), "换地址应保留测试草稿，确认重置应清除")
        }
        if scenario == "clean" { try await snapshot("-first") }
        try await click("连接我已有")
        try await wait("document.querySelector('input:not(:disabled)')")
        let ms = elapsed
        try check(ms >= 0 && ms < 10_000, "10 秒内未能操作首屏")
        if scenario == "clean" {
            try await wait("(() => {const e=document.querySelector('input'); Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(e,'not-a-link'); e.dispatchEvent(new Event('input',{bubbles:true})); return true})()")
            try await click("用这条链接")
            try await wait("document.querySelector('[role=status]')?.innerText.includes('加入链接')")
            try await snapshot("-invalid")
            try await click("部署到远程")
            try await click("返回")
            try await wait("btn('部署到远程') && document.querySelector('input:not(:disabled)')")
        }
        try check(!actions.contains(where: { $0.hasPrefix("localcore.install@") }) && !SoloCore.agentPresent, "误启动本机安装")
        if scenario == "reset" || scenario == "after-reset" {
            try check(!(SecretFile.read(SecretSession.fileName)?["refresh_token"] is String) && ShellBinding.current.base == nil, "重置后恢复旧绑定")
        }
        print("PASS \(scenario) actionable=\(ms)ms ready=\(ready) page=\(web.url?.absoluteString ?? "nil")")
    }

    private func click(_ title: String) async throws {
        try await wait("(() => {const e=btn('\(title)'); if(!e) return false; e.scrollIntoView({block:'center'}); const r=e.getBoundingClientRect(); if(!e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)))return false; e.click(); return true})()")
    }
    private func wait(_ expression: String, requireReady: Bool = false) async throws {
        let js = "(() => {const btn = t => Array.from(document.querySelectorAll('button:not(:disabled)')).find(b => b.innerText.includes(t) && b.getClientRects().length); return !!(\(expression))})()"
        while elapsed < 10_000 {
            if (!requireReady || (ready > 0 && Shell.pageReady)), (try? await web.evaluateJavaScript(js)) as? Bool == true { return }
            try await Task.sleep(nanoseconds: 40_000_000)
        }
        try await snapshot("-timeout")
        let text = try? await web.evaluateJavaScript("document.body?.innerText.slice(0,240)")
        try check(false, "等待失败 \(expression) · \(String(describing: text))")
    }
    private func snapshot(_ suffix: String) async throws {
        guard let path = Self.env["PAM_WK_EVIDENCE"], !path.isEmpty else { return }
        let dir = URL(fileURLWithPath: path)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let image = try await web.takeSnapshot(configuration: nil)
        let png = NSBitmapImageRep(data: image.tiffRepresentation!)!.representation(using: .png, properties: [:])!
        try png.write(to: dir.appendingPathComponent(scenario + suffix + ".png"))
    }
}
