// 读屏和找控件的纯逻辑（只依赖 Foundation + CoreGraphics 的几何类型，可单独编译测试：macos/scripts/test_screen_model.sh）。
// 无障碍树先由 ScreenReader 摊平成 UIElement 列表，这里负责：按文字找控件并排序、把元素压成给模型看的短大纲、
// 从 AppleScript / JXA 原文里认出要操作的 App（被屏蔽的 App 判断用）。
import CoreGraphics
import Foundation

struct UIElement {
    var role: String
    var subrole = ""
    var title = ""
    var value = ""
    var desc = ""
    var placeholder = ""
    var identifier = ""
    var frame: CGRect? = nil
    var enabled = true
    var focused = false
    var depth = 0
    /// 密码框（AXSecureTextField）：内容不读，交给用户输
    var secure = false

    /// 给人看的名字：标题 > 说明 > 占位 > 值
    var label: String {
        for s in [title, desc, placeholder] where !s.isEmpty { return s }
        return value.count <= 80 ? value : String(value.prefix(80)) + "…"
    }

    var center: CGPoint? { frame.map { CGPoint(x: $0.midX.rounded(), y: $0.midY.rounded()) } }

    /// 能点、能输入、能选的控件
    var interactive: Bool { ScreenModel.interactiveRoles.contains(role) }

    func dict(index: Int? = nil) -> [String: Any] {
        var d: [String: Any] = ["role": role]
        if let index { d["index"] = index }
        if !subrole.isEmpty { d["subrole"] = subrole }
        if !title.isEmpty { d["title"] = title }
        if !desc.isEmpty { d["description"] = desc }
        if !placeholder.isEmpty { d["placeholder"] = placeholder }
        if !value.isEmpty { d["value"] = value.count <= 500 ? value : String(value.prefix(500)) + "…" }
        if !identifier.isEmpty { d["identifier"] = identifier }
        if secure { d["password_field"] = true }
        if let f = frame {
            d["frame"] = ["x": Int(f.minX.rounded()), "y": Int(f.minY.rounded()), "width": Int(f.width.rounded()), "height": Int(f.height.rounded())]
            if let c = center { d["x"] = Int(c.x); d["y"] = Int(c.y) }
        }
        if !enabled { d["enabled"] = false }
        if focused { d["focused"] = true }
        return d
    }
}

enum ScreenModel {
    static let interactiveRoles: Set<String> = [
        "AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXMenuItem", "AXMenuBarItem",
        "AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSlider", "AXIncrementor", "AXLink", "AXTab",
        "AXDisclosureTriangle", "AXCell", "AXRow", "AXSwitch", "AXSegmentedControl", "AXColorWell", "AXDateField",
    ]
    /// 只是容器、自己没字的角色：大纲里不单独列
    static let containerRoles: Set<String> = ["AXGroup", "AXScrollArea", "AXSplitGroup", "AXLayoutArea", "AXLayoutItem", "AXUnknown", "AXSplitter"]

    private static func fold(_ s: String) -> String {
        s.folding(options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive], locale: nil)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// 匹配分：完全相等 100、前缀 70、包含 40（标题和说明比值和 id 高一点）；不匹配 0。可点的控件 +10，禁用的 -30，没坐标的 -50
    static func score(_ e: UIElement, text: String, role: String? = nil) -> Int {
        let q = fold(text)
        guard !q.isEmpty else { return 0 }
        if let r = role, !r.isEmpty {
            let want = r.hasPrefix("AX") ? r : "AX" + r.prefix(1).uppercased() + r.dropFirst()
            guard fold(e.role) == fold(want) || fold(e.subrole) == fold(want) else { return 0 }
        }
        var best = 0
        for (s, bonus) in [(e.title, 5), (e.desc, 5), (e.placeholder, 3), (e.value, 0), (e.identifier, 0)] where !s.isEmpty {
            let f = fold(s)
            let base = f == q ? 100 : f.hasPrefix(q) ? 70 : f.contains(q) ? 40 : 0
            if base > 0 { best = max(best, base + bonus) }
        }
        guard best > 0 else { return 0 }
        if e.interactive { best += 10 }
        if !e.enabled { best -= 30 }
        if e.frame == nil { best -= 50 }
        return max(best, 1)
    }

    /// 按分数从高到低，同分时先上后左（阅读顺序）
    static func find(_ elements: [UIElement], text: String, role: String? = nil, limit: Int = 10) -> [(UIElement, Int)] {
        let hits = elements.compactMap { e -> (UIElement, Int)? in
            let s = score(e, text: text, role: role)
            return s > 0 ? (e, s) : nil
        }
        return Array(hits.sorted { a, b in
            if a.1 != b.1 { return a.1 > b.1 }
            let fa = a.0.frame ?? .zero, fb = b.0.frame ?? .zero
            return fa.minY != fb.minY ? fa.minY < fb.minY : fa.minX < fb.minX
        }.prefix(max(1, limit)))
    }

    /// 值得给模型看的元素：可交互的，或者自己带字、不是纯容器的
    static func meaningful(_ e: UIElement) -> Bool {
        if e.interactive { return true }
        if containerRoles.contains(e.role) { return !e.title.isEmpty || !e.desc.isEmpty }
        return !e.label.isEmpty
    }

