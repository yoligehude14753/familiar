// WKWebView 只加载 app://familiar/index.html。首启、等待原生会话、已登录共用包内 Web。
// Core 地址只进桥的 session / core_base，网络切换不替换正在显示的文档。
// 桥按 web/src/lib/bridge.ts：页面加载前注入 window.__PAM_NATIVE__ = {session, node_id, platform, firstOpen, capabilities…}；令牌变化后调 window.pamNative.setSession(s)。
// 页面 → 原生 postMessage({type}): ready（回 setSession）、session.save（web 自己刷新/自动登录后，原生跟着换刷新令牌）、
// notify（不再弹：通知只由原生按 Core 事件弹，避免重复；仍回 true 兼容旧页面）、permissions.get（系统授权状态）、
// permissions.open {kind}（打开系统设置对应面板，kind = screen/automation/files/accessibility/notifications）。
// 首屏那几条（契约 §3，与 windows/src/bridge.ts 同构）：localcore.install / localcore.progress（在这台电脑上装 Familiar、进度）、
// firstopen.done（配对完成，换到会话入口）、firstopen.entry（填自选入口）、firstopen.rotate（node_taken 换个设备标识）、
// share.pending.set / get / clear（算力口令跨 origin 的唯一通道）、share.check、clipboard.share_code。
// 权限页（settings-permissions 4.15）：permissions.get 另带 actions/system/needs_restart；permissions.set {key,value}、permissions.request {item}、
// permissions.open {item: screen_recording/full_disk_access/accessibility/automation/notifications}、app.relaunch；状态变了原生调 pamNative.setPermissions(obj)。
// 被屏蔽的 App：permissions.get 带 blocked_apps [{path,name}]；permissions.blocked_apps.add {path?|name?} / .remove {path|name}。
// 被屏蔽的文件夹（SP-24）：permissions.get 带 blocked_folders [{path,name}]；permissions.blocked.add {path?}（不带 path 弹选文件夹面板）→ {status: added/exists/covered/cancelled, name}、permissions.blocked.remove {path}。
// OTA：Updater 把新版下载并校验好后，__PAM_NATIVE__.update / pamNative.setUpdate({version,build}) 推给页面，侧边栏显示小标记；
// 页面 update.get 取当前值、update.install 触发替换重启。
// 设置 → 关于：__PAM_NATIVE__.app / app.get = {version, build}（Info.plist）；update_status / pamNative.setUpdateStatus / update.check = {state, version, reason}
// （state 多一个 off：Core 说这个安装没有更新服务 —— 自编译 / open 档、或更新检查被关了，关于页照它说「不提供自动更新」，不当检查失败）。
// 包内文档启动超过 3 秒、内容进程中止或资源损坏时显示可重试的错误页。Core 连接由 Web 显示。
// 设置 → 通知：注入本机通知偏好，页面发 notify.prefs.set {prefs}、notify.auth.request（打开「允许通知」时申请，回 granted/denied/not_determined）；授权状态和「去开启」沿用 permissions.get / permissions.open{kind:notifications}。
// 系统验证：capabilities 含 "device_verify" 时 web 数据控制在重置、恢复前调 device.verify → {ok}（AppLock.verifyDataOp）。
// 应用锁（app-lock §3.13）：__PAM_NATIVE__.capabilities 含 "app_lock" 时 web 设置里才显示「应用锁」行；app_lock.get / app_lock.set / app_lock.verify 见 AppLock.swift。
// 下载（文件卡点下载：<a download> 或 Content-Disposition: attachment）走 WKDownloadDelegate：存到 ~/Downloads（重名加 (1)…），完成后在 Finder 里选中。
// file.open {mode: open|quicklook|share|save|reveal, url, name, key, anchor?} → {ok, path?} / {ok:false, reason}：文件卡、附件、压缩包成员、预览页的打开 / 快速查看 / 分享 /
// 存到“下载” / 在 Finder 中显示（带进度 pamNative.fileEvent），file.reveal {path}，file.evict {ids}（删掉的附件清缓存），见 FileOpen.swift。页面有桥时下载都走这条，不再弹下载失败窗口；WKDownload 只剩页内其他下载链接。
import SwiftUI
import WebKit

/// window.open 的固定平台分享白名单：只接受 Web 分享面板里这几个精确 URL，不接受任意 scheme / 路径 / 参数。
enum SharePlatformPolicy {
    static let allowedURLs: Set<String> = ["weixin://", "xhsdiscover://", "mqq://", "feishu://"]

    static func allows(_ url: URL) -> Bool {
        allowedURLs.contains(url.absoluteString)
    }
}

/// 图片右键菜单（media-images M5 / MI-03）：页面里 <img> 的地址带 ?access_token=，去掉会把地址交出去的项
/// （在新窗口中打开图片 / 拷贝图片地址 / 在新窗口中打开链接），保留“拷贝图片”“存储图片…”等。
/// WebKit 的菜单项 identifier 是内部名（WKMenuItemIdentifierOpenImageInNewWindow 之类），按子串匹配；未在实机逐项核对（U-4）。
final class PamWebView: WKWebView {
    static let blockedMenuIDs = ["OpenImageInNewWindow", "CopyImageURL", "CopyImageUrl", "OpenLinkInNewWindow", "OpenFrameInNewWindow"]

    static func carriesToken(_ u: URL) -> Bool {
        let parts = URLComponents(url: u, resolvingAgainstBaseURL: false)
        let fragment = URLComponents(string: "?" + (parts?.fragment ?? ""))
        return ((parts?.queryItems ?? []) + (fragment?.queryItems ?? [])).contains { ["access_token", "ticket", "join"].contains($0.name) }
    }

    override func willOpenMenu(_ menu: NSMenu, with event: NSEvent) {
        for item in menu.items where Self.blockedMenuIDs.contains(where: { item.identifier?.rawValue.contains($0) ?? false }) {
            menu.removeItem(item)
        }
        // 去掉后可能剩下开头 / 结尾 / 连续的分隔线
        while let f = menu.items.first, f.isSeparatorItem { menu.removeItem(f) }
        while let l = menu.items.last, l.isSeparatorItem { menu.removeItem(l) }
        var prevSep = false
        for item in menu.items { if item.isSeparatorItem && prevSep { menu.removeItem(item) } else { prevSep = item.isSeparatorItem } }
        super.willOpenMenu(menu, with: event)
    }

    /// 顶部拖动条里的按下先记下，页面判定按的不是按钮之类再发 window.drag，原生拿它拖窗口（WindowChrome）
    override func mouseDown(with event: NSEvent) {
        WindowChrome.lastDown = WindowChrome.inBand(event) ? event : nil
        super.mouseDown(with: event)
    }
}

/// 线程安全的 Core 来源快照：scheme handler 收请求时读取最新一份（连接 / 切换 Core 时主线程更新）。
private final class CoreURLsSnapshot: @unchecked Sendable {
    private let lock = NSLock()
    private var value: [String] = []
    func set(_ v: [String]) { lock.lock(); value = v; lock.unlock() }
    func get() -> [String] { lock.lock(); defer { lock.unlock() }; return value }
}

struct CoreWebView: NSViewRepresentable {
    @ObservedObject var state: AppState
    @ObservedObject var ota = Updater.shared  // ready 变了 → updateNSView → pushUpdate

