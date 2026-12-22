// 主界面：WKWebView 加载 Core 的网页界面（GET /），桥按 web/src/lib/bridge.ts，同 macOS WebView.swift：
// 页面加载前注入 window.__PAM_NATIVE__（platform=ios、会话、能力…）；令牌变了调 window.pamNative.setSession(s)。
// 页面 → 原生：window.webkit.messageHandlers.pam.postMessage({type, …})，有回复的用 WKScriptMessageHandlerWithReply。
// 另注入两个垫片：navigator.vibrate（页面点按时的轻震，WKWebView 没有）和 navigator.share（交系统分享面板）。
// 页面候选（AppModel.pageCandidates）第一条打不开或 20 秒没 ready 就换下一条；都不行显示「重试」。
// 拍照 / 选图：<input type=file> 由 WKWebView 自己弹系统的相机和照片选择（Info.plist 里有用途说明）。
import SwiftUI
import UIKit
import WebKit

@MainActor
final class PageState: ObservableObject {
    @Published var ready = false
    @Published var failed = false
    weak var web: WKWebView?
    var retry: (() -> Void)?
}

struct WebContainer: UIViewRepresentable {
    @ObservedObject var model: AppModel
    let page: PageState

    func makeCoordinator() -> Coordinator { Coordinator(model: model, page: page) }

    func makeUIView(context: Context) -> WKWebView {
        let c = context.coordinator
        let cfg = WKWebViewConfiguration()
        cfg.allowsInlineMediaPlayback = true
        cfg.mediaTypesRequiringUserActionForPlayback = []
        cfg.userContentController.addScriptMessageHandler(c, contentWorld: .page, name: "pam")
        let web = WKWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = c
        web.uiDelegate = c
        web.isOpaque = false
        web.backgroundColor = .systemBackground
        web.scrollView.contentInsetAdjustmentBehavior = .never  // 页面自己按 env(safe-area-inset-*) 留边
        web.scrollView.bounces = false
        web.allowsBackForwardNavigationGestures = false
        if #available(iOS 16.4, *) { web.isInspectable = true }
        c.web = web
        page.web = web
        page.retry = { [weak c] in c?.retry() }
        c.sync()
        return web
    }

