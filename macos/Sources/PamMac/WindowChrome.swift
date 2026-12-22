// 主窗口外壳（bugs-0.3.9.3 MC27）：原生统一工具栏——全尺寸内容视图、透明标题栏、不显示标题文字，挂一个空的 unified NSToolbar，
// 标题栏因此是 52 pt、红绿灯在这 52 pt 里垂直居中，正好对齐 web 桌面顶栏（styles.css .topbar.desk 一行 52 高）；侧栏从窗口顶端画起，
// 搜索框在 44 pt（红绿灯下方，.sb-top）。这样配置时标题栏空白处的点击会落到 WKWebView（不被工具栏截走），页头按钮照常可点；
// 拖动窗口改由页面告诉原生：注入脚本（Shell.pageScript）在顶部 52 pt 内、按下的不是可点元素时发 window.drag，原生用这次按下的事件
// performDrag（AppKit 自己的标题栏拖动，贴边、分屏、换桌面都照系统）；双击按系统偏好缩放 / 最小化（ShellNav.doubleClick）。
// 全屏时不拖。工具栏不让用户自定义，显示菜单里也不放「隐藏工具栏」（隐藏后标题栏变回 28 pt，红绿灯和顶栏就对不上了）。
// 全屏（绿色按钮 / ⌃⌘F）时标题栏不存在：没有那 52 pt 的红绿灯区，顶部就是页面内容，所以进出全屏各把状态推给页面
// （window.__pamFullscreen + html[data-mac-fullscreen]，Shell.pushFullscreen），页面脚本按它不再拦顶部点击（BUG-08/09）。
import AppKit

@MainActor
enum WindowChrome {
    /// 标题栏（含空工具栏）高度，同 web 桌面顶栏；页面脚本按它判断哪一条可以拖窗口
    static let band: CGFloat = 52
    static let toolbarID = NSToolbar.Identifier("pam.main")

    /// 主窗口第一次出现、重建时调；重复调用不改动已设好的窗口
    static func apply(_ w: NSWindow) {
        if !w.styleMask.contains(.fullSizeContentView) { w.styleMask.insert(.fullSizeContentView) }
        w.backgroundColor = NSColor(StateColor.bgPrimary)
        w.titlebarAppearsTransparent = true
        w.titleVisibility = .hidden
        w.titlebarSeparatorStyle = .none
        if w.toolbar?.identifier != toolbarID {
            let t = NSToolbar(identifier: toolbarID)
            t.allowsUserCustomization = false
            t.displayMode = .iconOnly
            w.toolbar = t
        }
        setToolbarVisible(!w.styleMask.contains(.fullScreen), w)  // 全屏不收起来就会多一条 52 pt 不安全区（FIX-MAC-FS）
        w.toolbarStyle = .unified
    }

    /// 全屏时把那条空工具栏收起来（FIX-MAC-FS）。macOS 26 上带 NSToolbar 的全屏窗口会把工具栏那一条（52 pt）继续当成
    /// 不安全区：实测全屏后 contentView.safeAreaInsets.top == 52、contentLayoutRect 比 frame 矮 52（1470×923 → 1470×871）、
    /// 页面 window.innerHeight == 871，于是窗口顶上留一条贯穿全宽的空白带，桌面顶栏和侧栏搜索框整体被顶下去、
    /// 聊天首条消息在顶边被切——就是用户说的「全屏上面有一条，没法全屏」。全屏本来没有标题栏，工具栏只用来撑
    /// 窗口态的 52 pt 红绿灯区（WindowChrome.band），进全屏就该收起；退出全屏再放回来，红绿灯和 web 顶栏重新对齐。
    @MainActor static func setToolbarVisible(_ visible: Bool, _ w: NSWindow) {
        guard w.toolbar?.identifier == toolbarID, w.toolbar?.isVisible != visible else { return }
        w.toolbar?.isVisible = visible
    }

