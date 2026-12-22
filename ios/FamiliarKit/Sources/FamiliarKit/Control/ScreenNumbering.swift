// Adapted from Poki <https://github.com/JosssphZhou/poki> @ 291a904c42930b7b6a5efd3e92235ce97ca07349:
// native/ios/PokiCore/Sources/PokiCore/Screen.swift (flattenXML, listable), Layout.swift (lean, isCollapsed),
// Computer.swift (numbers that stay, screen_changed).
// Copyright (c) 2026 Joseph Zhou and contributors. Licensed under AGPL-3.0-only; see THIRD_PARTY_NOTICES.md.
// Familiar 的改动：元素带 enabled / selected / focused（InProcess.m 的 XML 多给这三个属性）；编号和前后屏比较从
// Computer.read 里拆成独立的 ScreenNumbering，输出 ScreenControl 而不是给模型的文字行。
import CoreGraphics
import Foundation
#if canImport(FoundationXML)
import FoundationXML
#endif

enum SourceXML {
    /// InProcess.m 的 sourceXML（WebDriverAgent 的 XML 源码格式）摊平成元素列表；外层 AppiumAUT 不算，
    /// 根（Application）不列，只列有大小的。返回根的 label（App 名）。
    static func parse(_ data: Data) -> (elements: [ScreenElement], rootLabel: String?)? {
        final class Walker: NSObject, XMLParserDelegate {
            var out: [ScreenElement] = []
            var counter = 0
            var open: [Int?] = []
            var depth = -1
            var rootLabel: String?
            var failed = false
            func parser(_ parser: XMLParser, didStartElement name: String, namespaceURI: String?, qualifiedName: String?, attributes a: [String: String]) {
                guard name != "AppiumAUT" else { return }
                depth += 1
                counter += 1
                let place = counter
                let frame = CGRect(x: Double(a["x"] ?? "") ?? 0, y: Double(a["y"] ?? "") ?? 0, width: Double(a["width"] ?? "") ?? 0, height: Double(a["height"] ?? "") ?? 0)
                if depth == 0 { rootLabel = a["label"] ?? a["name"] }
                var index: Int?
                if depth > 0, frame.width > 0, frame.height > 0 {
                    let type = name.replacingOccurrences(of: "XCUIElementType", with: "")
                    let id = a["name"]
                    index = out.count
                    out.append(ScreenElement(type: type, label: a["label"] ?? id, value: a["value"], identifier: id, frame: frame,
                                             enabled: a["enabled"] != "false", selected: a["selected"] == "true", focused: a["focused"] == "true",
                                             depth: depth, node: place, end: place))
                }
                open.append(index)
            }
            func parser(_ parser: XMLParser, didEndElement name: String, namespaceURI: String?, qualifiedName: String?) {
                guard name != "AppiumAUT" else { return }
                if let index = open.removeLast() { out[index].end = counter }
                depth -= 1
            }
            func parser(_ parser: XMLParser, parseErrorOccurred error: Error) { failed = true }
        }
        let walker = Walker()
        let parser = XMLParser(data: data)
        parser.delegate = walker
        parser.parse()
        guard !walker.failed || !walker.out.isEmpty else { return nil }
        return (walker.out, walker.rootLabel)
    }
}

enum ScreenLayout {
    /// 值得列的：同一个元素重复两次（同类型、同字、同位置，微信里见过）只列一次；没字的不列（网页视图除外，
    /// 它的内容常常晚到树里）；整个在屏幕外的不列；灵动岛（顶部 64 点、宽度中间一半）不列，点那里会打开 Familiar。
    static func listable(_ elements: [ScreenElement], screen: CGSize) -> [ScreenElement] {
        var seen = Set<String>()
        return elements.filter { e in
            let f = e.frame
            let key = "\(e.type)|\(e.text)|\(Int(f.minX))|\(Int(f.minY))|\(Int(f.width))|\(Int(f.height))"
            guard seen.insert(key).inserted else { return false }
            guard !e.text.isEmpty || (e.type == "WebView" && f.height >= 40) else { return false }
            guard f.maxX > 0, f.maxY > 0, f.minX < screen.width, f.minY < screen.height else { return false }
            let centre = f.midX
            if f.maxY <= 64, centre > screen.width / 4, centre < screen.width * 3 / 4, screen.width < 1000 { return false }
            return true
        }
    }

    static let textOnlyTypes: Set<String> = ["StaticText", "Other", "Group", "TextView"]
    static let holderTypes: Set<String> = ["Other", "Group", "Window", "ScrollView", "Table", "CollectionView"]

    static func isScrollBar(_ e: ScreenElement) -> Bool {
        if e.type == "ScrollBar" { return true }
        return e.type == "Other" && min(e.frame.width, e.frame.height) <= 12 && e.text.lowercased().contains("scroll bar")
    }

    /// 去掉重复：滚动条、外面那层已经说过的字（一条帖子的全文，然后是它的每一行）、和里面的按钮说一样话的容器。
    static func lean(_ elements: [ScreenElement]) -> [ScreenElement] {
        let items = elements.filter { !isScrollBar($0) }
        var drop = Set<Int>()
        var around: [Int] = []
        for (i, e) in items.enumerated() {
            while let last = around.last, !items[last].contains(e) { around.removeLast() }
            for a in around.reversed() {
                let outer = items[a]
                if textOnlyTypes.contains(e.type), outer.text.contains(e.text) { drop.insert(i); break }
                if holderTypes.contains(outer.type), !textOnlyTypes.contains(e.type), outer.text == e.text { drop.insert(a) }
            }
            around.append(i)
        }
        return items.enumerated().filter { !drop.contains($0.offset) }.map(\.element)
    }