    func updateUIView(_ web: WKWebView, context: Context) { context.coordinator.sync() }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandlerWithReply {
        let model: AppModel
        let page: PageState
        weak var web: WKWebView?
        private var candidates: [String] = []
        private var index = 0
        private var loadedBase: String?
        private var pageNav: WKNavigation?
        private var timeout: Task<Void, Never>?
        private var sessionVersion = -1
        private var reloadVersion = -1
        static let readyTimeout: TimeInterval = 20

        init(model: AppModel, page: PageState) { self.model = model; self.page = page }

        /// SwiftUI 刷新时对一遍：候选变了（且现在的页面不在新候选里）、要求重载、会话变了
        func sync() {
            let c = model.pageCandidates
            if model.reloadVersion != reloadVersion {
                reloadVersion = model.reloadVersion
                candidates = c
                if !c.isEmpty { load(0) }
                sessionVersion = model.sessionVersion
                return
            }
            if c != candidates {
                candidates = c
                if let lb = loadedBase, c.contains(lb) { index = c.firstIndex(of: lb) ?? 0 } else if !c.isEmpty { load(0) }
            }
            if model.sessionVersion != sessionVersion {
                sessionVersion = model.sessionVersion
                if page.ready { pushSession() }
            }
        }

        func retry() { if !candidates.isEmpty { load(0) } }

        private func load(_ i: Int) {
            guard let web else { return }
            timeout?.cancel()
            guard i < candidates.count else { page.failed = true; page.ready = false; return }
            index = i
            page.ready = false
            page.failed = false
            let base = candidates[i]
            installScripts(web.configuration.userContentController)
            let target = FrontEntries.carryRoute(from: loadedBase == nil ? nil : web.url, to: base)
            guard let url = URL(string: target) else { load(i + 1); return }
            loadedBase = base
            pageNav = web.load(URLRequest(url: url, timeoutInterval: 15))
            timeout = Task { [weak self] in
                try? await Task.sleep(nanoseconds: UInt64(Self.readyTimeout * 1_000_000_000))
                guard let self, !Task.isCancelled, !self.page.ready, self.index == i else { return }
                self.load(i + 1)
            }
        }

        private func installScripts(_ ucc: WKUserContentController) {
            ucc.removeAllUserScripts()
            ucc.addUserScript(WKUserScript(source: "window.__PAM_NATIVE__ = \(nativeJSON());" + Self.shims,
                                           injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }

        private func nativeJSON() -> String {
            Shell.nativeJSON(.init(nodeID: Store.nodeID, displayName: Store.displayName, session: model.webSession(), app: Self.appInfo,
                                   theme: Store.theme, customEntry: Store.customEntry, tabOrder: Store.tabOrder,
                                   pendingShareCode: Store.pendingShareCode))
        }

        static var appInfo: [String: String] {
            let i = Bundle.main.infoDictionary
            let version = i?["FamiliarDisplayVersion"] as? String ?? i?["CFBundleShortVersionString"] as? String ?? ""
            return ["version": version, "build": i?["CFBundleVersion"] as? String ?? ""]
        }

        /// navigator.vibrate / navigator.share 垫片：消息只由这里发，web 的 NATIVE_MESSAGES 表里没有
        static let shims = """
        ;(function(){var h=window.webkit&&window.webkit.messageHandlers&&window.webkit.messageHandlers.pam;if(!h)return;
        try{navigator.vibrate=function(p){try{h.postMessage({type:'haptic'})}catch(e){}return true}}catch(e){}
        try{navigator.share=function(d){d=d||{};return Promise.resolve(h.postMessage({type:'share',title:String(d.title||''),text:String(d.text||''),url:String(d.url||'')})).then(function(r){if(!r||!r.ok){var e=new Error('Share canceled');e.name='AbortError';throw e}})};
        navigator.canShare=function(d){return !!d&&!(d.files&&d.files.length)}}catch(e){}})();
        """

        private func pushSession() {
            let s = model.webSession().map { Shell.json($0) } ?? "null"
            web?.evaluateJavaScript("window.pamNative && window.pamNative.setSession(\(s));")
        }

        private func pageDone() {
            timeout?.cancel()
            page.ready = true
            page.failed = false
            pushSession()
            NodeRoute.shared.handler = { [weak self] hash in self?.go(hash) }
        }

        /// 点通知落到的页面（NodeRoute）：改 hash 路由
        private func go(_ hash: String) {
            guard let lit = try? JSONSerialization.data(withJSONObject: [hash]) else { return }
            web?.evaluateJavaScript("location.hash = \(String(decoding: lit, as: UTF8.self))[0];")
        }

        // MARK: 导航

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
            guard let u = navigationAction.request.url else { return .allow }
            let mainFrame = navigationAction.targetFrame?.isMainFrame ?? true
            if mainFrame, Shell.isExternal(u, pageBase: loadedBase) {
                if Self.openable(u) { _ = await UIApplication.shared.open(u) }
                return .cancel
            }
            return .allow
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse) async -> WKNavigationResponsePolicy {
            if navigationResponse.isForMainFrame, let r = navigationResponse.response as? HTTPURLResponse, r.statusCode >= 400 {
                if !page.ready { load(index + 1) }
                return .cancel
            }
            return .allow
        }

        /// target=_blank / window.open：外部链接交系统；Core 自己的地址（带令牌的文件链接）不交出去
        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            if let u = navigationAction.request.url, Shell.isExternal(u, pageBase: loadedBase), Self.openable(u) { UIApplication.shared.open(u) }
            return nil
        }

        static func openable(_ u: URL) -> Bool { ["http", "https", "mailto", "tel", "sms", "maps", "itms-apps"].contains(u.scheme?.lowercased() ?? "") }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            if (error as NSError).code == NSURLErrorCancelled { return }
            if navigation != nil, navigation === pageNav, !page.ready { load(index + 1) }
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            if (error as NSError).code == NSURLErrorCancelled { return }
            if navigation != nil, navigation === pageNav, !page.ready { load(index + 1) }
        }

        /// 页面进程被系统回收（后台久了常见）：原地重载
        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { load(index) }

        /// 语音输入要麦克风：只给 Core 自己的页面
        func webView(_ webView: WKWebView, decideMediaCapturePermissionsFor origin: WKSecurityOrigin, initiatedBy frame: WKFrameInfo, type: WKMediaCaptureType) async -> WKPermissionDecision {
            frame.isMainFrame ? .prompt : .deny
        }

