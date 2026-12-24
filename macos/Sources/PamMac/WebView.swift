// WKWebView 加载当前核心的 GET /（web 前端，CONTRACT「地址」）。照 Muse：原生壳 + 内嵌 React。
// 包内首屏（P14 / P7）：首启 / 重新加入 / 被移除时，WebView 加载 `app://familiar/index.html` —— 由 AppSchemeHandler 从
// Bundle.main/Resources/Core/web 供源，页面就是三端共用的 web/src/components/FirstOpen.tsx（P1 定稿文案、3 步本机安装、粘贴加入链接）。
// 与 Electron（windows/src/main.ts 的 protocol.handle('app')、windows/src/bridge.ts）完全同构；原生不再有第二套首屏。
// 桥按 web/src/lib/bridge.ts：页面加载前注入 window.__PAM_NATIVE__ = {session, node_id, platform, firstOpen, capabilities…}；令牌变化后调 window.pamNative.setSession(s)。
// 页面 → 原生 postMessage({type}): ready（回 setSession）、session.save（web 自己刷新/自动登录后，原生跟着换刷新令牌）、
// notify（不再弹：通知只由原生按 Core 事件弹，避免重复；仍回 true 兼容旧页面）、permissions.get（系统授权状态）、
// permissions.open {kind}（打开系统设置对应面板，kind = screen/automation/files/accessibility/notifications）。
// 首屏那几条（契约 §3，与 windows/src/bridge.ts 同构）：localcore.install / localcore.progress（在这台电脑上装 Familiar、进度）、
// firstopen.done（配对完成，换到会话入口）、firstopen.entry（填自选入口）、firstopen.rotate（node_taken 换个设备标识）、
// share.pending.set / get / clear（算力口令跨 origin 的唯一通道）、share.check、clipboard.share_code。
// 权限页（settings-permissions 4.15）：permissions.get 另带 actions/system/needs_restart；permissions.set {key,value}、permissions.request {item}、
// permissions.open {item: screen_recording/full_disk_access/accessibility/automation/notifications}、app.relaunch；状态变了原生调 pamNative.setPermissions(obj)。
// 被屏蔽的 App：permissions.get 带 blocked_apps [名字]；permissions.blocked_apps.add {name} / .remove {name}。
// 被屏蔽的文件夹（SP-24）：permissions.get 带 blocked_folders [{path,name}]；permissions.blocked.add {path?}（不带 path 弹选文件夹面板）→ {status: added/exists/covered/cancelled, name}、permissions.blocked.remove {path}。
// OTA：Updater 把新版下载并校验好后，__PAM_NATIVE__.update / pamNative.setUpdate({version,build}) 推给页面，侧边栏显示小标记；
// 页面 update.get 取当前值、update.install 触发替换重启。
// 设置 → 关于：__PAM_NATIVE__.app / app.get = {version, build}（Info.plist）；update_status / pamNative.setUpdateStatus / update.check = {state, version, reason}
// （state 多一个 off：Core 说这个安装没有更新服务 —— 自编译 / open 档、或更新检查被关了，关于页照它说「不提供自动更新」，不当检查失败）。
// 开发者选项：dev.get = {local_cmd, local_url, launchd, log, web_override, web_override_down, node_id, roster}；dev.web_override.clear 清掉前端地址覆盖并重新加载。
// 前端加载：首启 / 重新加入 / 被移除 → 包内首屏；其余候选 = 前端地址覆盖 → 当前核心 → 名册里其他云端入口（含 https 公网入口，不含中继）；
// 只有中继可用（局域网不通、没有公网域名、名册只剩中继）且已有会话、包内前端在时，回落到包内前端 app://familiar/index.html（firstOpen=false，带中继 base 的会话）。
// 10 s 没加载完 / 失败 / HTTP ≥400 就换下一个，加载期间盖一层「正在连接…」（Views.swift LoadingCover），不留空白窗口；都试完 5 s 再来一轮；
// 本轮 15 s / 连续 3 次失败后遮罩自己说「暂时打不开」（PageState.swift），兜底页已退役。连核心和加载页面算同一轮，换阶段不重新计时。
// 点「立即重试」/ 恢复联网：本轮复位、重新计 15 s，立刻盖上「正在连接…」遮罩。覆盖地址连不上时本次运行不再用它。
// 页面加载好之后原生换了入口（局域网 ↔ 公网）：不跟着重载，页面自己的 WebSocket 重新选路；页面所在入口不通了 / 换进换出本地核才换（holdPage），换时带上 hash 路由。
// 错误面板（诚实、极简）：只有 WKWebView 内容进程崩了 / 包内前端资源缺失 / 包内首屏真加载不出来时才出现 —— 错误原文 + 「复制日志」+「重试」。
// 设置 → 通知：注入本机通知偏好，页面发 notify.prefs.set {prefs}、notify.auth.request（打开「允许通知」时申请，回 granted/denied/not_determined）；授权状态和「去开启」沿用 permissions.get / permissions.open{kind:notifications}。
// 系统验证：capabilities 含 "device_verify" 时 web 数据控制在重置、恢复前调 device.verify → {ok}（AppLock.verifyDataOp）。
// 应用锁（app-lock §3.13）：__PAM_NATIVE__.capabilities 含 "app_lock" 时 web 设置里才显示「应用锁」行；app_lock.get / app_lock.set / app_lock.verify 见 AppLock.swift。
// 下载（文件卡点下载：<a download> 或 Content-Disposition: attachment）走 WKDownloadDelegate：存到 ~/Downloads（重名加 (1)…），完成后在 Finder 里选中。
// file.open {mode: open|quicklook|share|save|reveal, url, name, key, anchor?} → {ok, path?} / {ok:false, reason}：文件卡、附件、压缩包成员、预览页的打开 / 快速查看 / 分享 /
// 存到“下载” / 在 Finder 中显示（带进度 pamNative.fileEvent），file.reveal {path}，file.evict {ids}（删掉的附件清缓存），见 FileOpen.swift。页面有桥时下载都走这条，不再弹下载失败窗口；WKDownload 只剩页内其他下载链接。
import Combine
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
        URLComponents(url: u, resolvingAgainstBaseURL: false)?.queryItems?.contains { $0.name == "access_token" } ?? false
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