    /// 给模型看的短大纲：一行一个元素「[序号] 角色 "名字" = 值 @(x,y)」，按深度缩进；最多 maxLines 行
    static func outline(_ elements: [UIElement], maxLines: Int = 400) -> (lines: [String], kept: [UIElement], truncated: Bool) {
        var lines: [String] = [], kept: [UIElement] = []
        for e in elements where meaningful(e) {
            if lines.count >= maxLines { return (lines, kept, true) }
            let indent = String(repeating: "  ", count: min(e.depth, 12))
            var s = "\(indent)[\(kept.count)] \(e.role.hasPrefix("AX") ? String(e.role.dropFirst(2)) : e.role)"
            let name = e.label
            if !name.isEmpty { s += " \"\(name.replacingOccurrences(of: "\n", with: " "))\"" }
            if !e.value.isEmpty, e.value != name, e.value.count <= 80 { s += " = \(e.value.replacingOccurrences(of: "\n", with: " "))" }
            if let c = e.center { s += " @(\(Int(c.x)),\(Int(c.y)))" }
            if !e.enabled { s += " (disabled)" }
            if e.focused { s += " (focused)" }
            lines.append(s)
            kept.append(e)
        }
        return (lines, kept, false)
    }

    /// 菜单栏右侧状态项（NSStatusItem）是否被刘海挡住：刘海屏上状态项太多时，系统把放不下的排到刘海底下，标题读得到、用户看不见。
    /// notchLeft / notchRight 是刘海左右边缘的全局 x（NSScreen.auxiliaryTopLeftArea.maxX / auxiliaryTopRightArea.minX）；没有刘海给 nil
    static func hiddenByNotch(_ frame: CGRect, notchLeft: CGFloat?, notchRight: CGFloat?) -> Bool {
        guard let l = notchLeft, let r = notchRight, r > l else { return false }
        return frame.maxX > l && frame.minX < r
    }

    /// 状态项给模型看的行：「状态项 "标题" @(x,y)」，被刘海挡住的标出来
    static func extrasLines(_ items: [UIElement], notchLeft: CGFloat?, notchRight: CGFloat?) -> [String] {
        items.map { e in
            var s = "MenuExtra \"\(e.label.replacingOccurrences(of: "\n", with: " "))\""
            if let c = e.center { s += " @(\(Int(c.x)),\(Int(c.y)))" }
            if let f = e.frame, hiddenByNotch(f, notchLeft: notchLeft, notchRight: notchRight) { s += " (hidden_by_notch)" }
            return s
        }
    }

    /// AppleScript / JXA 原文里点名的 App：tell application "X"、application "X"、Application("X")、Application('X')、app "X"。
    /// 认不出 id 写法（application id "com.x"）之外的变量写法，属尽力而为
    static func scriptApps(_ script: String) -> [String] {
        let patterns = [
            #"(?i)\bapplication\s+id\s+"([^"]+)""#,
            #"(?i)\b(?:tell\s+)?(?:application|app)\s+"([^"]+)""#,
            #"(?i)\bApplication\(\s*["']([^"']+)["']\s*\)"#,
        ]
        var out: [String] = []
        for p in patterns {
            guard let re = try? NSRegularExpression(pattern: p) else { continue }
            let ns = script as NSString
            for m in re.matches(in: script, range: NSRange(location: 0, length: ns.length)) where m.numberOfRanges > 1 {
                let s = ns.substring(with: m.range(at: 1))
                if !out.contains(s) { out.append(s) }
            }
        }
        return out
    }

    /// 被屏蔽的 App 判断：名字或 bundle id 不分大小写相等即命中
    static func appBlocked(_ name: String?, bundleID: String? = nil, in blocked: [String]) -> String? {
        let cands = [name, bundleID].compactMap { $0 }.map(fold).filter { !$0.isEmpty }
        return blocked.first { b in cands.contains(fold(b)) }
    }

    /// 截图尺寸：按 points 出图，宽超过 maxWidth 时等比缩小；回 (宽, 高, 每像素多少 points)
    static func scaledSize(points: CGSize, maxWidth: Int) -> (Int, Int, Double) {
        let pw = max(1, points.width), ph = max(1, points.height)
        let shrink = pw > CGFloat(maxWidth) ? CGFloat(maxWidth) / pw : 1
        let w = max(1, Int((pw * shrink).rounded())), h = max(1, Int((ph * shrink).rounded()))
        return (w, h, Double((1 / shrink * 1000).rounded() / 1000))
    }

    /// computer.type 的输入分段：每段不超过 limit 个 UTF-16 单元，不拆字符（emoji、组合字符）
    static func typeChunks(_ text: String, limit: Int = 20) -> [String] {
        var out: [String] = [], cur = ""
        for ch in text {
            if !cur.isEmpty, cur.utf16.count + String(ch).utf16.count > limit { out.append(cur); cur = "" }
            cur.append(ch)
        }
        if !cur.isEmpty { out.append(cur) }
        return out
    }
}