    /// 字很多、里面却没列出任何有字的元素：App 把整条内容收成了一个元素。
    static func isCollapsed(_ e: ScreenElement, in all: [ScreenElement]) -> Bool {
        guard !e.fromPicture, e.text.count >= 60 || e.type == "WebView", e.frame.height >= 40,
              !["StaticText", "TextView", "TextField", "SecureTextField", "Keyboard"].contains(e.type) else { return false }
        return !all.contains { e.contains($0) && !$0.text.isEmpty }
    }
}

/// 编号保持稳定：上一次读屏还在的元素保留编号（先按同字同位置认，再按同字认，后者算「挪了」）；换了 App，
/// 或者旧编号能留下的不到这一屏的 30%，算新的一屏，从 1 重编。也记住上一屏，判断前后屏有没有变。
final class ScreenNumbering {
    private var listed: [(ref: Int, element: ScreenElement)] = []
    private var nextRef = 1
    private var lastBundle: String?
    private var lastTree: String?
    private var lastPicture: PictureSketch?

    func reset() {
        listed = []
        nextRef = 1
        lastBundle = nil
        lastTree = nil
        lastPicture = nil
    }

    struct Result {
        var controls: [ScreenControl]
        var renumbered: Bool
        var change: ScreenChange?
    }

    /// `shown`：这一屏要列的元素（listable + lean 之后，或识字来的）；`all`：整棵树（判断收起的元素用）。
    /// `treeRead` 为 false（树没读到，只有识字结果或什么都没有）时，旧编号不作废，下一次有树时接着比。
    func number(_ shown: [ScreenElement], all: [ScreenElement], bundleID: String?, treeRead: Bool, picture: PictureSketch?, screen: CGSize) -> Result {
        let tree = shown.filter { !$0.fromPicture }.map { "\($0.key)@\(Self.described($0.frame))" }.joined(separator: "\n")
        var change: ScreenChange?
        if treeRead, let before = lastTree {
            let pictureChanged: Bool? = picture.flatMap { now in lastPicture.map { now.differs(from: $0) } }
            var share: Double?, box: CGRect?
            if let now = picture, let last = lastPicture, let c = now.change(from: last) {
                share = c.share
                if c.share > 0 { box = CGRect(x: c.x * screen.width, y: c.y * screen.height, width: c.width * screen.width, height: c.height * screen.height) }
            }
            change = ScreenChange(elementsChanged: tree != before, pictureChanged: pictureChanged, pictureShare: share, pictureBox: box)
        }
        if treeRead { lastTree = tree }
        if let picture { lastPicture = picture }

        if !treeRead {
            // 树没读到：识字来的接着已有编号往后排，旧编号照留（Poki 这里会把下一个编号重置成 1，之后再读到树时新编号可能和留下的撞）
            nextRef = max(nextRef, (listed.map(\.ref).max() ?? 0) + 1)
            let controls: [ScreenControl] = shown.map { e in
                defer { nextRef += 1 }
                return ScreenControl(ref: nextRef, type: e.type, label: e.label, value: e.value, identifier: e.identifier, frame: e.frame,
                                     enabled: e.enabled, selected: e.selected, focused: e.focused, clickable: e.clickable,
                                     fromPicture: e.fromPicture, collapsed: false, mark: .new)
            }
            return Result(controls: controls, renumbered: false, change: nil)
        }
        let sameApp = bundleID == nil || bundleID == lastBundle
        let prior = listed
        var exact: [String: [Int]] = [:], loose: [String: [Int]] = [:]
        for (r, e) in prior where !e.fromPicture {
            exact["\(e.key)@\(Self.described(e.frame))", default: []].append(r)
            loose[e.key, default: []].append(r)
        }
        var used = Set<Int>(), moved = Set<Int>()
        var assigned = [Int?](repeating: nil, count: shown.count)
        for (i, e) in shown.enumerated() where !e.fromPicture {
            if let r = exact["\(e.key)@\(Self.described(e.frame))"]?.first(where: { !used.contains($0) }) { assigned[i] = r; used.insert(r) }
        }
        for (i, e) in shown.enumerated() where !e.fromPicture && assigned[i] == nil {
            if let r = loose[e.key]?.first(where: { !used.contains($0) }) { assigned[i] = r; used.insert(r); moved.insert(r) }
        }
        let fresh = prior.isEmpty || !sameApp || Double(used.count) < 0.3 * Double(max(1, shown.count))
        if fresh {
            assigned = [Int?](repeating: nil, count: shown.count)
            used = []
            moved = []
            nextRef = 1
        }
        for i in assigned.indices where assigned[i] == nil {
            assigned[i] = nextRef
            nextRef += 1
        }
        listed = shown.indices.map { (assigned[$0]!, shown[$0]) }
        if let bundleID { lastBundle = bundleID }
        let controls: [ScreenControl] = shown.indices.map { i in
            let e = shown[i], r = assigned[i]!
            let mark: ControlMark = fresh ? .new : used.contains(r) ? (moved.contains(r) ? .moved : .same) : .new
            return ScreenControl(ref: r, type: e.type, label: e.label, value: e.value, identifier: e.identifier, frame: e.frame,
                                 enabled: e.enabled, selected: e.selected, focused: e.focused, clickable: e.clickable,
                                 fromPicture: e.fromPicture, collapsed: ScreenLayout.isCollapsed(e, in: all), mark: mark)
        }
        return Result(controls: controls, renumbered: fresh && !prior.isEmpty, change: change)
    }

    /// 取整到点的 [x,y,w,h]
    static func described(_ f: CGRect) -> String {
        "[\([f.minX, f.minY, f.width, f.height].map { String(Int($0.rounded())) }.joined(separator: ","))]"
    }
}