struct CoreWebView: NSViewRepresentable {
    @ObservedObject var state: AppState
    @ObservedObject var ota = Updater.shared  // ready 变了 → updateNSView → pushUpdate

    func makeCoordinator() -> Coordinator { Coordinator(state) }

    func makeNSView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        // 包内前端（app://familiar/*，P14/P7）：与 Electron 的 protocol.handle('app') 同构，只在 Bundle 里的 Core/web 里取文件
        cfg.setURLSchemeHandler(AppSchemeHandler(), forURLScheme: AppSchemeHandler.scheme)
        cfg.userContentController.addScriptMessageHandler(context.coordinator, contentWorld: .page, name: "pam")
        cfg.userContentController.addUserScript(WKUserScript(
            source: context.coordinator.nativeScript(), injectionTime: .atDocumentStart, forMainFrameOnly: true))
        // 包内首屏那份壳身份单独注入（只认 app:// 来源）：web 的 isShellFirstOpen 靠 __PAM_NATIVE__.firstOpen 判「这是壳的分流页」
        cfg.userContentController.addUserScript(WKUserScript(
            source: context.coordinator.bundledNativeScript(), injectionTime: .atDocumentStart, forMainFrameOnly: true))
        cfg.userContentController.addUserScript(WKUserScript(source: Shell.pageScript, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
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
        /// 包内首屏 / 纯中继会话回落页（与 Electron 的 FIRST_OPEN_URL 同一地址，契约 §3）
        static let firstOpenURL = FrontEntries.bundledEntry
        static let firstOpenEntry = URL(string: FrontEntries.bundledEntry)!
        private var loadedBase: String?
        /// 这一轮没加载出来的前端地址（超时 / 失败）；重试或全部试完时清空（覆盖地址连不上时继续跳过）
        private var skipped: Set<String> = []
        private var overrideDown = false        // 前端地址覆盖连不上，已忽略（开发者选项里显示）
        /// 覆盖地址能不能用（不是 Core = dev server）：nil = 还没核对，见 checkOverride
        private var overrideSame: Bool?
        private var overrideCheck: Task<Void, Never>?
        private var pageBase: String?           // 页面实际来自的名册入口；注入给 web 的 session.base 跟它走（覆盖地址时为 nil，用 activeURL）
        private var loadedFirstOpen = false     // 当前包内页是按 firstOpen=true（未登录分流页）还是 false（纯中继回落会话页）加载的
        private var pageNav: WKNavigation?
        private var pageWatch: Task<Void, Never>?
        private var pageShown = false            // 页面已加载好，见 holdPage
        private var settleTask: Task<Void, Never>?
        private var settleFor: String?           // holdPage 正在等的新入口
        static let pageTimeoutS: UInt64 = 10
        static let retryNote = Notification.Name("pam.retryWeb")
        static let exitNote = Notification.Name("pam.exitWeb")  // 加载遮罩上的出口：object = "firstopen" | "reset"
        private var lastPushed = ""
        private var lastUpdate = 0
        private var downloads: [ObjectIdentifier: URL] = [:]  // 进行中的下载 → 目标文件
        private var subs: Set<AnyCancellable> = []
        private var pageLoading = false          // pageNav 在路上（自动重试不盖遮罩）
        private var tickTask: Task<Void, Never>?  // 本轮 15 s 到点
        private var retryTask: Task<Void, Never>? // 候选都试完后 5 s 再来一轮（OE-09，§8.5「正在重试」）
        /// 诚实的错误面板（只在 WKWebView 自己崩了 / 包内前端资源缺失时出现，P14）：记正在显示的那份文案，同样内容不重载
        private var shownError: String?
        private var errorNav: WKNavigation?
        /// 原生这一路真的收到的错误（错误面板「复制日志」原样带走，不做二次解释）
        private var errorLog: [String] = []
        private var pageLoadedOnce = false        // 本次运行加载过页面：之后不再先用缓存的入口页（ColdStart.pageRequest）
        private var pageFromCache = false         // 这一页先用了缓存的入口页，出来后核对是不是旧构建
        private var routeWatch: NSKeyValueObservation?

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
            SystemAccess.observe()
            // 原生「重新连接」成功（settings-devices §7.4）：带新会话重新加载页面
            NotificationCenter.default.addObserver(forName: AppState.reloadWebNote, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.loadIfNeeded(force: true) }
            }
            // 加载遮罩上的「重试」：从第一个候选重新来
            NotificationCenter.default.addObserver(forName: Self.retryNote, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.retryNow() }
            }
            NotificationCenter.default.addObserver(forName: Self.exitNote, object: nil, queue: .main) { [weak self] n in
                Task { @MainActor in
                    if (n.object as? String) == "reset" { self?.confirmReset() } else { self?.state.returnToFirstOpen(force: true) }
                }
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
            // 联网状态变了：整页状态换文案；恢复联网时兜底页立刻再试一次（不等 5 s）
            ShellModel.shared.$online.removeDuplicates().dropFirst().sink { [weak self] on in
                Task { @MainActor in self?.onlineChanged(on) }
            }.store(in: &subs)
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
        }

        var webOverride: String { Store.webOverride.trimmingCharacters(in: .whitespaces) }

        /// 这一屏是不是壳自己的包内分流页（首启 / 重新加入 / 被移除）：这三种态统一加载 `app://familiar/index.html`，
        /// 与 Windows / Linux 复用同一份 web FirstOpen.tsx（P14/P7），不再画原生兜底页。
        static func wantsBundledFirstOpen(_ s: AppState) -> Bool { s.showsFirstOpen }

