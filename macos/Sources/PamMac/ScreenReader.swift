// 读屏（computer.read_screen）和按文字找控件（computer.find_element）：照 Today ghost / screen，无障碍树 + 截图。
// 目标 App：给了 app 用那个；给了 x,y 用该点所在的 App；都没给用前台 App。树从它的焦点窗口（没有就第一个窗口）往下摊平，
// 菜单栏另算（find_element 也找菜单项）；App 的菜单栏状态项（AXExtrasMenuBar）两个命令都读，read_screen 标出被刘海挡住的。坐标都是 CGEvent 全局坐标（points，主屏左上角 0,0），和 computer.click 一致。
// 截图按 points 缩放（Retina 屏不按物理像素），图上的 (x,y) 就是可以直接点的坐标。
import AppKit
import ApplicationServices
import CoreGraphics
import Foundation

enum ScreenReader {
    /// 一次摊平最多读多少个元素、每个元素最多看多少个子元素（防止表格、长网页把一次调用拖到超时）
    static let maxNodes = 4000
    static let maxChildren = 300

    struct Target { let app: NSRunningApplication; let root: AXUIElement }

    // MARK: 目标 App

    static func runningApp(named name: String) -> NSRunningApplication? {
        let q = name.lowercased()
        let apps = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy != .prohibited }
        return apps.first { $0.localizedName?.lowercased() == q || $0.bundleIdentifier?.lowercased() == q }
            ?? apps.first { $0.localizedName?.lowercased().contains(q) == true }
    }

    static func app(at point: CGPoint) -> NSRunningApplication? {
        guard let el = element(at: point) else { return nil }
        var pid: pid_t = 0
        guard AXUIElementGetPid(el, &pid) == .success else { return nil }
        return NSRunningApplication(processIdentifier: pid)
    }

    static func element(at point: CGPoint) -> AXUIElement? {
        var found: AXUIElement?
        let err = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(point.x), Float(point.y), &found)
        return err == .success ? found : nil
    }

    /// app 名 / 坐标 / 前台 App 三选一；找不到回 nil
    static func target(app name: String?, point: CGPoint?) -> NSRunningApplication? {
        if let n = name, !n.isEmpty { return runningApp(named: n) }
        if let p = point { return app(at: p) }
        return NSWorkspace.shared.frontmostApplication
    }

    // MARK: 摊平无障碍树

    static func attr(_ el: AXUIElement, _ name: String) -> CFTypeRef? {
        var v: CFTypeRef?
        return AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success ? v : nil
    }

    static func str(_ el: AXUIElement, _ name: String) -> String {
        guard let v = attr(el, name) else { return "" }
        if let s = v as? String { return s }
        if let n = v as? NSNumber { return n.stringValue }
        if CFGetTypeID(v) == CFAttributedStringGetTypeID() { return (v as! NSAttributedString).string }
        return ""
    }

    static func frame(_ el: AXUIElement) -> CGRect? {
        guard let p = attr(el, kAXPositionAttribute), let s = attr(el, kAXSizeAttribute),
              CFGetTypeID(p) == AXValueGetTypeID(), CFGetTypeID(s) == AXValueGetTypeID() else { return nil }
        var pt = CGPoint.zero, sz = CGSize.zero
        guard AXValueGetValue(p as! AXValue, .cgPoint, &pt), AXValueGetValue(s as! AXValue, .cgSize, &sz) else { return nil }
        guard sz.width > 0, sz.height > 0 else { return nil }
        return CGRect(origin: pt, size: sz)
    }

    static func describe(_ el: AXUIElement, depth: Int) -> UIElement {
        var e = UIElement(role: str(el, kAXRoleAttribute))
        e.subrole = str(el, kAXSubroleAttribute)
        e.title = str(el, kAXTitleAttribute)
        e.desc = str(el, kAXDescriptionAttribute)
        e.placeholder = str(el, kAXPlaceholderValueAttribute)
        e.identifier = str(el, kAXIdentifierAttribute)
        let v = e.subrole == "AXSecureTextField" ? "" : str(el, kAXValueAttribute)  // 密码框的内容不读（T-046）
        e.value = v.count <= 2000 ? v : String(v.prefix(2000))
        if e.subrole == "AXSecureTextField" { e.secure = true }
        if e.title.isEmpty, e.role == "AXStaticText" || e.role == "AXHeading" { e.title = e.value; e.value = "" }
        e.frame = frame(el)
        if let en = attr(el, kAXEnabledAttribute) as? Bool { e.enabled = en }
        if let f = attr(el, kAXFocusedAttribute) as? Bool { e.focused = f }
        e.depth = depth
        return e
    }

    /// 深度优先摊平（阅读顺序）；不在屏幕上的（没有坐标的容器的子树照读，坐标为空的叶子留着，排序时靠后）
    static func flatten(_ root: AXUIElement, maxDepth: Int) -> (elements: [UIElement], truncated: Bool) {
        var out: [UIElement] = []
        var truncated = false
        func walk(_ el: AXUIElement, _ depth: Int) {
            guard out.count < maxNodes else { truncated = true; return }
            out.append(describe(el, depth: depth))
            guard depth < maxDepth, let kids = attr(el, kAXChildrenAttribute) as? [AXUIElement] else { return }
            if kids.count > maxChildren { truncated = true }
            for k in kids.prefix(maxChildren) { walk(k, depth + 1) }
        }
        walk(root, 0)
        return (out, truncated)
    }

    static func appElement(_ app: NSRunningApplication) -> AXUIElement {
        let el = AXUIElementCreateApplication(app.processIdentifier)
        AXUIElementSetMessagingTimeout(el, 1.5)  // App 卡住时不让整次调用陪着卡
        return el
    }

    static func window(of app: NSRunningApplication) -> AXUIElement? {
        let a = appElement(app)
        if let w = attr(a, kAXFocusedWindowAttribute), CFGetTypeID(w) == AXUIElementGetTypeID() { return (w as! AXUIElement) }
        if let ws = attr(a, kAXWindowsAttribute) as? [AXUIElement], let w = ws.first { return w }
        return nil
    }

    static func menuBar(of app: NSRunningApplication) -> AXUIElement? {
        guard let m = attr(appElement(app), kAXMenuBarAttribute), CFGetTypeID(m) == AXUIElementGetTypeID() else { return nil }
        return (m as! AXUIElement)
    }

    /// 菜单栏右侧这个 App 的状态项（NSStatusItem）：不在 AXMenuBar 也不在窗口里，只挂在 AXExtrasMenuBar 上
    static func extrasMenuBar(of app: NSRunningApplication) -> AXUIElement? {
        guard let m = attr(appElement(app), "AXExtrasMenuBar"), CFGetTypeID(m) == AXUIElementGetTypeID() else { return nil }
        return (m as! AXUIElement)
    }

    /// 状态项和它展开着的菜单（菜单没点开时没有子项）
    static func menuExtras(of app: NSRunningApplication) -> [UIElement] {
        guard let m = extrasMenuBar(of: app) else { return [] }
        return flatten(m, maxDepth: 4).elements.filter { $0.role != "AXMenuBar" }
    }

    /// 主屏刘海左右边缘的全局 x；没有刘海回 (nil, nil)
    @MainActor static func notchEdges() -> (CGFloat?, CGFloat?) {
        guard let s = NSScreen.screens.first, let l = s.auxiliaryTopLeftArea, let r = s.auxiliaryTopRightArea else { return (nil, nil) }
        return (s.frame.minX + l.maxX, s.frame.minX + r.minX)
    }

    // MARK: 命令

    static func appInfo(_ app: NSRunningApplication) -> [String: Any] {
        var d: [String: Any] = ["app": app.localizedName ?? "", "pid": Int(app.processIdentifier),
                                "frontmost": app.isActive]
        if let b = app.bundleIdentifier { d["bundle_id"] = b }
        return d
    }

    /// computer.read_screen：目标 App 焦点窗口的无障碍大纲（一行一个控件，带可点坐标）+ 一张按 points 缩放的截图
    static func readScreen(_ p: [String: Any]) async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }
        let point = NodeCommands.point(p)
        guard let app = target(app: p["app"] as? String, point: point) else {
            return .fail("not_found", L("找不到应用：%@", p["app"] as? String ?? ""))
        }
        let maxDepth = min(max(NodeCommands.int(p["max_depth"]) ?? 25, 1), 60)
        let maxLines = min(max(NodeCommands.int(p["max_lines"]) ?? 250, 20), 800)
        var result = appInfo(app)
        let root: AXUIElement
        if let pt = point, (p["app"] as? String ?? "").isEmpty, let el = element(at: pt) {
            root = el  // 只给了坐标：读那个点上的控件及其子树
        } else if let w = window(of: app) {
            root = w
        } else {
            root = appElement(app)
        }
        let title = str(root, kAXTitleAttribute)
        if !title.isEmpty { result["window"] = title }
        if let f = frame(root) { result["window_frame"] = UIElement(role: "", frame: f).dict()["frame"] }
        let (els, cut) = flatten(root, maxDepth: maxDepth)
        let o = ScreenModel.outline(els, maxLines: maxLines)
        result["outline"] = o.lines.joined(separator: "\n")
        result["element_count"] = o.kept.count
        result["truncated"] = cut || o.truncated
        result["coordinate_space"] = "points"
        let extras = menuExtras(of: app)
        if !extras.isEmpty {
            let (nl, nr) = await notchEdges()
            let items = extras.filter { $0.role == "AXMenuBarItem" }
            result["menu_extras"] = items.map { e -> [String: Any] in
                var d = e.dict()
                if let f = e.frame, ScreenModel.hiddenByNotch(f, notchLeft: nl, notchRight: nr) { d["hidden_by_notch"] = true }
                return d
            }
            let lines = ScreenModel.extrasLines(items, notchLeft: nl, notchRight: nr) + ScreenModel.outline(extras.filter { $0.role != "AXMenuBarItem" }, maxLines: 60).lines
            result["outline"] = ([result["outline"] as? String ?? ""] + lines).filter { !$0.isEmpty }.joined(separator: "\n")
            if items.contains(where: { $0.frame.map { ScreenModel.hiddenByNotch($0, notchLeft: nl, notchRight: nr) } ?? false }) {
                result["menu_extras_note"] = L("有状态项被刘海挡住了：标题读得到，但用户在菜单栏上看不见。")
            }
        }
        if o.lines.isEmpty, extras.isEmpty {
            result["note"] = L("这个窗口没有可读的无障碍信息（常见于游戏、画布、部分网页内容），只能看截图。")
        }
        if (p["screenshot"] as? Bool) != false {
            if CGPreflightScreenCaptureAccess() {
                if let shot = try? await ComputerCommands.capture(region: nil, maxWidth: 1600) { result["screenshot"] = shot }
            } else {
                result["screenshot_error"] = SystemAccess.missingText("screen_recording_computer")
            }
        }
        return InvokeResult(ok: true, result: result)
    }

    /// computer.find_element：按文字（标题、说明、占位、值、id）找控件，回可点的中心坐标；role 可选（button、text_field…）
    static func findElement(_ p: [String: Any]) async throws -> InvokeResult {
        guard AXIsProcessTrusted() else {
            await MainActor.run { SystemAccess.guide(.accessibility) }
            return .fail("permission_missing", SystemAccess.missingText("accessibility_computer"))
        }
        guard let text = p["text"] as? String, !text.trimmingCharacters(in: .whitespaces).isEmpty else {
            return .fail("bad_params", L("缺少 text"))
        }
        guard let app = target(app: p["app"] as? String, point: nil) else {
            return .fail("not_found", L("找不到应用：%@", p["app"] as? String ?? ""))
        }
        let role = (p["role"] as? String).map(roleName)
        var els: [UIElement] = []
        if let w = window(of: app) { els += flatten(w, maxDepth: 60).elements }
        if let m = menuBar(of: app) { els += flatten(m, maxDepth: 3).elements }
        els += menuExtras(of: app)
        let limit = min(max(NodeCommands.int(p["limit"]) ?? 10, 1), 50)
        let hits = ScreenModel.find(els, text: text, role: role, limit: limit)
        var result = appInfo(app)
        result["matches"] = hits.map { e, s -> [String: Any] in var d = e.dict(); d["score"] = s; return d }
        result["count"] = hits.count
        result["coordinate_space"] = "points"
        if hits.isEmpty { result["note"] = L("没找到“%@”。可以换个说法、去掉 role，或用 read_screen 看整个窗口。", text) }
        return InvokeResult(ok: true, result: result)
    }

    /// button / text_field / AXButton 都认
    static func roleName(_ r: String) -> String {
        if r.hasPrefix("AX") { return r }
        return "AX" + r.split(separator: "_").map { $0.prefix(1).uppercased() + $0.dropFirst() }.joined()
    }
}
