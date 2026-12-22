// 原生外壳：单个主窗口的打开/重建、把菜单动作转给页面（按键事件或 hash 路由）、主菜单（specs/macos-native.md §4.1、§4.3、§4.4）。
// 菜单动作不在原生重写逻辑：转发同一个按键事件给页面（App.tsx 的 keydown）。页面没就绪时只记最后一个动作（不积压），
// 兜底页（连不上）时菜单项置灰；同一次按键页面已经处理过（WKWebView 先处理、AppKit 又走菜单）时菜单不再转发，避免执行两次（§4.12）。
// 显示菜单 ⌘1–9 的名称由页面上报（shell.nav：当前侧边栏顺序和名称），跟随重排和日记开关；上报结果缓存在 UserDefaults（NavTabs.swift），
// 启动先用缓存，从没上报过时不列选项卡（不先显示可能不符的默认列表）。
// 用法：Shell.open()、Shell.go("#/settings")、Shell.key("k")；PamMacApp 里 .commands { MainCommands() }。
import AppKit
import SwiftUI
import WebKit

/// 菜单要观察的状态：页面上报的选项卡名（按侧边栏顺序）、是否在兜底页
@MainActor
final class ShellModel: ObservableObject {
    static let shared = ShellModel()
    @Published var tabs: [String] = NavTabs.load() ?? []  // 上次页面上报的；没有 = 未知，菜单先不列
    @Published var fallback = false
    @Published var loading = false  // 前端正在加载、还没加载完（盖「正在连接…」遮罩）
    @Published var attempt = ConnectAttempt()  // 本轮连接（PageState.swift）：15 s / 连续 3 次失败后判「连不上」并保持，成功或点「立即重试」才复位
    var coverShown = false          // 加载遮罩正盖着（RootView 设）：兜底页这时不自己做入场，过场交给遮罩
    var coverNow = false            // 这次加载是用户点「立即重试」触发的：遮罩不等 300 ms 宽限，马上盖上
    var announcer = Announcer()     // 整页状态播报去重（遮罩和兜底页共用，PageState.swift）
    @Published var online = true    // 网络路径可用（AppState 的 NWPathMonitor）；false 时整页状态显示离线文案
}

@MainActor
enum Shell {
    static let mainID = "main"
    /// 重建主窗口用。主菜单（MainCommands）启动时就会求值，比 RootView 早，所以冷启动没恢复窗口时也有；RootView 出现时再记一次
    static var openWindowAction: OpenWindowAction?
    static weak var web: WKWebView?
    static var pageReady = false                    // 页面发过 ready
    private static var pending: String?             // 页面没就绪时只留最后一个动作（JS），不积压

    static var mainWindow: NSWindow? { NSApp.windows.first { $0.identifier?.rawValue.hasPrefix(mainID) == true } }

    /// 用户真在看主窗口（§4.6，bugs-0.3.9.3 MN1）：App 活跃、主窗口是 key window、没被别的窗口完全挡住、没最小化、应用锁没锁着。
    /// 页面的 visibilityState 在窗口被挡住或不在前台时仍是 visible，已读判定以这里推给页面的为准（pushAttention）
    static var foreground: Bool {
        guard NSApp.isActive, let w = mainWindow, !AppLock.shared.locked else { return false }
        return w.isVisible && w.isKeyWindow && !w.isMiniaturized && w.occlusionState.contains(.visible)
    }

    /// 文档开始时先当「没在看」：页面发 ready 之前原生还推不进去，这段时间不能按 visibilityState 判已读（后台冷启动时窗口还挡着）
    nonisolated static let attentionDefault = "window.__pamAttention=false;"
    private static var sentAttention: Bool?
    /// 把 foreground 推给页面（window.__pamAttention + pam-attention 事件，web lib/attention.ts）；只在变了时推，页面重载后重推
    static func pushAttention() {
        guard pageReady, let web else { return }
        let a = foreground
        guard a != sentAttention else { return }
        sentAttention = a
        web.evaluateJavaScript("window.__pamAttention=\(a);window.dispatchEvent(new CustomEvent('pam-attention',{detail:\(a)}));")
    }