        /// 前端地址候选，按顺序试：前端地址覆盖 → 当前核心 → 名册里其他 https 公网入口（FrontEntries，EntryHealth.swift）。
        /// 中继地址（/h/<id>）只走 Noise WS、不托管页面，不算；连在本地核时只用本地核（令牌是本地核发的）。
        /// 会话（令牌 + 已连上的核心地址）齐了才有候选：否则 web 层 800 ms 等不到会话就显示自己的登录页，之后 setSession 也不再重渲染。
        /// 首启 / 重新加入 / 被移除没有会话也不需要有：候选就是包内首屏那一页。
        /// 只有中继可用（candidates 为空）且已有会话、包内前端在时，回落到包内前端（firstOpen=false，页面带完整会话、base 走中继）。
        var frontCandidates: [String] {
            let hasSession = state.webSession() != nil
            let a = state.activeURL ?? ""
            let onLocal = !a.isEmpty && (RosterEntry.isLoopback(a) || a == Store.localURL)
            let rest = Store.roster.filter { !$0.isLocal }.map(\.url)
            return FrontEntries.pageCandidates(active: a, roster: rest, onLocal: onLocal, hasSession: hasSession,
                                               firstOpen: Self.wantsBundledFirstOpen(state), bundledReady: AppSchemeHandler.isReady,
                                               overrideURL: webOverride)
        }

        static func isRelay(_ u: String) -> Bool { FrontEntries.isRelay(u) }

        var frontURL: String? { frontCandidates.first { !skipped.contains($0) } }

        /// 注入给页面的会话：页面换到别的入口加载时，base 改成那个入口（页面同源连 Core，同 web 在浏览器里）
        func pageSession() -> [String: Any]? {
            guard var s = state.webSession() else { return nil }
            if let b = pageBase { s["base"] = b }
            return s
        }

        func sessionJSON() -> String {
            guard let s = pageSession(), let d = try? JSONSerialization.data(withJSONObject: s) else { return "null" }
            return String(decoding: d, as: UTF8.self)
        }

        /// firstOpen：这一页是壳自己的包内分流页（app://familiar/index.html，与 Electron 的 nativeInit.firstOpen 同义）；
        /// 纯中继回落也加载同一个地址，但已有会话、firstOpen=false，页面按普通已登录会话页启动（session.base = activeURL 即中继）。
        /// capabilities 里的 local_core：这台 Mac 能装本机核（桥 localcore.install），web 的 FirstOpen 据此出「将这台电脑设为我的 Agent Computer」
        func nativeJSON() -> String { "{\"platform\":\"macos\",\"group\":\(Self.groupJSON),\"node_id\":\"\(Store.nodeID)\",\"display_name\":\(jsonString(Store.displayName)),\"session\":\(sessionJSON()),\"firstOpen\":\(Self.wantsBundledFirstOpen(state) ? "true" : "false"),\"update\":\(updateJSON()),\"app\":\(json(Self.appInfo)),\"update_status\":\(json(Updater.shared.statusDict)),\"notify_prefs\":\(json(Store.notifyPrefs)),\"capabilities\":[\"app_lock\",\"device_verify\",\"dictation\",\"mic\",\"own_machine_ssh\",\"own_familiar\",\"keep_awake\",\"login_item\",\"mcp_oauth\",\"local_core\",\"share_platforms\"],\"app_lock_on\":\(AppLock.shared.configured),\"back_on_cloud\":\(Int(state.backOnCloudAt)),\"custom_entry\":\(customEntryJSON()),\"tab_order\":\(Store.tabOrder.map { json($0) } ?? "null"),\"account_name\":\(jsonString(NSFullUserName())),\"pending_share_code\":\(Store.pendingShareCode.map(jsonString) ?? "null")}" }
        /// 页面加载前的注入脚本：__PAM_NATIVE__（含令牌）只赋给当前入口来源的页面（ShellTrust.nativeAssignment）
        func nativeScript() -> String { ShellTrust.nativeAssignment(json: nativeJSON(), base: loadedBase) + Shell.attentionDefault }

        /// 包内页（app://familiar）那份 __PAM_NATIVE__：未登录首屏注入壳身份（firstOpen=true，无会话）；
        /// 纯中继回落页带完整会话（firstOpen=false，session.base = 中继）。只认 app:// 这一个来源，http(s) 页面拿不到
        /// （入口页那份照旧由 nativeScript 按来源判）
        func bundledNativeScript() -> String {
            let json = nativeJSON()
            return "if (location.protocol === \"app:\" && location.host === \"familiar\") { window.__PAM_NATIVE__ = \(json); }"
        }

        /// 往页面推消息只走这里：当前页面既不是入口也不是兜底页时不推（ShellTrust）
        func push(_ js: String) {
            guard let web, ShellTrust.trusted(web.url, base: loadedBase) else { return }
            web.evaluateJavaScript(js)
        }