    func makeCoordinator() -> Coordinator { Coordinator(state) }

    func makeNSView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        // 专用存储隔离旧版 Core 托管页及其他 WebView；重置只清本应用的包内页面数据。
        cfg.websiteDataStore = WKWebsiteDataStore(forIdentifier: UUID(uuidString: "63CC14AD-FD85-4B5D-B175-E84CFB2D0453")!)
        // 包内前端（app://familiar/*，P14/P7）：与 Electron 的 protocol.handle('app') 同构，只在 Bundle 里的 Core/web 里取文件
        cfg.setURLSchemeHandler(context.coordinator.schemeHandler, forURLScheme: AppSchemeHandler.scheme)
        cfg.userContentController.addScriptMessageHandler(context.coordinator, contentWorld: .page, name: "pam")
        #if DEBUG
        cfg.preferences.setValue(true, forKey: "developerExtrasEnabled")  // 只在 debug 构建里有右键“检查元素”
        #endif
        let web = PamWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = context.coordinator
        web.uiDelegate = context.coordinator // 输入栏「+」的 <input type=file>（chat-composer CC-08）
        #if DEBUG
        if #available(macOS 13.3, *) { web.isInspectable = true }
        #endif
        // 和原生窗口、网页底色一致，切换入口时不闪屏。
        web.setValue(false, forKey: "drawsBackground")
        web.wantsLayer = true
        web.layer?.backgroundColor = NSColor(StateColor.bgPrimary).cgColor
        context.coordinator.web = web
        context.coordinator.watchRoute(web)
        Dictation.shared.web = web
        Shell.reset(web)
        context.coordinator.loadIfNeeded(force: true)
        return web
    }

    func updateNSView(_ web: WKWebView, context: Context) {
        context.coordinator.updateCoreURLs()
        context.coordinator.loadIfNeeded(force: false)
        context.coordinator.pushNative()
        context.coordinator.pushUpdate()
        context.coordinator.pushStatus()
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandlerWithReply, WKDownloadDelegate {
        /// web 的 <input type=file>：WKWebView 不自带选择框，用 NSOpenPanel 弹系统文件选择框
        func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
            let panel = NSOpenPanel()
            panel.allowsMultipleSelection = parameters.allowsMultipleSelection
            panel.canChooseDirectories = false
            panel.canChooseFiles = true
            if let w = webView.window {
                panel.beginSheetModal(for: w) { r in completionHandler(r == .OK ? panel.urls : nil) }
            } else {
                completionHandler(panel.runModal() == .OK ? panel.urls : nil)
            }
        }

        /// web 的 getUserMedia（语音输入走 Core 时网页自己录音）：同源且只要麦克风才放行（MediaCapture.allowed，与 Windows 壳同一口径）；系统麦克风授权框仍由系统弹
        func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType, decisionHandler: @escaping (WKPermissionDecision) -> Void) {
            let ok = MediaCapture.allowed(originScheme: origin.protocol, originHost: origin.host, originPort: origin.port, pageURL: webView.url, microphoneOnly: type == .microphone)
            decisionHandler(ok ? .grant : .deny)
        }

        /// 页内 target=_blank / window.open（markdown 链接、产物 HTML 里的外链，artifacts-preview E7）：http(s) 交系统浏览器、mailto 交邮件应用（chat-messages E15），不在应用里开新窗口
        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            // 带 access_token 的 Core 地址（图片“在新窗口中打开”等）不交系统浏览器，令牌不进浏览器历史（media-images M5，兜底）
            if let u = navigationAction.request.url, PamWebView.carriesToken(u) { return nil }
            if let u = navigationAction.request.url {
                if let s = u.scheme?.lowercased(), ["http", "https", "mailto"].contains(s) {
                    NSWorkspace.shared.open(u)
                } else if SharePlatformPolicy.allows(u) {
                    NSWorkspace.shared.open(u)
                }
            }
            return nil
        }

        let state: AppState
        weak var web: WKWebView?
        let schemeHandler = AppSchemeHandler()
        private let coreURLsSnapshot = CoreURLsSnapshot()
        private var loadedMode: ShellPageMode?
        private var loadNumber = 0
        private var pageNav: WKNavigation?
        private var pageWatch: Task<Void, Never>?
        private weak var slowNotice: NSView?
        static let pageTimeoutS: UInt64 = 3
        private var lastPushed = ""
        private var lastUpdate = 0
        private var downloads: [ObjectIdentifier: URL] = [:]  // 进行中的下载 → 目标文件
        /// 诚实的错误面板（只在 WKWebView 自己崩了 / 包内前端资源缺失时出现，P14）：记正在显示的那份文案，同样内容不重载
        private var shownError: String?
        /// 原生这一路真的收到的错误（错误面板「复制日志」原样带走，不做二次解释）
        private var errorLog: [String] = []
        private var didResumeChat = false
        private var routeWatch: NSKeyValueObservation?
        /// 统一原生传输桥（RPC / 事件 / HTTP / WS / 鉴权 / 会话清理）与 OwnMachine React 桥（SSH 安装 / 引擎）。
        lazy var transport: ShellTransportBridge = {
            ShellTransportBridge(state: self.state, emit: { [weak self] msg in self?.emitNative(msg) })
        }()
        lazy var ownMachine: OwnMachineSSHBridge = {
            OwnMachineSSHBridge(emit: { [weak self] msg in self?.emitNative(msg) })
        }()

        /// 页面 hash 路由一变（含页内 location.hash / pushState）就记下最近的聊天会话，下次冷启动回到它（ColdStart.chatRoute）；
        /// 切到另一段会话时把焦点放进输入框（同新旁聊草稿页，MC28）
        func watchRoute(_ web: WKWebView) {
            routeWatch = web.observe(\.url, options: [.new]) { [weak self] w, _ in
                Task { @MainActor in
                    let r = ColdStart.chatRoute(w.url)
                    if let r, r != ColdStart.lastChat { ColdStart.lastChat = r }
                    guard let self else { return }
                    if let r, r != self.viewedChat, Shell.pageReady { Shell.focusComposer() }
                    self.viewedChat = r
                }
            }
        }
        private var viewedChat: String?  // 上次路由所在的会话（chatRoute）；不在聊天页为 nil

        init(_ state: AppState) {
            self.state = state
            super.init()
            let snapshot = coreURLsSnapshot
            schemeHandler.coreURLsProvider = { [weak self] in
                if Thread.isMainThread, let self {
                    return MainActor.assumeIsolated { self.currentCoreURLs() }
                }
                return snapshot.get()
            }
            updateCoreURLs()
            SystemAccess.observe()
            // 原生「重新连接」成功（settings-devices §7.4）：带新会话重新加载页面
            NotificationCenter.default.addObserver(forName: AppState.reloadWebNote, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.loadIfNeeded(force: true) }
            }
            // 包内首屏开着时又点了一条加入链接（familiar://join#…）：换到同一页的 #join= 载荷交给页面兑换
            // （同 Windows entry.joinLoadUrl：只换 hash，文档不重载）
            NotificationCenter.default.addObserver(forName: FirstOpen.joinLinkPending, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.openJoinLinkInPage() }
            }
            // 包内首屏开着时又收到算力链接（familiar://…/s#…）：直接把口令事件推给页面（web main.tsx 监听 pam-share-code）
            NotificationCenter.default.addObserver(forName: FirstOpen.shareCodePending, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in
                    guard let self, let code = Store.pendingShareCode, let data = try? JSONSerialization.data(withJSONObject: code),
                          let js = String(data: data, encoding: .utf8) else { return }
                    self.push("window.dispatchEvent(new CustomEvent('pam-share-code', { detail: \(js) }))")
                }
            }
            // 权限页（settings-permissions 4.7）：档位 / 授权状态变了推给页面
            NotificationCenter.default.addObserver(forName: SystemAccess.changedNote, object: nil, queue: .main) { [weak self] n in
                let snap = n.userInfo ?? [:]
                Task { @MainActor in
                    guard let self else { return }
                    self.push("window.pamNative && window.pamNative.setPermissions && window.pamNative.setPermissions(\(self.json(snap)));")
                }
            }
            // soul 形象（B:soul-avatar 5.9）：最小化 / 被完全挡住时 WKWebView 不一定把页面设成 hidden，按窗口遮挡状态告诉页面暂停
            NotificationCenter.default.addObserver(forName: NSWindow.didChangeOcclusionStateNotification, object: nil, queue: .main) { [weak self] n in
                Task { @MainActor in
                    guard let self, let web = self.web, let w = n.object as? NSWindow, w === web.window else { return }
                    let vis = w.occlusionState.contains(.visible) && !w.isMiniaturized
                    self.push("window.dispatchEvent(new CustomEvent('pam-native-visible', {detail: \(vis)}))")
                }
            }
            _ = transport
            _ = ownMachine
        }

        private var pageMode: ShellPageMode {
            ShellPageMode(firstOpen: state.showsFirstOpen, hasSession: state.nativeSession() != nil)
        }

        func sessionJSON() -> String {
            guard let s = state.nativeSession(), let d = try? JSONSerialization.data(withJSONObject: s) else { return "null" }
            return String(decoding: d, as: UTF8.self)
        }

        /// 只把未处理的剪贴板口令交给首屏。深链暂存的口令另走 pending_share_code。
        private var firstOpenClipboardCode: String? {
            guard state.showsFirstOpen else { return nil }
            let clip = NSPasteboard.general.string(forType: .string)
            return FirstOpen.pendingCode(fromClipboard: clip, handled: Store.handledShareCodes)
        }

        /// 首启无凭据。已有绑定时由原生刷新，Web 等待会话，避免两端同时轮换令牌。
        /// transport：统一原生传输桥（协议 1，原生独占令牌刷新 / Noise / 中继 / 文件传输）；capabilities 里新增 native_transport / node_projects。
        func nativeJSON() -> String { "{\"platform\":\"macos\",\"group\":\(Self.groupJSON),\"node_id\":\"\(Store.nodeID)\",\"display_name\":\(jsonString(Store.displayName)),\"session\":\(sessionJSON()),\"firstOpen\":\(state.showsFirstOpen),\"session_pending\":\(pageMode == .pending),\"core_base\":\(state.pendingCoreBase.map(jsonString) ?? "null"),\"update\":\(updateJSON()),\"app\":\(json(Self.appInfo)),\"update_status\":\(json(Updater.shared.statusDict)),\"notify_prefs\":\(json(Store.notifyPrefs)),\"capabilities\":[\"app_lock\",\"device_verify\",\"dictation\",\"mic\",\"own_machine_ssh\",\"own_familiar\",\"keep_awake\",\"login_item\",\"mcp_oauth\",\"local_core\",\"share_platforms\",\"native_transport\",\"node_projects\"],\"transport\":{\"protocol\":1,\"mode\":\"native\",\"auth\":[\"login\",\"device\",\"refresh\",\"join\"],\"relay_tunnel\":true,\"ws_tunnel\":true},\"app_lock_on\":\(AppLock.shared.configured),\"back_on_cloud\":\(Int(state.backOnCloudAt)),\"custom_entry\":\(customEntryJSON()),\"tab_order\":\(Store.tabOrder.map { json($0) } ?? "null"),\"account_name\":\(jsonString(NSFullUserName())),\"pending_share_code\":\(Store.pendingShareCode.map(jsonString) ?? "null"),\"first_open_clipboard_code\":\(firstOpenClipboardCode.map(jsonString) ?? "null")}" }

        /// 导航完成前不把下一份令牌推给上一份文档。
        func push(_ js: String) {
            guard let web, shownError == nil, ShellTrust.isEntry(web.url), isCurrentDocument(web.url) else { return }
            web.evaluateJavaScript(js)
        }

        /// 原生 → 网页的传输桥推送（§0.1 回调面：transport.event/state/hello/http/ws/session 与 ownmachine.ssh.event）。
        func emitNative(_ msg: [String: Any]) {
            guard let data = try? JSONSerialization.data(withJSONObject: msg), let js = String(data: data, encoding: .utf8) else { return }
            switch msg["type"] as? String ?? "" {
            case "transport.event":
                push("window.pamNative && window.pamNative.onTransportEvent && window.pamNative.onTransportEvent(\(js));")
            case "transport.state":
                push("window.pamNative && window.pamNative.onTransportState && window.pamNative.onTransportState(\(js));")
            case "transport.hello":
                push("window.pamNative && window.pamNative.onTransportHello && window.pamNative.onTransportHello(\(js));")
            case "transport.http.data", "transport.http.end", "transport.http.error":
                push("window.pamNative && window.pamNative.onTransportHttp && window.pamNative.onTransportHttp(\(js));")
            case "transport.ws.open", "transport.ws.message", "transport.ws.close", "transport.ws.error":
                push("window.pamNative && window.pamNative.onTransportWs && window.pamNative.onTransportWs(\(js));")
            case "transport.session":
                if let s = msg["session"] as? [String: Any],
                   let d = try? JSONSerialization.data(withJSONObject: s), let sessionJS = String(data: d, encoding: .utf8) {
                    push("window.pamNative && window.pamNative.setSession && window.pamNative.setSession(\(sessionJS));")
                    // onTransportSession 的回调参数是 NativeSession 本体（不是信封），与 bridge.ts 一致
                    push("window.pamNative && window.pamNative.onTransportSession && window.pamNative.onTransportSession(\(sessionJS));")
                } else {
                    push("window.pamNative && window.pamNative.setSession && window.pamNative.setSession(null);")
                    push("window.pamNative && window.pamNative.onTransportSession && window.pamNative.onTransportSession(null);")
                }
            case "ownmachine":
                // 契约推送 {type:"ownmachine", event, payload}；页面回调拿到的 event 是摊平后的状态（含 event 名），
                // 与 Android ShellWebHost 的 onOwnMachine 形状一致。
                var ev = msg["payload"] as? [String: Any] ?? [:]
                ev["event"] = msg["event"] as? String ?? "ownmachine.ssh.event"
                let eventJS = (try? JSONSerialization.data(withJSONObject: ev)).flatMap { String(data: $0, encoding: .utf8) } ?? "{}"
                push("window.pamNative && window.pamNative.onOwnMachine && window.pamNative.onOwnMachine(\(eventJS));")
            default:
                break
            }
        }

        private func isCurrentDocument(_ url: URL?) -> Bool {
            guard let url else { return false }
            let id = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "_r" }?.value
            return loadNumber == 1 ? id == nil : id == String(loadNumber)
        }

        /// 自选入口（Store.customEntry），没有是 null；web lib/bridge.ts customEntry() 读
        func customEntryJSON() -> String {
            guard !state.showsFirstOpen, let c = Store.customEntry, let d = try? JSONEncoder().encode(c) else { return "null" }
            return String(decoding: d, as: UTF8.self)
        }

        static var appInfo: [String: Any] {
            ["version": Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "",
             "build": Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "",
             "notes": Bundle.main.object(forInfoDictionaryKey: "PamReleaseNotes") as? String ?? ""]  // 这一版的更新说明（build_app.sh 写入），关于页列出
        }
        /// 群组版（D6）：build_app.sh 按配置档把 PamGroup 写进 Info.plist，页面的 __PAM_NATIVE__.group 与它对齐；
        /// 没写 = 普通版 false。别的 Pam* 键都是 plutil -string 写进去的，所以字符串 "1"/"true" 与真布尔两种都认
        static var groupJSON: String {
            switch Bundle.main.object(forInfoDictionaryKey: "PamGroup") {
            case let b as Bool: return b ? "true" : "false"
            case let s as String: return ["1", "true", "yes", "on"].contains(s.lowercased()) ? "true" : "false"
            default: return "false"
            }
        }
        /// 字符串的 JSON 字面量（带引号、已转义）；壳内 web 登录用原生的设备名（settings-devices：两层共用 node_id，名字不来回改）
        func jsonString(_ v: String) -> String {
            (try? JSONSerialization.data(withJSONObject: v, options: .fragmentsAllowed)).map { String(decoding: $0, as: UTF8.self) } ?? "\"\""
        }
        func json(_ o: Any) -> String {
            guard let d = try? JSONSerialization.data(withJSONObject: o) else { return "null" }
            return String(decoding: d, as: UTF8.self)
        }
        private var lastStatus = ""
        func pushStatus() {
            let j = json(Updater.shared.statusDict)
            guard j != lastStatus, web != nil else { return }
            lastStatus = j
            push("window.pamNative && window.pamNative.setUpdateStatus && window.pamNative.setUpdateStatus(\(j));")
        }

        /// 已就绪的新版（没有就是 null）
        var update: [String: Any]? { Updater.shared.ready.map { ["version": $0.version, "build": $0.build] } }
        func updateJSON() -> String {
            guard let u = update, let d = try? JSONSerialization.data(withJSONObject: u) else { return "null" }
            return String(decoding: d, as: UTF8.self)
        }

        func pushUpdate() {
            let b = Updater.shared.ready?.build ?? 0
            guard b != lastUpdate, web != nil else { return }
            lastUpdate = b
            push("window.pamNative && window.pamNative.setUpdate && window.pamNative.setUpdate(\(updateJSON()));")
        }

        func loadIfNeeded(force: Bool) {
            guard let web else { return }
            let mode = pageMode
            if !force, let loadedMode, !loadedMode.needsReload(to: mode) { return }
            loadedMode = mode
            loadNumber += 1
            let number = loadNumber
            slowNotice?.removeFromSuperview()
            pageWatch?.cancel()
            schemeHandler.missingScript = false
            pageNav = nil
            shownError = nil
            web.stopLoading()
            Shell.reset(web)
            Dictation.shared.cancel()
            guard AppSchemeHandler.isReady else {
                showError(missingFilesHint)
                return
            }
            // 不依赖 Core 的探测、握手或网络状态。连不上时 Web 仍可换地址、重试、重置。
            pageWatch = Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: Self.pageTimeoutS * 1_000_000_000)
                guard !Task.isCancelled, let self, self.loadNumber == number else { return }
                if self.schemeHandler.missingScript {
                    self.showError(self.missingFilesHint)
                } else {
                    self.offerRetry()
                }
            }
            if mode == .firstOpen, state.shouldClearWebStorage {
                // 重置和缺件后的干净启动清理专属 Web 存储，临时换地址、重新验证保留草稿。
                let store = web.configuration.websiteDataStore
                Task { @MainActor [weak self] in
                    await store.removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast)
                    guard let self, self.loadNumber == number, self.shownError == nil else { return }
                    self.loadBundle(mode)
                }
            } else {
                loadBundle(mode)
            }
        }

        /// 机器繁忙时 ready 可能排在超时回调之后。保留正在启动的文档，用户可立即重试。
        private func offerRetry() {
            guard let web else { return }
            let notice = NSHostingView(rootView: HStack(spacing: 12) {
                Text(verbatim: L("应用内页面在 %d 秒内未能启动，请重试。", Int(Self.pageTimeoutS)))
                Button(L("重试")) { [weak self] in self?.loadIfNeeded(force: true) }
            }.padding(12).background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12)))
            notice.identifier = NSUserInterfaceItemIdentifier("familiar.page.retry")
            notice.translatesAutoresizingMaskIntoConstraints = false
            web.addSubview(notice)
            NSLayoutConstraint.activate([
                notice.centerXAnchor.constraint(equalTo: web.centerXAnchor),
                notice.bottomAnchor.constraint(equalTo: web.bottomAnchor, constant: -24),
            ])
            slowNotice = notice
        }

        private func loadBundle(_ mode: ShellPageMode) {
            guard let web else { return }
            // img / media / iframe 可读取本次会话的 Core 资源；主框架及脚本始终只来自包内。
            updateCoreURLs()
            let ucc = web.configuration.userContentController
            ucc.removeAllUserScripts()
            let script = ShellTrust.nativeAssignment(json: nativeJSON()) + Shell.attentionDefault
            ucc.addUserScript(WKUserScript(source: script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
            ucc.addUserScript(WKUserScript(source: Shell.pageScript, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
            if mode == .session, !didResumeChat, let js = ColdStart.resumeScript(ColdStart.lastChat) {
                ucc.addUserScript(WKUserScript(source: js, injectionTime: .atDocumentStart, forMainFrameOnly: true))
            }
            // 同路径只改 hash 不会重新执行文档开始脚本。切换模式时换查询串，热加入只换 hash。
            var url = AppSchemeHandler.entryURL
            if loadNumber > 1 { url.append(queryItems: [URLQueryItem(name: "_r", value: String(loadNumber))]) }
            pageNav = web.load(URLRequest(url: url))
            if pageNav == nil { showError(retryHint, detail: URLError(.cannotOpenFile).localizedDescription) }
        }

        /// 不冻结初始 coreURLs：连接 / 切换 Core、名册变化后刷新允许读取的 Core 来源。
        func currentCoreURLs() -> [String] {
            let mode = pageMode
            return mode == .session ? [state.pendingCoreBase].compactMap { $0 } + Store.roster.map(\.url) : []
        }

        func updateCoreURLs() {
            let urls = currentCoreURLs()
            coreURLsSnapshot.set(urls)
            schemeHandler.coreURLs = urls
        }

        /// 冷启动时通知可能早于建窗；首屏挂载后再取一次，确保加入链接传到页面且只消费一次。
        func openJoinLinkInPage() {
            guard let link = state.firstOpenJoinLink, loadedMode == .firstOpen, state.showsFirstOpen,
                  pageWatch == nil, shownError == nil, let web, ShellTrust.isEntry(web.url), isCurrentDocument(web.url),
                  let payload = FirstOpen.joinPayload(link), !payload.isEmpty else { return }
            state.firstOpenJoinLink = nil
            // 自定义协议为 #<载荷>，网页链接为 #join=<载荷>。Web 统一按后者兑换。
            push("location.hash = \(jsonString("join=" + payload));")
        }

        // MARK: 包内首屏的本机核（localcore.*）

        /// 桥 localcore.progress 的回包（同 windows/src/bridge.ts 的形状：{installing, progress, interrupted}）：
        /// 页面每秒读一次，装的时候按钮置灰、失败原因留在首屏上；interrupted 在 Mac 恒 false（本机核由 launchd 管，没有半个安装）
        func localCoreStatus() -> [String: Any] {
            ["installing": state.localCoreInstalling, "progress": state.localCoreProgress ?? NSNull(),
             "interrupted": false, "installed": SoloCore.installed]
        }

        /// 记下实际加载的页面（入口 + index-*.js），给发版后自检 e2e/test_smoke.py S4 比对。
        /// 目录按 bundle id 分：中文包仍是 Caches/dev.yoli.pam.mac/（e2e 默认读这个），英文包写 Caches/dev.yoli.pam.mac.global/，两个都装时不互相覆盖。
        static var loadedFile: URL {
            FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Library/Caches/\(Bundle.main.bundleIdentifier ?? "dev.yoli.pam.mac")/web_loaded.json")
        }
        private func recordLoaded() {
            guard let web else { return }
            let js = "(document.querySelector('script[type=module][src*=\"/assets/index-\"]')||{}).src||''"
            let base = AppSchemeHandler.entryURL.absoluteString
            web.evaluateJavaScript(js) { r, _ in
                // 不记录 hash：其中可能带一次性加入链接。
                let o: [String: Any] = ["base": base, "location": base, "index_js": r as? String ?? "",
                                        "override": false, "at": ISO8601DateFormatter().string(from: Date())]
                if let d = try? JSONSerialization.data(withJSONObject: o) { try? d.write(to: Self.loadedFile) }
            }
        }

        /// 静态占位也会触发 didFinish，只有 React 挂载后发来的 ready 才算启动成功。
        private func pageDone() {
            guard pageWatch != nil, shownError == nil else { return }
            slowNotice?.removeFromSuperview()
            pageWatch?.cancel()
            pageWatch = nil
            if loadedMode == .session { didResumeChat = true }
            Shell.flush()
            Shell.focusComposer()
            pushNative(force: true)
            openJoinLinkInPage()
            recordLoaded()
        }

        func pushNative(force: Bool = false) {
            let j = "\(state.sessionVersion)|\(state.activeURL ?? "")"
            guard force || j != lastPushed, web != nil else { return }
            lastPushed = j
            push("window.pamNative && window.pamNative.setSession(\(sessionJSON()));")
        }

        private var retryHint: String { L("请重试。如果仍然打不开，请重启 Familiar。") }
        private var missingFilesHint: String { L("应用界面文件缺失，请重新安装 Familiar。") }

        func showError(_ text: String, detail: String? = nil, canRetry: Bool = true) {
            guard let web else { return }
            if let detail { NSLog("Page load failed: %@", detail) }
            recordError(text)
            let body = text.htmlEscaped
            let retryButton = canRetry
                ? #"<button type="button" onclick="window.webkit.messageHandlers.pam.postMessage({action:'reload'})">\#(L("重试").htmlEscaped)</button>"#
                : ""
            let html = """
            <!doctype html><html lang="\(packLocale.language.languageCode?.identifier ?? "zh")"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
            <style>
              :root { color-scheme: light; }
              body { margin: 0; padding: 40px 24px; font: 14px/1.6 -apple-system, "PingFang SC", system-ui, sans-serif;
                     background: #fffaf2; color: #49250f; display: grid; place-items: center; min-height: 100vh; box-sizing: border-box; }
              .card { max-width: 560px; width: 100%; background: #fff; border: 1px solid #eddbc7; border-radius: 18px; padding: 24px; box-sizing: border-box; }
              h1 { font-size: 17px; margin: 0 0 8px; }
              p { margin: 0 0 16px; }
              .row { display: flex; gap: 8px; }
              button { font: inherit; padding: 7px 14px; border-radius: 9px; border: 1px solid #ead1b6; background: #fffaf2; color: inherit; cursor: pointer; }
              button:first-child { border-color: #49250f; background: #49250f; color: #fff; }
              button:focus-visible { outline: 2px solid #a6480b; outline-offset: 3px; }
            </style></head><body><div class="card">
              <h1>\(L("这一屏没能打开").htmlEscaped)</h1>
              <p>\(body)</p>
              <div class="row">
                \(retryButton)
                <button type="button" onclick="window.webkit.messageHandlers.pam.postMessage({action:'copy_log'})">\(L("复制日志").htmlEscaped)</button>
              </div>
            </div></body></html>
            """
            guard html != shownError else { return }  // 同样内容不重载（不重播入场）
            shownError = html
            pageNav = nil
            slowNotice?.removeFromSuperview()
            pageWatch?.cancel()
            pageWatch = nil
            web.stopLoading()
            Shell.showingFallback()
            web.loadHTMLString(html, baseURL: nil)
        }

        /// 复制内容只包含时间和本地化的加载结果，原始诊断留在系统日志。
        private func recordError(_ text: String) {
            let stamp = ISO8601DateFormatter().string(from: Date())
            errorLog.append("\(stamp) \(text)")
            if errorLog.count > 50 { errorLog.removeFirst(errorLog.count - 50) }
            NSLog("\(text)")
        }

        /// 复制版本和最近的加载记录。
        func copyErrorLog() {
            var lines = ["Familiar macOS \(Self.appInfo["version"] ?? "") (\(Self.appInfo["build"] ?? ""))"]
            lines.append(contentsOf: errorLog.suffix(20))
            let text = lines.joined(separator: "\n")
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        }

        // MARK: 导航

        /// 主页面只能是包内入口或壳自己的错误页（ShellTrust）；要去别处时取消，http(s) / mailto 交系统浏览器 / 邮件应用（同 Windows navigationVerdict）。
        /// 子页面（iframe）和新窗口（targetFrame 为 nil，交给 createWebViewWith）不在这里拦
        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
            if navigationAction.shouldPerformDownload { return .download }  // <a download>
            guard let frame = navigationAction.targetFrame, frame.isMainFrame else { return .allow }
            let url = navigationAction.request.url
            if ShellTrust.isEntry(url), isCurrentDocument(url), shownError == nil {
                if navigationAction.navigationType == .reload {
                    loadIfNeeded(force: true)
                    return .cancel
                }
                return .allow
            }
            if shownError != nil, ShellTrust.isOwnPage(url) { return .allow }
            if navigationAction.navigationType == .linkActivated, let url, !PamWebView.carriesToken(url), let s = url.scheme?.lowercased(), ["http", "https", "mailto"].contains(s) {
                NSWorkspace.shared.open(url)
            }
            NSLog("主页面导航到非入口地址，已拦下：\(url?.scheme ?? "")://\(url?.host ?? "")")
            return .cancel
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse) async -> WKNavigationResponsePolicy {
            let r = navigationResponse.response as? HTTPURLResponse
            if navigationResponse.isForMainFrame, let r, r.statusCode >= 400 {
                if r.url?.path.hasPrefix("/v1/") == true {  // 文件下载链接 401/404：不要把整个界面换成 fallback
                    NSLog("下载返回 HTTP \(r.statusCode)")
                    alert(L("下载失败"), r.statusCode == 404 ? L("文件已不存在。") : L("这个文件暂时下载不了，再试一次。"))
                    return .cancel
                }
                if ShellTrust.isEntry(r.url), isCurrentDocument(r.url) {
                    let missing = r.statusCode == 404
                    showError(missing ? missingFilesHint : retryHint, detail: "HTTP \(r.statusCode)")
                }
                return .cancel
            }
            let disp = (r?.value(forHTTPHeaderField: "Content-Disposition") ?? "").lowercased()
            if disp.hasPrefix("attachment") || !navigationResponse.canShowMIMEType { return .download }
            if navigationResponse.isForMainFrame {
                let url = navigationResponse.response.url
                if shownError != nil { return ShellTrust.isOwnPage(url) ? .allow : .cancel }
                return ShellTrust.isEntry(url) && isCurrentDocument(url) ? .allow : .cancel
            }
            return .allow
        }

        func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
        func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

        // MARK: 下载

        func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String) async -> URL? {
            let fm = FileManager.default
            guard let dir = fm.urls(for: .downloadsDirectory, in: .userDomainMask).first else { return nil }
            let name = suggestedFilename.isEmpty ? "download" : suggestedFilename.replacingOccurrences(of: "/", with: "_")
            let base = (name as NSString).deletingPathExtension, ext = (name as NSString).pathExtension
            var url = dir.appendingPathComponent(name)
            var n = 1
            while fm.fileExists(atPath: url.path) {
                url = dir.appendingPathComponent(ext.isEmpty ? "\(base) (\(n))" : "\(base) (\(n)).\(ext)")
                n += 1
            }
            downloads[ObjectIdentifier(download)] = url
            return url
        }

        func downloadDidFinish(_ download: WKDownload) {
            guard let url = downloads.removeValue(forKey: ObjectIdentifier(download)) else { return }
            NSWorkspace.shared.activateFileViewerSelecting([url])
        }

        func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
            downloads.removeValue(forKey: ObjectIdentifier(download))
            NSLog("下载失败：\(error.localizedDescription)")
            alert(L("下载失败"), L("这个文件暂时下载不了，再试一次。"))
        }

        /// 重置前确认一次：只忘掉这台 Mac 上记住的连接，不删任何数据
        func confirmReset() {
            let a = NSAlert()
            a.messageText = L("重置这台 Mac 上的设置？")
            a.informativeText = L("会忘掉这台 Mac 记住的地址和登录，回到最开始的选择页。你的对话和数据都还在。")
            a.alertStyle = .warning
            a.addButton(withTitle: L("重置"))
            a.addButton(withTitle: L("取消"))
            let w = web?.window
            Task { @MainActor [weak self] in
                let r = await AppLock.shared.present(a, on: w)
                if r == .alertFirstButtonReturn { self?.state.resetThisMac() }
            }
        }

        private func alert(_ title: String, _ text: String) {
            let a = NSAlert()
            a.messageText = title
            a.informativeText = text
            a.alertStyle = .warning
            let w = web?.window
            Task { _ = await AppLock.shared.present(a, on: w) }  // 应用锁锁着时等解锁再弹
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            navigationFailed(navigation, error: error)
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            navigationFailed(navigation, error: error)
        }

        private func navigationFailed(_ navigation: WKNavigation?, error: Error) {
            guard let navigation, navigation === pageNav else { return }
            showError(retryHint, detail: error.localizedDescription)
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            guard let navigation, navigation === pageNav, pageWatch != nil else { return }
            // 文档结束前原生会话可能轮换。此处只补推会话，页面是否已挂载由 ready 确认。
            pushNative(force: true)
        }

        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            shownError = nil
            showError(retryHint, detail: NSError(domain: WKErrorDomain, code: WKError.Code.webContentProcessTerminated.rawValue).localizedDescription)
        }

        // MARK: 桥

        /// 口令识别在 FirstOpen.shareCode（首次分流页也用同一条正则）
        static func shareCode(in text: String?) -> String? { FirstOpen.shareCode(in: text) }

        func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) async -> (Any?, String?) {
            let body = message.body as? [String: Any] ?? [:]
            let type = (body["type"] as? String) ?? (body["action"] as? String)
            let url = message.frameInfo.request.url
            guard message.frameInfo.isMainFrame,
                  ShellTrust.allowsMessage(type, from: url, showingError: shownError != nil),
                  shownError != nil || (isCurrentDocument(url) && (loadedMode == .firstOpen) == state.showsFirstOpen)
            else { return (nil, L("未知消息")) }
            switch type {
            case "ready":
                if pageWatch != nil { pageDone() } else { pushNative(force: true) }
            case "session.retry":
                state.retryNow(user: true)
            case "session.save", "session.clear",
                 "transport.start", "transport.stop", "transport.status", "transport.rpc", "transport.cancel",
                 "transport.http.open", "transport.http.chunk", "transport.http.end", "transport.http.ack", "transport.http.cancel",
                 "transport.binary", "transport.ws.open", "transport.ws.send", "transport.ws.close",
                 "transport.auth.login", "transport.auth.device", "transport.auth.refresh", "transport.auth.join", "transport.auth.cancel",
                 "node.projects.get", "node.projects.add", "node.projects.remove":
                let r = await transport.handle(body, frame: message.frameInfo, web: web)
                return (r.0, r.1)
            case "ownmachine.ssh.status", "ownmachine.ssh.start", "ownmachine.ssh.cancel", "ownmachine.ssh.retry",
                 "ownmachine.ssh.trust_host_key", "ownmachine.ssh.engine_plan", "ownmachine.ssh.engine_install",
                 "ownmachine.ssh.engine_cancel", "ownmachine.ssh.engine_start", "ownmachine.ssh.engine_skip",
                 "ownmachine.ssh.model_test", "ownmachine.ssh.model_link", "ownmachine.ssh.finish", "ownmachine.ssh.forget_pending":
                return (await ownMachine.handle(body), nil)
            case "shell.nav":  // 侧边栏选项卡名称和顺序（显示菜单 ⌘1–9）
                if let t = body["tabs"] as? [String] { Shell.setTabs(t) }
            case "window.drag":  // 顶部 52 pt 里按在空白处（WindowChrome）：{clicks}
                WindowChrome.drag(clicks: body["clicks"] as? Int ?? 1)
            case "notify":
                break  // 原生按 Core 事件自己弹（Notifier），这里不再弹第二次
            case "permissions.get":
                return (await SystemAccess.snapshot(), nil)
            case "permissions.set":  // 权限页改档（settings-permissions 4.4）：立即生效
                guard let k = body["key"] as? String, NodeCommands.capabilities.contains(k),
                      let v = Policy(rawValue: body["value"] as? String ?? "") else { return (nil, L("未知消息")) }
                Store.setPolicy(capability: k, v)
                Permission.gate.reset(k)  // 本次运行记住的文件夹级允许 / 拒绝作废，按新档走
                SystemAccess.changed()
            case "permissions.request":
                await SystemAccess.request(body["item"] as? String ?? "")
            case "app.relaunch":
                SystemAccess.relaunch()
            case "url.open":  // 页面要用系统浏览器打开授权页等外链：只放行 http(s)，和 Windows 壳同一条消息
                guard let s = body["url"] as? String, let u = URL(string: s), !PamWebView.carriesToken(u), let sc = u.scheme?.lowercased(), ["http", "https"].contains(sc) else { return (["ok": false], nil) }
                return (["ok": NSWorkspace.shared.open(u)], nil)
            case "mcp.oauth.login":  // 远程 MCP 服务的浏览器登录：本机回环接回调、换令牌（McpOAuthLogin.swift），结果由页面交 Core 的 connectors.login_save
                guard let serverURL = body["server_url"] as? String else { return (["ok": false, "reason": "unsupported"], nil) }
                return (await McpOAuthLogin.run(serverURL: serverURL), nil)
            case "ownmachine.open":  // 兼容旧页面：原生 SwiftUI OwnMachine 界面已收口到 React（ownmachine.ssh.*）
                return (["ok": false, "error": ["code": "deprecated", "message": "ownmachine UI moved to React (ownmachine.ssh.*)"]], nil)
            case "permissions.blocked.add":  // 被屏蔽的文件夹（SP-24）：系统选文件夹面板；带 path 时直接加（撤销移除）
                return (await SystemAccess.addBlockedFolder(body["path"] as? String), nil)
            case "permissions.blocked_apps.add":  // 被屏蔽的 App：{path?} / {name}（App 名或 bundle id）→ {status: added/exists, name, path}
                let name = (body["path"] as? String) ?? (body["name"] as? String) ?? ""
                return (SystemAccess.addBlockedApp(name), nil)
            case "permissions.blocked_apps.remove":
                guard let n = (body["path"] as? String) ?? (body["name"] as? String) else { return (nil, L("未知消息")) }
                SystemAccess.removeBlockedApp(n)
            case "permissions.blocked.remove":
                guard let path = body["path"] as? String else { return (nil, L("未知消息")) }
                SystemAccess.removeBlockedFolder(path)
            case "permissions.open":
                let k = body["kind"] as? String ?? body["item"] as? String ?? ""
                if SystemAccess.itemAnchor[k] != nil { SystemAccess.open(k) }
                else if k == "notifications" { SystemAccess.openSettings("notifications") }
                else if let kind = SystemAccess.Kind(rawValue: k) { SystemAccess.openSettings(SystemAccess.anchor(kind)) }
                else { return (nil, L("未知消息")) }
            case "notify.prefs.set":
                if let pr = body["prefs"] as? [String: Any] { Store.notifyPrefs = pr.compactMapValues { $0 as? Bool } }
            case "notify.auth.request":
                return (await Notifier.shared.requestAuthNow(), nil)
            case "app_lock.get":  // 应用锁（app-lock §3.13）
                return (AppLock.shared.snapshot(), nil)
            case "app_lock.set":
                return (await AppLock.shared.set(enabled: body["enabled"] as? Bool, afterS: body["after_s"] as? Int), nil)
            case "app_lock.verify":
                return (await AppLock.shared.verify(), nil)
            case "device.verify":  // 数据控制重置、恢复前（R3-37）：不管应用锁开没开都弹系统验证
                return (await AppLock.shared.verifyDataOp(), nil)
            case "keep_awake.get":  // 设置 › 关于「保持这台电脑常开」（KeepAwake.swift）
                return (KeepAwake.shared.snapshot(), nil)
            case "keep_awake.set":
                guard let on = body["on"] as? Bool else { return (nil, L("未知消息")) }
                return (KeepAwake.shared.set(on), nil)
            case "login_item.get":  // 设置 › 设备「开机自启」（KeepAwake.swift 登录项）
                return (KeepAwake.shared.loginItemSnapshot(), nil)
            case "login_item.set":
                guard let on = body["on"] as? Bool else { return (nil, L("未知消息")) }
                return (KeepAwake.shared.setLoginItem(on), nil)
            // ---- 包内 Web 首屏（app://familiar/index.html，与 windows/src/bridge.ts 完全同构；契约 §3）----
            case "firstopen", "firstopen.show", "own_familiar":
                // 深链兑换失败后仍在未登录模式，单改原生标志不会让 Web 回到选择页。
                let wasFirstOpen = state.showsFirstOpen
                state.chooseHost()
                if wasFirstOpen { loadIfNeeded(force: true) }
            case "firstopen.entry":  // 「连接我已有的 Agent Computer」填的入口：存成自选入口并走正常登录（地址不收就当场告诉页面）
                guard let base = body["base"] as? String, let url = state.connectEntryFromWeb(base) else {
                    if let notice = state.firstOpenNotice {
                        return (["ok": false, "error": "needs_session", "message": notice.message] as [String: Any], nil)
                    }
                    return (["ok": false, "error": "bad_url"] as [String: Any], nil)
                }
                return (["ok": true, "url": url] as [String: Any], nil)
            case "firstopen.done":  // 配对 / 加入成功（会话已经 session.save 过来）：结束首启态，换到会话入口
                guard state.finishFirstOpenByWeb() else { return (["ok": false, "error": "no_session"] as [String: Any], nil) }
                return (["ok": true] as [String: Any], nil)
            case "firstopen.rotate":  // node_taken 脱困：换一个设备标识（原生独占的那一处，见 FirstOpenView.swift）
                return (["ok": true, "node_id": FirstOpenView.rotateDeviceID()] as [String: Any], nil)
            case "localcore.progress":  // 「在这台电脑上运行」的进度：页面离开再回来（或刷新）也读得到，失败原因留在首屏上
                return (localCoreStatus() as [String: Any], nil)
            case "localcore.install": do {  // 「将这台电脑设为我的 Agent Computer」：首次装运行环境要几分钟，重复点击共用同一次
                do {
                    let url = try await state.installLocalCore()
                    return (["ok": true, "url": url] as [String: Any], nil)
                } catch {
                    return (["ok": false, "error": InstallFailureText.message(for: error)] as [String: Any], nil)
                }
            }
            case "reset":  // 连接失败页「重置这台 Mac 上的设置」：确认后忘掉入口和会话，回分流页（AppState.resetThisMac）
                confirmReset()
            case "reload":  // 错误面板「重试」
                loadIfNeeded(force: true)
            case "copy_log":  // 错误面板「复制日志」：复制最近的加载记录
                copyErrorLog()
            case "file.open":  // 预览页 ⋯：用其他应用打开 / 快速查看 / 分享（media-file-render MFR-04，FileOpen.swift）
                return (await FileOpen.shared.handle(body, frame: message.frameInfo, web: web), nil)
            case "file.reveal":  // 文件卡上“已存到“下载” · 在 Finder 中显示”（media-file-packages MF-13）
                return (FileOpen.shared.reveal(body, frame: message.frameInfo), nil)
            case "file.drag":  // 文件卡拖到 Finder / 桌面（MF-13，NSFilePromiseProvider）
                return (FileOpen.shared.beginDrag(body, frame: message.frameInfo, web: web), nil)
            case "file.evict":  // 删消息 / 会话连带删掉的附件（files.deleted）：缓存副本一起删
                return (FileOpen.shared.evict(body, frame: message.frameInfo), nil)
            case "clipboard.share_code":  // 共享算力链接（web lib/shareCode.ts）：只回剪贴板里匹配到的 FAMILIAR- 口令，不把剪贴板原文交给页面
                let clip = NSPasteboard.general.string(forType: .string)  // 另回口令后面 &from= 的分享人署名（只有昵称），仍不给原文
                // 判据同首屏 / 启动读剪贴板：已处理清单里的码不再交给页面。用户点过「不用这条算力」也记在这份清单里，
                // 否则剪贴板留着同一条，装好的页面（main.tsx 的 readClipboardCode）会再弹一次「接受算力分享」
                var share: [String: Any] = ["code": NSNull(), "from": NSNull()]
                if let code = FirstOpen.pendingCode(fromClipboard: clip, handled: Store.handledShareCodes) {
                    share["code"] = code
                    share["from"] = FirstOpen.sharer(in: clip) ?? NSNull()
                }
                return (share, nil)
            case "update.get":
                return (update ?? NSNull(), nil)
            case "update.install":
                Updater.shared.install()
            case "app.get":
                return (Self.appInfo, nil)
            case "update.check":
                await Updater.shared.check(retry: true)
                return (Updater.shared.statusDict, nil)
            case "desktop.status":
                do { return (try await state.desktopStatus(), nil) }
                catch { return (nil, L("无法获取桌面状态，请重试。")) }
            case "desktop.configure":
                guard let mode = body["mode"] as? String else { return (nil, L("未知消息")) }
                do { return (try await state.configureDesktop(mode: mode), nil) }
                catch { return (nil, L("无法更改桌面设置，请重试。")) }
            case "dictation.status":  // 语音输入（Dictation.swift）：本机能不能识别、为什么不能；不弹权限框
                return (Dictation.shared.status(lang: body["lang"] as? String), nil)
            case "dictation.start":  // 第一次会弹麦克风 / 语音识别系统框；{session} 或 {error}
                return (await Dictation.shared.start(lang: body["lang"] as? String), nil)
            case "dictation.stop":
                Dictation.shared.stop()
            case "dictation.cancel":
                Dictation.shared.cancel()
            case "dev.get":  // 设置 → 关于 → 开发者选项（settings-structure §8.2）：只读，原生设置窗口已去掉
                return ([
                    "local_cmd": Store.localCommand, "local_url": Store.localURL, "launchd": LocalCore.label,
                    "log": LocalCore.logURL.path, "web_override": Store.webOverride, "web_override_down": !Store.webOverride.isEmpty, "node_id": Store.nodeID,
                    "roster": Store.roster.map { ["core_id": $0.core_id, "url": $0.url, "priority": $0.priority] as [String: Any] },
                ] as [String: Any], nil)
            case "vault.list":  // 凭据 Vault：列出摘要，不含密码（own-machine §vault）
                let items = CredentialVault.shared.list().map { s -> [String: Any] in
                    var d: [String: Any] = ["id": s.id, "host": s.host, "port": s.port, "username": s.username, "authKind": s.authKind, "updatedAt": s.updatedAt]
                    if let lbl = s.label { d["label"] = lbl }
                    if let pkp = s.privateKeyPath { d["privateKeyPath"] = pkp }
                    return d
                }
                return (["items": items] as [String: Any], nil)
            case "vault.save":  // 凭据 Vault：保存（密码只写 Keychain，不回显）
                guard let host = body["host"] as? String, !host.isEmpty,
                      let port = body["port"] as? Int,
                      let username = body["username"] as? String, !username.isEmpty,
                      let authKind = body["authKind"] as? String,
                      authKind == "password" || authKind == "privateKey"
                else { return (["ok": false, "reason": "invalid_input"] as [String: Any], nil) }
                let cred = ServerCredential.make(host: host, port: port, username: username, password: body["password"] as? String,
                    privateKeyPath: authKind == "privateKey" ? body["privateKeyPath"] as? String ?? "" : nil, label: body["label"] as? String)
                let credId = cred.id
                do {
                    try CredentialVault.shared.save(cred)
                    return (["ok": true, "id": credId] as [String: Any], nil)
                } catch {
                    return (["ok": false, "reason": L("无法保存服务器登录信息。")] as [String: Any], nil)
                }
            case "vault.delete":  // 凭据 Vault：删除（同时从 Keychain 移除）
                guard let vid = body["id"] as? String, !vid.isEmpty else { return (nil, L("未知消息")) }
                do {
                    try CredentialVault.shared.delete(id: vid)
                    return (["ok": true] as [String: Any], nil)
                } catch {
                    return (["ok": false, "reason": L("无法删除服务器登录信息。")] as [String: Any], nil)
                }
            case "entry.custom.set":  // 换主机只走 session.save，这里只允许当前主机的路线或明确清除。
                guard let raw = body["entry"] else { return (["ok": false], nil) }
                if raw is NSNull { return (["ok": state.setCustomEntry(nil)], nil) }
                guard let entry = Store.CustomEntry.verified(raw, host: Store.boundHost, pub: Store.corePub) else { return (["ok": false], nil) }
                return (["ok": state.setCustomEntry(entry)], nil)
            case "tab_order.set":  // 侧栏选项卡顺序：{order: [页面 key] | null}（null = 恢复默认）；只收短字符串，最多 32 项
                if let o = body["order"] as? [Any] {
                    let keys = o.compactMap { $0 as? String }.filter { !$0.isEmpty && $0.count <= 40 }
                    guard keys.count == o.count, keys.count <= 32 else { return (nil, L("未知消息")) }
                    Store.tabOrder = keys
                } else { Store.tabOrder = nil }
            case "share.pending.get":  // 乙来源（2.4）：首次打开时记下的口令，Core 就绪后页面拿去自动兑换；{code} | {code: null}
                return (["code": Store.pendingShareCode ?? NSNull()] as [String: Any], nil)
            case "share.pending.set":  // 页面把口令交回壳暂存（同 Windows bridge.ts）：以前 Mac 不认，回「未知消息」，口令丢了（r2 S25-F2）
                guard let code = FirstOpen.shareCode(in: body["code"] as? String) else { return (nil, L("未知消息")) }
                Store.pendingShareCode = code
                Store.handledShareCodes = FirstOpen.handledCodes(Store.handledShareCodes, removing: code)
                // 页面把这条口令交回来 = 用户又用了一次（重新粘贴 / 重新分享打开）：先前的「不用这条算力」作废
                Store.rejectedShareCodes = FirstOpen.handledCodes(Store.rejectedShareCodes, removing: code)
                return (["ok": true] as [String: Any], nil)
            case "share.pending.clear":  // 页面已接手暂存口令：清掉壳这份；带 handled（口令）= 确认框已显示 / Core 已有这个口令，记进已处理清单，启动读剪贴板时不再认它
                Store.pendingShareCode = nil
                Store.handledShareCodes = FirstOpen.handledCodes(Store.handledShareCodes, adding: body["handled"] as? String)
                return (["ok": true] as [String: Any], nil)
            case "dev.web_override.clear":  // 只负责清理旧设置，页面入口恒为包内资源。
                Store.webOverride = ""
            default:
                return (nil, L("未知消息"))
            }
            return (true, nil)
        }
    }
}

/// 错误面板里把原生错误原文原样放进去：只转义 HTML 里那几个字符，不做任何二次解释
private extension String {
    var htmlEscaped: String {
        replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }
}