    /// 全屏状态推给页面（window.__pamFullscreen + html[data-mac-fullscreen]）：进出全屏时由 WindowChrome 调，页面就绪时 flush 补一次。
    /// 全屏没有标题栏，页面脚本按它不再拦顶部点击（BUG-08/09），web 用这个属性收掉侧栏顶部的 52 pt 留白
    static func pushFullscreen(_ on: Bool) {
        guard pageReady, let web else { return }
        web.evaluateJavaScript("window.__pamFullscreen=\(on);var d=document.documentElement;if(\(on))d.setAttribute('data-mac-fullscreen','true');else d.removeAttribute('data-mac-fullscreen');")
    }

    /// 页面当前的 hash 路由（去掉 "#/"），如 "chat?s=…"、"feed"；兜底页、没加载时是空串
    static var route: String {
        guard let f = web?.url?.fragment, f.hasPrefix("/") else { return "" }
        return String(f.dropFirst())
    }

    /// 用户正看着这个会话（同 web notifyPrefs inViewSession）：主窗口在前台、停在聊天页、且是这个会话（不带 s 的是主聊天 main）
    static func viewing(session sid: String) -> Bool {
        guard foreground else { return false }
        let parts = route.split(separator: "?", maxSplits: 1).map(String.init)
        guard parts.first == "chat" else { return false }
        let s = URLComponents(string: "?" + (parts.count > 1 ? parts[1] : ""))?.queryItems?.first { $0.name == "s" }?.value
        return (s?.isEmpty == false ? s! : "main") == (sid.isEmpty ? "main" : sid)
    }

    /// 用户正看着某一页（同 web：focused() && route 以它开头）
    static func viewing(route prefix: String) -> Bool { foreground && route.hasPrefix(prefix) }

    /// 拉起主窗口；已关掉就重建。activate = false 时只重建/前置窗口，不把 App 切到前台（确认框用）。
    static func open(activate: Bool = true) {
        if activate { NSApp.activate(ignoringOtherApps: true) }
        if let w = mainWindow {
            if w.isMiniaturized { w.deminiaturize(nil) }
            if activate { w.makeKeyAndOrderFront(nil) } else { w.orderFront(nil) }
        } else if let open = openWindowAction {
            open(id: mainID)
        } else {
            reopenFromWindowMenu()
        }
    }

    /// 兜底：还没拿到 openWindow 时，点窗口菜单里 SwiftUI 自动加的主窗口项（标题是 appTitle），同样会重建 Window 场景
    private static func reopenFromWindowMenu() {
        guard let menu = NSApp.windowsMenu ?? NSApp.mainMenu?.items.compactMap(\.submenu).first(where: { $0.items.contains { $0.title == appTitle } }),
              let item = menu.items.first(where: { $0.title == appTitle }), let action = item.action else {
            NSLog("Shell.open: 没有 openWindow，窗口菜单里也没找到主窗口项")
            return
        }
        NSApp.sendAction(action, to: item.target, from: item)
    }

    /// 等主窗口出现（openWindow 建窗是异步的），最多 timeout 秒。
    static func waitMainWindow(_ timeout: Double = 5) async -> NSWindow? {
        let end = Date().addingTimeInterval(timeout)
        while Date() < end {
            if let w = mainWindow, w.isVisible { return w }
            try? await Task.sleep(nanoseconds: 100_000_000)
        }
        return mainWindow
    }

    /// 页面切到某个 hash 路由（如 "#/settings"、"#/chat?s=…"）。
    static func go(_ hash: String) {
        open()
        let lit = (try? JSONSerialization.data(withJSONObject: [hash], options: [])).map { String(decoding: $0, as: UTF8.self) } ?? "[\"#/chat\"]"
        afterUnlock { run("location.hash = \(lit)[0];") }
    }

    /// 应用锁锁着时不在锁屏下面跳页、按快捷键（通知点进来、菜单、Dock）：解锁后再做
    private static func afterUnlock(_ f: @escaping @MainActor () -> Void) {
        guard AppLock.shared.locked else { return f() }
        Task { @MainActor in await AppLock.shared.waitUnlocked(); f() }
    }

    /// 显示 › 上一个 / 下一个旁聊：按侧栏顺序（TrayModel.sideOrder）循环
    static func cycleSide(_ step: Int) {
        guard let sid = ShellNav.cycle(TrayModel.shared.sideOrder, current: ShellNav.currentSide(route: route), step: step) else { return }
        go(ShellNav.chatHash(sid))
    }