        /// 自选入口（Store.customEntry），没有是 null；web lib/bridge.ts customEntry() 读
        func customEntryJSON() -> String {
            guard let c = Store.customEntry, let d = try? JSONEncoder().encode(c) else { return "null" }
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

        func loadIfNeeded(force: Bool, visible: Bool = false) {
            guard let web else { return }
            let cands = frontCandidates
            let target = cands.first { !skipped.contains($0) }
            guard let target else {
                // 包内首屏（首启 / 重新加入 / 被移除）已经在屏幕上，等 AppState 状态变了再重载
                if Self.wantsBundledFirstOpen(state) { return }
                // 错误面板正在显示（例如包内前端资源缺失 / 加载失败）：不要盖成加载遮罩，也不要清 skipped 循环重试
                if shownError != nil { return }
                let hasSession = state.webSession() != nil
                if !hasSession {
                    // 还没拿到会话：先看 AppState 是否在跑有限连接动作（本机核在拉起 / 刷新令牌中 / 令牌或本机核还在）。
                    // 给它一轮有 beginAttempt 的有限遮罩；没有刷新令牌且本机核也被清掉（例如外部删了 ~/.pam-solo 与 plist）
                    // 就不空转，直接让 AppState 切回包内首屏（firstRun / reverify），立即渲染 FirstOpen。
                    if state.hasFiniteConnectionInFlight {
                        if !force, ShellModel.shared.loading, ShellModel.shared.attempt.startedAt != nil { return }
                        pageWatch?.cancel(); pageNav = nil; pageLoading = false
                        beginAttempt(.pageLoad)
                        ShellModel.shared.loading = true
                        scheduleRetry()
                        return
                    }
                    if state.fallbackToBundledFirstOpenForMissingSession() {
                        pageWatch?.cancel(); pageNav = nil; pageLoading = false
                        ShellModel.shared.loading = false
                        return
                    }
                }
                pageWatch?.cancel(); pageNav = nil; pageLoading = false
                if cands.isEmpty {
                    // 真没有任何候选：绝不把 loading 置 true 却不 beginAttempt（那会永久停在黄小鸡）
                    endAttempt()
                    ShellModel.shared.loading = false
                    if state.fallbackToBundledFirstOpenForMissingSession() {
                        pageWatch?.cancel(); pageNav = nil; pageLoading = false
                        ShellModel.shared.loading = false
                        return
                    }
                    scheduleRetry()
                    return
                }
                // 候选都试过了：有可回落的包内前端时候选末尾就是 app://（失败已在 fallThrough 里进诚实错误面板）；
                // 包内前端不在就如实报缺网页资源，不再把 skipped 清零反复重试死 https 入口
                if !cands.contains(Self.firstOpenURL) {
                    endAttempt()
                    showError(L("安装包里没有网页资源（web 目录），这一屏打不开。"))
                    return
                }
                endAttempt()
                ShellModel.shared.loading = false
                return
            }
            // 包内页同一个地址有 firstOpen=true（未登录分流页）和 false（纯中继回落会话页）两种注入：
            // 模式变了必须重新加载文档，不能因为 target == loadedBase 就跳过（首屏配对完成 / 需要重新加入都是同一个 URL）。
            let targetFirstOpen = Self.wantsBundledFirstOpen(state)
            if !force && target == loadedBase, !(target == Self.firstOpenURL && loadedFirstOpen != targetFirstOpen) {
                settleTask?.cancel(); settleFor = nil; return
            }
            // 包内页在首屏 ↔ 会话、纯中继回落页 → 局域网 / 公网入口之间不走 holdPage：
            // 首屏要换到会话入口；回落页现在就是会话页，回家后要直接换到局域网入口（带上 hash 路由）
            if !force, pageShown, !pageLoading, let lb = loadedBase, lb != Self.firstOpenURL, target != Self.firstOpenURL,
               lb != webOverride, target != webOverride {
                holdPage(loaded: lb, target: target)
                return
            }
            // 包内页不走「前端地址覆盖」（那是给 Vite dev server 的）
            let bundled = target == Self.firstOpenURL
            if !bundled, target == webOverride, overrideSame != true {
                if overrideSame == nil, overrideCheck == nil { checkOverride() }
                if overrideSame == nil { return }  // 核对完再加载（最多两次 health，3–8 s）
            }
            settleTask?.cancel(); settleFor = nil
            let route = web.url
            loadedBase = target
            loadedFirstOpen = targetFirstOpen
            pageWatch?.cancel(); pageNav = nil; pageLoading = false; pageShown = false
            // 包内页没有名册入口：pageBase 留 nil，session.base 走 activeURL（首屏没有会话；纯中继回落页就是中继地址）
            pageBase = bundled ? nil : (target == webOverride ? nil : String(target.dropLast()))
            // 重新注入最新的 __PAM_NATIVE__
            let ucc = web.configuration.userContentController
            ucc.removeAllUserScripts()
            ucc.addUserScript(WKUserScript(source: nativeScript(), injectionTime: .atDocumentStart, forMainFrameOnly: true))
            ucc.addUserScript(WKUserScript(source: bundledNativeScript(), injectionTime: .atDocumentStart, forMainFrameOnly: true))
            ucc.addUserScript(WKUserScript(source: Shell.pageScript, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
            Shell.reset(web)
            Dictation.shared.cancel()  // 换页 / 重载：上一页的录音作废
            // 包内前端不在（开发态裸可执行文件 / 打包漏了 Core/web）：只给诚实的错误面板，不假装首屏
            if bundled, !AppSchemeHandler.isReady {
                endAttempt()
                showError(L("安装包里没有网页资源（web 目录），这一屏打不开。"))
                return
            }
            guard let url = bundled ? Self.firstOpenEntry
                : (URL(string: FrontEntries.carryRoute(from: route, to: target)) ?? URL(string: target)) else { fallThrough(target); return }
            beginAttempt(.pageLoad)
            ShellModel.shared.loading = true
            pageLoading = true
            if errorNav != nil { errorNav = nil; shownError = nil }  // 要加载真页面了：错误面板让位
            // 本次运行第一次加载入口页：回到上次打开的会话（ColdStart.resumeScript，页面自己带了路由就不动）；
            // 包内首屏（未登录分流页）没有路由不注入，纯中继回落的包内会话页（firstOpen=false）照常恢复
            if (!bundled || !targetFirstOpen), !pageLoadedOnce, let js = ColdStart.resumeScript(ColdStart.lastChat) {
                ucc.addUserScript(WKUserScript(source: js, injectionTime: .atDocumentStart, forMainFrameOnly: true))
            }
            pageFromCache = !bundled && !pageLoadedOnce && target != webOverride
            pageLoadedOnce = true
            pageNav = web.load(bundled ? URLRequest(url: url) : ColdStart.pageRequest(url, firstLoad: pageFromCache))
            pageWatch = Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: Self.pageTimeoutS * 1_000_000_000)
                guard !Task.isCancelled, let self, self.loadedBase == target, self.pageLoading else { return }
                NSLog("前端 \(target) \(Self.pageTimeoutS) s 没加载完，换下一个入口")
                self.fallThrough(target)
            }
        }

        static func isLocalPage(_ u: String) -> Bool {
            let b = u.hasSuffix("/") ? String(u.dropLast()) : u
            return RosterEntry.isLoopback(b) || b == Store.localURL
        }

        /// 页面已加载好、原生连接换了入口（FrontEntries.shouldMovePage）：同一台云端 Core 先等 15 s 稳定，页面所在入口还通就留着，
        /// 之后每 30 s 再看它还通不通；换进 / 换出本地核立刻换。真要换时 loadIfNeeded(force:) 带上 hash 路由
        private func holdPage(loaded lb: String, target t: String) {
            guard settleFor != t else { return }
            settleFor = t
            settleTask?.cancel()
            let local = Self.isLocalPage(lb) || Self.isLocalPage(t)
            settleTask = Task { @MainActor [weak self] in
                if !local { try? await Task.sleep(nanoseconds: UInt64(FrontEntries.settleSeconds * 1_000_000_000)) }
                while !Task.isCancelled {
                    guard let me = self, me.pageShown, me.loadedBase == lb, let cur = me.frontURL, cur != lb else { self?.settleFor = nil; return }
                    let alive = local ? true : await CoreHTTP.healthy(String(lb.dropLast()))
                    guard !Task.isCancelled, let me = self, me.loadedBase == lb, me.pageShown else { return }
                    if FrontEntries.shouldMovePage(loadedLocal: Self.isLocalPage(lb), targetLocal: Self.isLocalPage(cur), loadedAlive: alive) {
                        NSLog("页面换入口：\(lb) → \(cur)（保留路由）")
                        me.settleFor = nil
                        me.loadIfNeeded(force: true)
                        return
                    }
                    NSLog("原生连接换到 \(cur)，页面所在入口 \(lb) 还通，不重载")
                    try? await Task.sleep(nanoseconds: 30_000_000_000)
                }
            }
        }

        /// 开始 / 继续一轮连接（ConnectAttempt）：已在一轮里就沿用（连核心 → 加载页面、5 s 自动重试都不重新计时，失败态保持）
        private func beginAttempt(_ flow: PageStateContent.Flow) {
            if ShellModel.shared.attempt.begin(at: Date()) { scheduleTick() }
        }

        private func endAttempt() {
            tickTask?.cancel(); retryTask?.cancel()
            if ShellModel.shared.attempt != ConnectAttempt() { ShellModel.shared.attempt.succeed() }
        }

        private func scheduleTick() {
            tickTask?.cancel()
            // 两个检查点：3 s（这时已连续失败 3 次就升级，「正在连接…」至少显示 3 s）、15 s（还没成功就升级）
            tickTask = Task { @MainActor [weak self] in
                var slept: TimeInterval = 0
                for at in [ConnectAttempt.minBusy, ConnectAttempt.timeout] {
                    try? await Task.sleep(nanoseconds: UInt64((at - slept) * 1_000_000_000))
                    slept = at
                    guard !Task.isCancelled else { return }
                    ShellModel.shared.attempt.tick(at: Date())  // 遮罩（LoadingCover）直接读这份 attempt，不再另画兜底页
                    if ShellModel.shared.attempt.stuck { return }
                }
            }
        }

        private func scheduleRetry() {
            retryTask?.cancel()
            retryTask = Task { @MainActor [weak self] in
                try? await Task.sleep(nanoseconds: 5_000_000_000)
                guard !Task.isCancelled, let self, !self.pageLoading else { return }
                self.loadIfNeeded(force: true)
            }
        }

        /// 「立即重试」（加载遮罩上的按钮）：回到「正在连接…」，重新计 15 s，从第一个候选来；没有候选时让 AppState 立刻重连。
        /// 点了马上盖遮罩（不等 300 ms 宽限，RootView），不再画兜底页 —— 连接中 / 暂时连不上只有遮罩这一处
        func retryNow() {
            skipped.removeAll(); overrideDown = false; overrideSame = nil
            retryTask?.cancel()
            ShellModel.shared.attempt.retry(at: Date())
            scheduleTick()
            if frontCandidates.isEmpty { state.retryNow(user: true); return }
            ShellModel.shared.coverNow = true
            loadIfNeeded(force: true, visible: true)
        }

        /// 断网 / 恢复联网：遮罩自己读 online（LoadingCover 与 PageState 同一套文案）；恢复联网算新的一轮，立刻再试（不等 5 s）
        private func onlineChanged(_ on: Bool) {
            guard on, ShellModel.shared.loading else { return }
            retryNow()
        }

        /// 包内首屏开着时点了一条加入链接：只换 hash（`app://familiar/index.html#<原链接 # 后面那段>`），文档不重载，
        /// 交给页面自己的 #join= 兑换（同 Windows entry.joinLoadUrl；令牌不留在原生这一侧，也不进日志）。
        /// 纯中继回落也会加载同一个 app://familiar/index.html，但那是已登录会话页（firstOpen=false），不能当首屏换 hash。
        func openJoinLinkInPage() {
            guard let web, let link = state.firstOpenJoinLink else { return }
            state.firstOpenJoinLink = nil
            guard Self.wantsBundledFirstOpen(state) else { return }
            guard let h = link.firstIndex(of: "#") else { return }
            let payload = String(link[link.index(after: h)...])
            guard !payload.isEmpty, var c = URLComponents(string: Self.firstOpenURL) else { return }
            c.fragment = payload
            guard let u = c.url, treatingAsBundledPage() else { return }
            pageNav = web.load(URLRequest(url: u))
        }

        /// 现在这一屏是不是未登录的包内首屏（app://familiar，firstOpen=true）：加入链接的 hash 兑换只在这一页做
        private func treatingAsBundledPage() -> Bool {
            guard Self.wantsBundledFirstOpen(state), let web else { return false }
            return ShellTrust.isBundledPage(web.url) || loadedBase == Self.firstOpenURL
        }

        // MARK: 包内首屏的本机核（localcore.*）

        /// 桥 localcore.progress 的回包（同 windows/src/bridge.ts 的形状：{installing, progress, interrupted}）：
        /// 页面每秒读一次，装的时候按钮置灰、失败原因留在首屏上；interrupted 在 Mac 恒 false（本机核由 launchd 管，没有半个安装）
        func localCoreStatus() -> [String: Any] {
            ["installing": state.localCoreInstalling, "progress": state.localCoreProgress ?? NSNull(),
             "interrupted": false, "installed": SoloCore.installed]
        }

        /// 覆盖地址只给 Vite dev server 用：首页带 /@vite/client 才用它，否则（Core 托管的构建页、多半是名册里的公网入口，或者取不到）跳过、加载当前核心。
        /// 不能看 /v1/health：dev server 也把 /v1 代理到 Core。用 Core 当覆盖两头坏：落到别的主时停在旧网页（11-05 主聊天还有「推荐灵感」）；
        /// 同一台时页面走公网隧道 + https 混合内容，局域网核心明明在，重开后 15–55 s 一直亮「暂时连不上」（11-05 冒烟 444358）
        private func checkOverride() {
            let o = webOverride
            overrideCheck = Task { @MainActor [weak self] in
                var dev = false
                if let u = URL(string: o), let (d, r) = try? await URLSession.shared.data(for: URLRequest(url: u, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 3)),
                   (r as? HTTPURLResponse)?.statusCode == 200 { dev = String(decoding: d, as: UTF8.self).contains("/@vite/client") }
                guard let self, !Task.isCancelled, self.webOverride == o else { return }
                self.overrideCheck = nil
                self.overrideSame = dev
                if !dev {
                    NSLog("前端地址覆盖 \(o) 不是 Vite dev server，本次运行忽略，加载当前核心")
                    self.skipped.insert(o); self.overrideDown = true
                }
                self.loadIfNeeded(force: true)
            }
        }

        /// 记下实际加载的页面（入口 + index-*.js），给发版后自检 e2e/test_smoke.py S4 比对。
        /// 目录按 bundle id 分：中文包仍是 Caches/dev.yoli.pam.mac/（e2e 默认读这个），英文包写 Caches/dev.yoli.pam.mac.global/，两个都装时不互相覆盖。
        static var loadedFile: URL {
            FileManager.default.homeDirectoryForCurrentUser
                .appendingPathComponent("Library/Caches/\(Bundle.main.bundleIdentifier ?? "dev.yoli.pam.mac")/web_loaded.json")
        }
        private func recordLoaded() {
            guard let web, let base = loadedBase else { return }
            let js = "(document.querySelector('script[type=module][src*=\"/assets/index-\"]')||{}).src||''"
            let fromCache = pageFromCache
            pageFromCache = false
            web.evaluateJavaScript(js) { r, _ in
                let o: [String: Any] = ["base": base, "location": web.url?.absoluteString ?? "", "index_js": r as? String ?? "",
                                        "override": base == self.webOverride, "at": ISO8601DateFormatter().string(from: Date())]
                if let d = try? JSONSerialization.data(withJSONObject: o) { try? d.write(to: Self.loadedFile) }
                if fromCache { self.checkFresh(base: base, script: r as? String ?? "") }
            }
        }

        /// 先用缓存入口页出来的页面：后台取一次最新入口页，主脚本对不上（Core 发了新版）就等手头回复结束、整页从源站重载
        private func checkFresh(base: String, script: String) {
            guard let url = URL(string: base) else { return }
            Task { @MainActor [weak self] in
                let req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 20)
                guard let (d, resp) = try? await URLSession.shared.data(for: req), (resp as? HTTPURLResponse)?.statusCode == 200,
                      ColdStart.stale(loadedScript: script, freshHTML: String(decoding: d, as: UTF8.self)) else { return }
                while await Shell.busy() { try? await Task.sleep(nanoseconds: 1_000_000_000) }
                guard let self, let web = self.web, self.loadedBase == base else { return }
                NSLog("缓存的入口页是旧构建，从 \(base) 重载")
                web.reloadFromOrigin()
            }
        }