    @MainActor static func install() {
        let nc = NotificationCenter.default
        // SwiftUI 重建窗口（关窗后点 Dock / 菜单栏「打开」）时新窗口也要配好
        nc.addObserver(forName: NSWindow.didBecomeMainNotification, object: nil, queue: .main) { n in
            MainActor.assumeIsolated {
                guard let w = n.object as? NSWindow, w === Shell.mainWindow else { return }
                apply(w)
                Shell.ensureWebFocus()
            }
        }
        // 开机自启等在后台启动时，页面就绪那一刻 WKWebView 还不是 first responder；窗口一直是 main，
        // 切回 App 时不会再发 didBecomeMain，所以在 App 变活跃时补一次（MC28）
        nc.addObserver(forName: NSApplication.didBecomeActiveNotification, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated {
                Shell.ensureWebFocus()
                Shell.focusComposer()
            }
        }
        // 用户是不是真在看主窗口（MN1）：这几种变化都重算一次推给页面，页面据此判断已读
        let app: [Notification.Name] = [NSApplication.didBecomeActiveNotification, NSApplication.didResignActiveNotification]
        let win: [Notification.Name] = [NSWindow.didBecomeKeyNotification, NSWindow.didResignKeyNotification, NSWindow.didChangeOcclusionStateNotification,
                                        NSWindow.didMiniaturizeNotification, NSWindow.didDeminiaturizeNotification]
        for name in app + win {
            nc.addObserver(forName: name, object: nil, queue: .main) { _ in MainActor.assumeIsolated { Shell.pushAttention() } }
        }
        // 进出全屏（BUG-08/09）：全屏没有标题栏，页面脚本据此不再拦顶部点击、web 收掉侧栏顶部留白；
        // 状态按通知定（willEnter 那一刻 styleMask 里还不一定有 .fullScreen）
        for (name, on) in [(NSWindow.willEnterFullScreenNotification, true), (NSWindow.didExitFullScreenNotification, false)] {
            nc.addObserver(forName: name, object: nil, queue: .main) { n in
                MainActor.assumeIsolated {
                    guard let w = n.object as? NSWindow, w === Shell.mainWindow else { return }
                    // 进全屏收起空工具栏、退全屏放回来：否则全屏下 AppKit 仍按工具栏那一条（52 pt）算不安全区，
                    // 页面视口被扣掉 52 pt，顶上留下一条贯穿全宽的空白带（FIX-MAC-FS）
                    setToolbarVisible(!on, w)
                    Shell.pushFullscreen(on)
                }
            }
        }
    }

    /// 最近一次落在顶部拖动条里的鼠标按下（PamWebView.mouseDown 记）；页面判定可拖后用它开始拖动
    static var lastDown: NSEvent?

    /// 页面发 window.drag：clicks = 这次按下是第几下（双击 = 2）
    static func drag(clicks: Int) {
        guard let ev = lastDown, let w = ev.window, w === Shell.mainWindow, !w.styleMask.contains(.fullScreen) else { return }
        lastDown = nil
        if clicks >= 2 {
            switch ShellNav.doubleClick(UserDefaults.standard.string(forKey: "AppleActionOnDoubleClick")) {
            case .zoom: w.zoom(nil)
            case .minimize: w.miniaturize(nil)
            case .none: break
            }
            return
        }
        // 消息是异步到的：鼠标已经松开就不拖（否则 AppKit 的拖动循环会等下一次按下）
        guard NSEvent.pressedMouseButtons & 1 == 1, ev.timestamp > ProcessInfo.processInfo.systemUptime - 2 else { return }
        w.performDrag(with: ev)
    }

    /// 窗口坐标里的点在不在顶部拖动条内
    static func inBand(_ ev: NSEvent) -> Bool {
        guard let w = ev.window, !w.styleMask.contains(.fullScreen) else { return false }  // 全屏没有标题栏，顶部是页面内容
        return ev.locationInWindow.y >= w.frame.height - band
    }
}