    /// 把一个按键事件转给页面（metaKey 默认按下）。去重在页面里同步判断（不靠异步 postMessage 的先后）：
    /// 注入脚本记下最近一次真实 ⌘ 按键；0.4 s 内同一个键已被页面处理过就不再派发，否则派发一次。
    static func key(_ k: String, meta: Bool = true) {
        open()
        let lit = (try? JSONSerialization.data(withJSONObject: [k], options: [])).map { String(decoding: $0, as: UTF8.self) } ?? "[\"\"]"
        guard !AppLock.shared.locked else { return }  // 锁着时快捷键不进页面（解锁后不补按）
        run("(function(k){var r=window.__pamKey;if(r&&r.ev.defaultPrevented&&r.key===String(k).toLowerCase()&&Date.now()-r.at<400){window.__pamKey=null;return;}window.dispatchEvent(new KeyboardEvent('keydown',{key:k,metaKey:\(meta),bubbles:true,cancelable:true}));})(\(lit)[0]);")
    }

    /// 口令链接打开了 App：页面收到 pam-share-code 后暂存并弹「接受算力分享」（web main.tsx）
    static func shareCode(_ code: String) {
        open()
        let lit = (try? JSONSerialization.data(withJSONObject: [code], options: [])).map { String(decoding: $0, as: UTF8.self) } ?? "[\"\"]"
        run("window.dispatchEvent(new CustomEvent('pam-share-code', {detail: \(lit)[0]}));")
    }

    private static func run(_ js: String) {
        if pageReady, let web { web.evaluateJavaScript(js) } else { pending = js }
    }

    /// 键盘焦点交给页面：主窗口的 first responder 不在 WKWebView 里（冷启动时 SwiftUI 宿主视图拿着、应用锁解锁后是窗口本身）时，
    /// 页面里 focus() 了输入框也收不到按键、读屏和辅助功能也认不出焦点（MC28）
    static func ensureWebFocus() {
        guard let web, let w = web.window, w === mainWindow, !AppLock.shared.locked else { return }
        if let r = w.firstResponder as? NSView, r === web || r.isDescendant(of: web) { return }
        w.makeFirstResponder(web)
    }

    /// 停在聊天页（主聊天或已有旁聊）时把焦点放进输入框：先确保 WKWebView 是 first responder，再发 pam:focus-composer（Chat.tsx 的 Composer 监听）。
    /// 聊天页是懒加载的，输入框可能还没挂上：每 150 ms 再试，最多 3 s；用户已经在别的输入框里、选着一段文字、或开着弹窗时不抢
    static func focusComposer() {
        guard pageReady, let web, ShellNav.focusesComposer(route: route) else { return }
        ensureWebFocus()
        web.evaluateJavaScript("""
        (function(n){function busy(){var a=document.activeElement;return !!a&&(a.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));}
        function f(){var s=getSelection();if(busy()||(s&&!s.isCollapsed)||document.querySelector('[role=dialog],[role=menu],[aria-modal=true]'))return;window.dispatchEvent(new Event('pam:focus-composer'));if(!busy()&&--n>0)setTimeout(f,150);}f();})(20);
        """)
    }

    /// 页面 ready 后执行最后记下的那个动作。
    static func flush() {
        pageReady = true
        ShellModel.shared.fallback = false
        pushAttention()
        pushFullscreen(mainWindow?.styleMask.contains(.fullScreen) ?? false)  // 重载前就全屏着（F11 式全屏状态下换入口）：页面按真实状态走
        guard let web, let js = pending else { return }
        pending = nil
        web.evaluateJavaScript(js)
    }

    /// 页面里有回复在进行（web client.ts 的 __pamBusy）：原生换入口会重载页面，要等它结束。页面没就绪 / 没有这个函数算不忙
    static func busy() async -> Bool {
        guard pageReady, let web else { return false }
        return (try? await web.evaluateJavaScript("!!(window.__pamBusy && window.__pamBusy())")) as? Bool ?? false
    }

    /// 网络路径变了：告诉页面重新选路（web client.ts 监听 pam-net-change；WKWebView 不发 navigator.connection 的 change）
    static func netChanged() {
        guard pageReady, let web else { return }
        web.evaluateJavaScript("window.dispatchEvent(new Event('pam-net-change'))")
    }