        /// 这个前端地址加载不出来：记下，换下一个候选
        private func fallThrough(_ t: String, error: Error? = nil) {
            pageWatch?.cancel()
            skipped.insert(t)
            pageLoading = false
            ShellModel.shared.attempt.fail(at: Date())
            if t == webOverride, !overrideDown { overrideDown = true; NSLog("前端地址覆盖 \(t) 连不上，本次运行忽略") }
            // 包内前端（app://familiar，首屏或纯中继回落会话页）加载不出来：没有别的候选可换，只给诚实的错误面板（错误原文 + 复制日志 + 重试）
            if t == Self.firstOpenURL {
                endAttempt()
                let why = error?.localizedDescription ?? L("包内网页（app://familiar/index.html）没有加载出来")
                showError(AppSchemeHandler.isReady ? why : L("安装包里没有网页资源（web 目录），这一屏打不开。"))
                return
            }
            loadIfNeeded(force: true)
        }

        /// 页面加载完（didFinish 或页面发 ready）：撤掉加载遮罩
        private func pageDone() {
            pageWatch?.cancel()
            pageLoading = false
            pageShown = true
            endAttempt()
            shownError = nil; errorNav = nil
            ShellModel.shared.announcer.reset()
            ShellModel.shared.fallback = false
            ShellModel.shared.loading = false
            if loadedBase == webOverride { overrideDown = false }
            if loadedBase != Self.firstOpenURL { recordLoaded() }  // 包内页（首屏 / 纯中继回落）不是名册入口，不写 web_loaded.json
        }