        func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo) async {
            await Dialogs.alert(message)
        }

        func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo) async -> Bool {
            await Dialogs.confirm(message)
        }

        // MARK: 桥

        func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) async -> (Any?, String?) {
            guard message.frameInfo.isMainFrame else { return (nil, "main frame only") }
            let body = message.body as? [String: Any] ?? [:]
            switch body["type"] as? String {
            case "ready":
                pageDone()
            case "session.save":
                if let s = body["session"] as? [String: Any] { model.adoptWebSession(s) }
            case "session.clear":  // 设置 › 设备「退出登录」：丢掉本机存的令牌后重新走登录（AppModel.signedOutByWeb）
                model.signedOutByWeb()
            case "app.get":
                return (Self.appInfo, nil)
            case "update.get", "update.install":
                return (nil, nil)
            case "update.check":  // 新版走 TestFlight / App Store
                return (["state": "latest"], nil)
            case "permissions.get":
                return (nil, nil)
            case "permissions.open":
                if let u = URL(string: UIApplication.openSettingsURLString) { _ = await UIApplication.shared.open(u) }
            case "appearance.set":
                if let t = body["theme"] as? String { Store.theme = t; Appearance.apply(t) }
            case "entry.custom.set":
                Store.customEntry = body["entry"] as? [String: Any]
            case "tab_order.set":
                Store.tabOrder = body["order"] as? [String]
            case "app_lock.get":
                return (AppLock.shared.snapshot(), nil)
            case "app_lock.set":
                return (await AppLock.shared.set(enabled: body["enabled"] as? Bool, afterS: body["after_s"] as? Int), nil)
            case "app_lock.verify":
                return (["ok": await AppLock.shared.authenticate()], nil)
            case "file.open":
                guard let web else { return (["ok": false, "reason": "other"], nil) }
                return (await FileOpener.shared.handle(body, web: web), nil)
            case "clipboard.share_code":
                let clip = UIPasteboard.general.string
                guard let code = FirstOpen.pendingCode(fromClipboard: clip, handled: Store.handledShareCodes) else { return (["code": NSNull()], nil) }
                let r: [String: Any] = ["code": code, "from": FirstOpen.sharer(in: clip) as Any? ?? NSNull()]
                return (r, nil)
            case "share.pending.clear":
                Store.pendingShareCode = nil
                Store.handledShareCodes = FirstOpen.handledCodes(Store.handledShareCodes, adding: body["handled"] as? String)
            case "firstopen":
                model.returnToFirstOpen()
            case "privacy.show":
                ConsentCenter.shared.showNotice = true
            case "share":
                guard let web else { return (["ok": false], nil) }
                var items: [Any] = []
                if let t = body["text"] as? String, !t.isEmpty { items.append(t) }
                if let s = body["url"] as? String, let u = URL(string: s) { items.append(u) }
                return (["ok": await Share.present(items, from: web)], nil)
            case "haptic":
                UIImpactFeedbackGenerator(style: .light).impactOccurred()
            case "notify.prefs.set", "avatar.style.set", "firstrun.done", "window.show":
                break
            default:
                return (nil, "unknown message")
            }
            return (nil, nil)
        }
    }
}

/// 外观：system / light / dark（页面 appearance.set）
@MainActor
enum Appearance {
    static func apply(_ theme: String) {
        let style: UIUserInterfaceStyle = theme == "light" ? .light : theme == "dark" ? .dark : .unspecified
        for case let s as UIWindowScene in UIApplication.shared.connectedScenes { s.windows.forEach { $0.overrideUserInterfaceStyle = style } }
    }
}

/// 最上层的控制器（弹分享面板、预览、对话框用）
@MainActor
enum TopVC {
    static func get() -> UIViewController? {
        let scene = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first { $0.activationState == .foregroundActive }
            ?? UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first
        var vc = scene?.windows.first(where: \.isKeyWindow)?.rootViewController ?? scene?.windows.first?.rootViewController
        while let p = vc?.presentedViewController { vc = p }
        return vc
    }
}

@MainActor
enum Share {
    /// 系统分享面板；用户分享了回 true，取消回 false
    static func present(_ items: [Any], from view: UIView) async -> Bool {
        guard !items.isEmpty, let top = TopVC.get() else { return false }
        return await withCheckedContinuation { c in
            let vc = UIActivityViewController(activityItems: items, applicationActivities: nil)
            vc.popoverPresentationController?.sourceView = view
            vc.popoverPresentationController?.sourceRect = CGRect(x: view.bounds.midX, y: view.bounds.maxY - 80, width: 1, height: 1)
            vc.completionWithItemsHandler = { _, done, _, _ in c.resume(returning: done) }
            top.present(vc, animated: true)
        }
    }
}

@MainActor
enum Dialogs {
    static func alert(_ text: String) async {
        guard let top = TopVC.get() else { return }
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
            let a = UIAlertController(title: nil, message: text, preferredStyle: .alert)
            a.addAction(UIAlertAction(title: "好", style: .default) { _ in c.resume() })
            top.present(a, animated: true)
        }
    }

    static func confirm(_ text: String) async -> Bool {
        guard let top = TopVC.get() else { return false }
        return await withCheckedContinuation { c in
            let a = UIAlertController(title: nil, message: text, preferredStyle: .alert)
            a.addAction(UIAlertAction(title: "取消", style: .cancel) { _ in c.resume(returning: false) })
            a.addAction(UIAlertAction(title: "好", style: .default) { _ in c.resume(returning: true) })
            top.present(a, animated: true)
        }
    }
}