    /// 页面重新加载（换核心 / 重建窗口）时调用：等下一次 ready。
    static func reset(_ w: WKWebView?) { web = w; pageReady = false; sentAttention = nil }

    /// 整页连接状态的读屏播报：只在状态文字真的变了时播一次（遮罩和兜底页共用去重，兜底页 5 s 重载不重播）；连接中 = medium，连不上 = high
    static func announce(_ c: PageStateContent) {
        guard ShellModel.shared.announcer.shouldAnnounce(c.title) else { return }
        NSAccessibility.post(element: NSApp.mainWindow ?? NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: c.title, .priority: (c.polite ? NSAccessibilityPriorityLevel.medium : .high).rawValue])
    }

    /// 显示兜底页：菜单里转给页面的项置灰，之前记下的动作作废。
    static func showingFallback() { pageReady = false; pending = nil; ShellModel.shared.fallback = true }

    /// 页面上报侧边栏选项卡（shell.nav {tabs:[名称]}，已按用户顺序、已本地化）
    static func setTabs(_ names: [String]) {
        guard let t = NavTabs.store(names) else { return }
        if t != ShellModel.shared.tabs { ShellModel.shared.tabs = t }
    }

    /// 注入页面：记下真实按键（菜单去重）、上报侧边栏选项卡名称和顺序。只读 DOM，不改页面。
    static let pageScript = """
    (function(){
      var h = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.pam; if (!h) return;
      // 记下真实 ⌘ 按键和事件本身；菜单转发时这次派发早已结束，读 ev.defaultPrevented 就知道页面处理过没有（同步判断，不靠 postMessage）
      window.addEventListener('keydown', function(e){
        if (!e.isTrusted || !e.metaKey) return;
        window.__pamKey = {key:String(e.key).toLowerCase(), at:Date.now(), ev:e};
      }, true);
      var last = '';
      function scan(){
        var els = document.querySelectorAll('nav.nav .nav-item[aria-label]'); if (!els.length) return;
        var names = []; for (var i = 0; i < els.length; i++) names.push(els[i].getAttribute('aria-label'));
        var j = JSON.stringify(names); if (j === last) return; last = j;
        try { h.postMessage({type:'shell.nav', tabs:names}); } catch(_){}
      }
      setInterval(scan, 1000);
      // 全屏时没有标题栏（BUG-08/09）：状态由原生注入（window.__pamFullscreen + html[data-mac-fullscreen]，Shell.pushFullscreen），
      // 顶部就是页面内容，不能拦点击。页面重载后原生还没推之前，按 html 上已留的标记算（页面就绪时 flush 会再推一次）
      if (typeof window.__pamFullscreen !== 'boolean') window.__pamFullscreen = document.documentElement.hasAttribute('data-mac-fullscreen');
      // 拖动区只在桌面标题栏里（WindowChrome）：那条 \(Int(WindowChrome.band)) pt 高的桌面顶栏（TopBar 的 .topbar.desk），
      // 按在它的空白处（不是按钮、链接、输入框、可点的东西）就让原生拖窗口 / 双击缩放。别的页面顶部空白一律不拦（BUG-08）
      function dragZone(t){
        var bar = false;
        if (!t || t.nodeType !== 1) return false;
        for (var n = t; n && n !== document.body; n = n.parentElement) {
          if (n.nodeType !== 1) continue;
          if (n.classList && n.classList.contains('topbar') && n.classList.contains('desk')) bar = true;
          if (/^(BUTTON|A|INPUT|TEXTAREA|SELECT|LABEL|SUMMARY|VIDEO|AUDIO|IFRAME)$/.test(n.tagName) || n.isContentEditable) return false;
          var r = n.getAttribute('role'); if (r && /^(button|link|menuitem|tab|option|checkbox|radio|switch|textbox|slider|combobox|searchbox)$/.test(r)) return false;
          var ti = n.getAttribute('tabindex'); if (ti !== null && ti !== '-1') return false;
          if (n.draggable) return false;
        }
        var el = t && t.nodeType === 1 ? t : t && t.parentElement;
        return bar && !!el && getComputedStyle(el).cursor !== 'pointer';
      }
      window.addEventListener('mousedown', function(e){
        if (window.__pamFullscreen || !e.isTrusted || e.button !== 0 || e.clientY >= \(Int(WindowChrome.band)) || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        if (!dragZone(e.target) || document.querySelector('[role=dialog],[role=menu],[aria-modal=true],.side-scrim')) return;
        e.preventDefault();
        try { h.postMessage({type:'window.drag', clicks:e.detail}); } catch(_){}
      }, true);
    })();
    """
}