        func pushNative(force: Bool = false) {
            let j = "\(state.sessionVersion)|\(state.activeURL ?? "")"
            guard force || j != lastPushed, web != nil else { return }
            lastPushed = j
            push("window.pamNative && window.pamNative.setSession(\(sessionJSON()));")
        }

        /// 诚实的错误面板（P14）：只在「WKWebView 自己崩了 / 包内前端资源缺失 / 包内首屏真的加载不出来」时出现。
        /// 只说原生真正收到的错误原文，给「复制日志」「重试」两个按钮；不再有按状态编文案的伪装首屏 / 兜底页。
        func showError(_ text: String) {
            guard let web else { return }
            recordError(text)
            let body = text.htmlEscaped
            let log = errorLog.suffix(20).joined(separator: "\n").htmlEscaped
            let html = """
            <!doctype html><html lang="\(packLocale.language.languageCode?.identifier ?? "zh")"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
            <style>
              :root { color-scheme: light; }
              body { margin: 0; padding: 40px 24px; font: 14px/1.6 -apple-system, "PingFang SC", system-ui, sans-serif;
                     background: #fffaf2; color: #49250f; display: grid; place-items: center; min-height: 100vh; box-sizing: border-box; }
              .card { max-width: 560px; width: 100%; background: #fff; border: 1px solid #eddbc7; border-radius: 18px; padding: 24px; box-sizing: border-box; }
              h1 { font-size: 17px; margin: 0 0 8px; }
              p.raw { margin: 0 0 16px; white-space: pre-wrap; word-break: break-word; opacity: .8; font-family: ui-monospace, Menlo, monospace; font-size: 12px; }
              details { margin-bottom: 16px; }
              pre { white-space: pre-wrap; word-break: break-word; font-size: 11px; opacity: .7; max-height: 180px; overflow: auto; margin: 8px 0 0; }
              .row { display: flex; gap: 8px; }
              button { font: inherit; padding: 7px 14px; border-radius: 9px; border: 1px solid #ead1b6; background: #fffaf2; color: inherit; cursor: pointer; }
              button:first-child { border-color: #49250f; background: #49250f; color: #fff; }
              button:focus-visible, summary:focus-visible { outline: 2px solid #a6480b; outline-offset: 3px; }
            </style></head><body><div class="card">
              <h1>\(L("这一屏没能打开").htmlEscaped)</h1>
              <p class="raw">\(body)</p>
              <details><summary>\(L("日志").htmlEscaped)</summary><pre>\(log)</pre></details>
              <div class="row">
                <button type="button" onclick="window.webkit.messageHandlers.pam.postMessage({action:'reload'})">\(L("重试").htmlEscaped)</button>
                <button type="button" onclick="window.webkit.messageHandlers.pam.postMessage({action:'copy_log'})">\(L("复制日志").htmlEscaped)</button>
              </div>
            </div></body></html>
            """
            guard html != shownError else { return }  // 同样内容不重载（不重播入场）
            shownError = html
            pageShown = false
            pageLoading = false
            pageWatch?.cancel()
            ShellModel.shared.loading = false
            ShellModel.shared.fallback = false
            errorNav = web.loadHTMLString(html, baseURL: nil)
        }

        /// 原生这一路收到的错误原文（错误面板「复制日志」原样带走，给用户 / 发版时贴回来）
        private func recordError(_ text: String) {
            let stamp = ISO8601DateFormatter().string(from: Date())
            errorLog.append("\(stamp) \(text)")
            if errorLog.count > 50 { errorLog.removeFirst(errorLog.count - 50) }
            NSLog("\(text)")
        }

        /// 「复制日志」：错误原文 + 最近的原生加载错误 + 包内前端位置（没有就不写），整段进剪贴板
        func copyErrorLog() {
            var lines = ["Familiar macOS \(Self.appInfo["version"] ?? "") (\(Self.appInfo["build"] ?? ""))"]
            lines.append("web root: \(AppSchemeHandler.root?.path ?? L("缺失")) ready=\(AppSchemeHandler.isReady)")
            lines.append(contentsOf: errorLog.suffix(20))
            let text = lines.joined(separator: "\n")
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        }

        // MARK: 导航

        /// 主页面只能待在当前入口或壳自己的兜底页（ShellTrust）；要去别处时取消，http(s) / mailto 交系统浏览器 / 邮件应用（同 Windows navigationVerdict）。
        /// 子页面（iframe）和新窗口（targetFrame 为 nil，交给 createWebViewWith）不在这里拦
        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction) async -> WKNavigationActionPolicy {
            if navigationAction.shouldPerformDownload { return .download }  // <a download>
            guard let frame = navigationAction.targetFrame, frame.isMainFrame else { return .allow }
            let url = navigationAction.request.url
            if ShellTrust.trusted(url, base: loadedBase) { return .allow }
            if let url, !PamWebView.carriesToken(url), let s = url.scheme?.lowercased(), ["http", "https", "mailto"].contains(s) {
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
                NSLog("前端返回 HTTP \(r.statusCode)：\(r.url?.absoluteString ?? "")")
                // 页面加载中：不在这里换入口。.cancel 之后 WebKit 还会对这次导航回一个 didFailProvisional（102 帧框加载已中断），
                // 在那里 fallThrough；状态只由遮罩（LoadingCover）如实显示，不再画兜底页
                if !pageLoading { scheduleRetry() }
                return .cancel
            }
            let disp = (r?.value(forHTTPHeaderField: "Content-Disposition") ?? "").lowercased()
            if disp.hasPrefix("attachment") || !navigationResponse.canShowMIMEType { return .download }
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
            // -999 = 被下一次 load 取消（切核心 / 重注入时常见），不是加载失败
            if (error as NSError).domain == NSURLErrorDomain && (error as NSError).code == NSURLErrorCancelled { return }
            recordError(L("加载前端失败：%@", error.localizedDescription))
            if navigation != nil, navigation === pageNav, let lb = loadedBase { fallThrough(lb, error: error); return }  // 换下一个入口
            if navigation != nil, navigation === errorNav { return }  // 错误面板自己被下一次 load 打断
            scheduleRetry()
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            if (error as NSError).domain == NSURLErrorDomain && (error as NSError).code == NSURLErrorCancelled { return }
            guard navigation != nil, navigation === pageNav, let lb = loadedBase else { return }
            recordError(L("前端加载中途失败：%@", error.localizedDescription))
            fallThrough(lb, error: error)
        }

        /// WKWebView 自己的内容进程崩了：这是真崩溃，不重试、不假装首屏，只给错误原文 + 复制日志 + 重试
        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            ShellModel.shared.loading = false
            showError(L("Web 内容进程崩溃：WKWebView 的内容进程被系统终止（多半是内存压力或 WebKit 自身崩溃）"))
        }

        /// 页面 commit：屏幕上已经是真页面（不是错误面板）
        func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) {
            if navigation != nil, navigation === pageNav { shownError = nil; errorNav = nil }
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            if navigation != nil, navigation === pageNav {
                pageDone()  // load 事件：模块脚本已下载执行
                pushNative(force: true)  // 旧前端不发 ready 也要拿到会话；包内纯中继回落页同样走 ShellTrust 放行
            }
            else if navigation != nil, navigation === errorNav { errorNav = nil; ShellModel.shared.loading = false }  // 错误面板出来了
        }

        // MARK: 桥

        /// 口令识别在 FirstOpen.shareCode（首次分流页也用同一条正则）
        static func shareCode(in text: String?) -> String? { FirstOpen.shareCode(in: text) }

        func userContentController(_ ucc: WKUserContentController, didReceive message: WKScriptMessage) async -> (Any?, String?) {
            // 只听主页面且来源可信（ShellTrust）：iframe（网页产物、网页卡、嵌入视频）和被带到别处的页面都不许碰桥；下面各分支不再各自判断
            guard message.frameInfo.isMainFrame, ShellTrust.trusted(message.frameInfo.request.url, base: loadedBase) else { return (nil, L("未知消息")) }
            let body = message.body as? [String: Any] ?? [:]
            switch (body["type"] as? String) ?? (body["action"] as? String) {
            case "ready":
                pageDone()
                pushNative(force: true)
                Shell.flush()  // 菜单动作、点通知的落点在页面就绪前排了队
                Shell.focusComposer()  // 冷启动回到上次的会话（MC28）：输入框直接能打字
            case "session.save":
                if let s = body["session"] as? [String: Any] { state.adoptWebSession(s) }
            case "session.clear":  // 设置 › 设备「退出登录」：Core 已作废这台的令牌，原生丢掉本机存的令牌后重新走登录（AppState.signedOutByWeb）
                state.signedOutByWeb()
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
                guard let s = body["url"] as? String, let u = URL(string: s), let sc = u.scheme?.lowercased(), ["http", "https"].contains(sc) else { return (["ok": false], nil) }
                return (["ok": NSWorkspace.shared.open(u)], nil)
            case "mcp.oauth.login":  // 远程 MCP 服务的浏览器登录：本机回环接回调、换令牌（McpOAuthLogin.swift），结果由页面交 Core 的 connectors.login_save
                guard let serverURL = body["server_url"] as? String else { return (["ok": false, "reason": "unsupported"], nil) }
                return (await McpOAuthLogin.run(serverURL: serverURL), nil)
            case "ownmachine.open":  // 设置 › 用我自己的机器「帮我装到服务器」：整页切到原生 ssh 安装流程（同首次打开的 FirstRunView），装完连到新机器
                state.openOwnMachineSetup()
            case "permissions.blocked.add":  // 被屏蔽的文件夹（SP-24）：系统选文件夹面板；带 path 时直接加（撤销移除）
                return (await SystemAccess.addBlockedFolder(body["path"] as? String), nil)
            case "permissions.blocked_apps.add":  // 被屏蔽的 App：{name}（App 名或 bundle id）→ {status: added/exists, name}
                return (SystemAccess.addBlockedApp(body["name"] as? String ?? ""), nil)
            case "permissions.blocked_apps.remove":
                guard let n = body["name"] as? String else { return (nil, L("未知消息")) }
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
            case "firstopen":  // 「换一个入口」：回包内分流页（AppState.returnToFirstOpen），WebView 随即加载 app://familiar/index.html
                state.returnToFirstOpen(force: true)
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
                    return (["ok": false, "error": error.localizedDescription] as [String: Any], nil)
                }
            }
            case "reset":  // 连接失败页「重置这台 Mac 上的设置」：确认后忘掉入口和会话，回分流页（AppState.resetThisMac）
                confirmReset()
            case "own_familiar":  // 已移除页「用我自己的 Familiar」：丢掉原来的 Core，回分流页在这台 Mac 上运行（AppState.useOwnFamiliar）
                state.useOwnFamiliar()
            case "reload":  // 错误面板「重试」/ 加载遮罩的按钮
                skipped.removeAll(); shownError = nil
                retryNow()
            case "copy_log":  // 错误面板「复制日志」：错误原文 + 最近的原生加载错误进剪贴板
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
                catch { return (nil, error.localizedDescription) }
            case "desktop.configure":
                guard let mode = body["mode"] as? String else { return (nil, L("未知消息")) }
                do { return (try await state.configureDesktop(mode: mode), nil) }
                catch { return (nil, error.localizedDescription) }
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
                    "log": LocalCore.logURL.path, "web_override": Store.webOverride, "web_override_down": overrideDown, "node_id": Store.nodeID,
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
                    return (["ok": false, "reason": error.localizedDescription] as [String: Any], nil)
                }
            case "vault.delete":  // 凭据 Vault：删除（同时从 Keychain 移除）
                guard let vid = body["id"] as? String, !vid.isEmpty else { return (nil, L("未知消息")) }
                do {
                    try CredentialVault.shared.delete(id: vid)
                    return (["ok": true] as [String: Any], nil)
                } catch {
                    return (["ok": false, "reason": error.localizedDescription] as [String: Any], nil)
                }
            case "entry.custom.set":  // 设置 › 用我自己的机器：{entry: {url, host_id?, core_pub?, saved_at?} | null}；App 自己落 UserDefaults 并重连
                var entry: Store.CustomEntry?
                if let o = body["entry"] as? [String: Any], let url = o["url"] as? String {
                    guard url.hasPrefix("https://") || url.hasPrefix("http://") else { return (nil, L("未知消息")) }
                    entry = Store.CustomEntry(url: url, host_id: o["host_id"] as? String, core_pub: o["core_pub"] as? String, saved_at: o["saved_at"] as? Double)
                }
                state.setCustomEntry(entry)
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
            case "dev.web_override.clear":  // 开发者选项：清掉前端地址覆盖，改用核心托管的页面
                Store.webOverride = ""
                overrideDown = false; overrideSame = nil; overrideCheck?.cancel(); overrideCheck = nil
                skipped.removeAll()
                Task { @MainActor in self.loadIfNeeded(force: true) }  // 先回复页面再换页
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