/// 主菜单（§4.1）。系统自带项由 AppKit 按包语言本地化；这里只写我们自己的项。
struct MainCommands: Commands {
    @ObservedObject var model = ShellModel.shared
    @ObservedObject var tray = TrayModel.shared
    @ObservedObject var app = AppState.shared  // 「移除这台 Mac 上的 Familiar」入口随连接状态刷新
    @Environment(\.openWindow) private var openWindow
    var body: some Commands {
        let _ = { Shell.openWindowAction = openWindow }()  // 菜单启动即求值：窗口没恢复时 Dock / 菜单栏“打开” / 点通知也能重建
        CommandGroup(replacing: .appSettings) {
            Button(L("设置…")) { Shell.go("#/settings") }.keyboardShortcut(",").disabled(model.fallback)
            if app.canRemoveLocalService {
                Divider()
                Button(L("移除这台 Mac 上的 Familiar…")) { SoloRemovalPrompt.confirmAndRun(app) }
            }
        }
        CommandGroup(replacing: .newItem) {
            Button(L("新旁聊")) { Shell.key("n") }.keyboardShortcut("n").disabled(model.fallback)
            Button(L("搜索…")) { Shell.key("k") }.keyboardShortcut("k").disabled(model.fallback)
        }
        // 空工具栏只用来撑出 52 pt 的统一标题栏（WindowChrome）：不给「显示 / 隐藏工具栏」「自定工具栏」
        CommandGroup(replacing: .toolbar) {}
        CommandGroup(before: .toolbar) {
            // 名称和顺序是页面上报的侧边栏（含重排、日记开关）；动作转发 ⌘ 数字键，页面按同一顺序跳转
            ForEach(Array(model.tabs.prefix(9).enumerated()), id: \.offset) { i, name in
                Button(name) { Shell.key(String(i + 1)) }
                    .keyboardShortcut(KeyEquivalent(Character(String(i + 1)))).disabled(model.fallback)
            }
            Divider()
            // 旁聊（MC27）：同「信息」的上一个 / 下一个对话 ⌃⇧⇥ / ⌃⇥，顺序同侧栏
            // 同 Safari / 终端切标签页（⌘{ ⌘}）；⌃Tab 在 WKWebView 里到不了菜单
            Button(L("上一个旁聊")) { Shell.cycleSide(-1) }.keyboardShortcut("{")
                .disabled(model.fallback || tray.sideOrder.isEmpty)
            Button(L("下一个旁聊")) { Shell.cycleSide(1) }.keyboardShortcut("}")
                .disabled(model.fallback || tray.sideOrder.isEmpty)
            Button(L("已归档的旁聊")) { Shell.go("#/archived") }.keyboardShortcut("a", modifiers: [.command, .shift]).disabled(model.fallback)
            Divider()
            Menu(L("设置")) {
                Button(L("全部设置")) { Shell.go("#/settings") }
                Divider()
                ForEach(Self.settingsPages, id: \.0) { key, name in
                    Button(L(name)) { Shell.go("#/settings?p=" + key) }
                }
            }.disabled(model.fallback)
            Divider()
        }
        CommandGroup(replacing: .help) {
            Button(L("快捷键")) { Shell.key("?", meta: false) }.disabled(model.fallback)
            Divider()
            Button(L("报告问题…")) { Shell.go("#/settings?p=report-issue") }.disabled(model.fallback)
            Button(L("检查更新…")) { Task { await Updater.shared.checkByUser() } }
        }
    }

    /// 显示 › 设置 里直达的分类（web lib/settingsRows.ts 的 key）；「全部设置」之外常用的几个
    static let settingsPages: [(String, String)] = [
        ("notifications", "通知"), ("appearance", "回复偏好"), ("permissions", "权限"), ("model", "模型"), ("devices", "设备"), ("about", "关于"),
    ]
}
