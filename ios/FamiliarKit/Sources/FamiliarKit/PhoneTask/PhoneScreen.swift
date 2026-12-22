// iPhone 操控版截图引擎看到的一屏，和截图、读屏、手势之间的换算（契约「手机操作器」iPhone 段）。纯 Swift，操控版的 Node 层把自动化层的读屏结果填进来。
// 坐标：模型用截图上的 0–999；屏幕用点（pt）。
import CoreGraphics
import Foundation

struct PhoneElement: Equatable {
    var ref: Int
    /// Button、Cell、StaticText、TextField、SecureTextField、SearchField、NavigationBar、Alert…（去掉 XCUIElementType 前缀）
    var type: String
    var label: String
    var identifier: String = ""
    var frame: CGRect
    var clickable: Bool = true

    var center: CGPoint { CGPoint(x: frame.midX, y: frame.midY) }
    var secure: Bool { type == "SecureTextField" }
}

struct PhoneView {
    /// 发给模型的 JPEG（base64）及其像素尺寸；截不到为 nil，原因在 [error]
    var jpegB64: String?
    var imageW = 0
    var imageH = 0
    /// 屏幕点大小
    var size: CGSize
    /// 缩略灰度格（0–255，按行存），判断界面变没变、是不是全黑
    var grid: [Int] = []
    var bundleID: String?
    var appName: String?
    var elements: [PhoneElement] = []
    var focused: PhoneElement?
    var locked = false
    var error: String?

    static let springboard = "com.apple.springboard"

    /// 系统弹出的确认框（权限、「想要打开」…）：在桌面进程里、有 Alert
    var systemAlert: Bool { bundleID == Self.springboard && elements.contains { $0.type == "Alert" } }
}

enum PhoneGeometry {
    static func point(_ x: Int, _ y: Int, in size: CGSize) -> CGPoint {
        CGPoint(x: (Double(x) + 0.5) / 1000 * size.width, y: (Double(y) + 0.5) / 1000 * size.height)
    }

    static func grid(_ p: CGPoint, in size: CGSize) -> (Int, Int) {
        func n(_ v: Double, _ total: Double) -> Int { total <= 0 ? 0 : min(999, max(0, Int(v / total * 1000))) }
        return (n(p.x, size.width), n(p.y, size.height))
    }

    /// 读屏元素表，同安卓 ScreenText.render 一行一个：`@e3 Button "搜索" (500,50)`，中心点为 0–999；超出 [maxChars] 截断并写剩几个
    static func nodes(_ v: PhoneView, maxChars: Int = 1200) -> String {
        let lines = v.elements.filter { !$0.label.isEmpty || $0.clickable }.map { e -> String in
            let (x, y) = grid(e.center, in: v.size)
            let name = e.label.isEmpty ? "" : " \"\(e.label.replacingOccurrences(of: "\n", with: " "))\""
            return "@e\(e.ref) \(e.type)\(name) (\(x),\(y))"
        }
        var out = ""
        var shown = 0
        for l in lines {
            let left = lines.count - shown - 1
            let reserve = left > 0 ? footer(left).count + 1 : 0
            if out.count + l.count + 1 + reserve > maxChars { break }
            out += l + "\n"
            shown += 1
        }
        if shown < lines.count { out += footer(lines.count - shown) }
        return String(out.trimmingCharacters(in: .newlines).prefix(maxChars))
    }

    private static func footer(_ n: Int) -> String { "…\(n) more nodes not shown; scroll or narrow the range" }

    enum Gesture: Equatable {
        case tap(CGPoint)
        case swipe(from: CGPoint, to: CGPoint)
    }

    private static let backWords = ["back", "返回", "后退", "上一页"]

    /// 导航栏左上角的返回按钮：Button，中心在屏幕上方 15%、左边 30% 以内，文字是「返回 / Back」，或在导航栏里最靠左的那个（iOS 常写上一页的标题）
    static func backButton(_ v: PhoneView) -> PhoneElement? {
        let h = v.size.height, w = v.size.width
        let near = v.elements.filter { $0.type == "Button" && $0.clickable && $0.center.y < h * 0.15 && $0.center.x < w * 0.3 }
        if let named = near.first(where: { e in backWords.contains { (e.label + " " + e.identifier).lowercased().contains($0) } }) { return named }
        guard let bar = v.elements.first(where: { $0.type == "NavigationBar" })?.frame else { return nil }
        return near.filter { bar.contains($0.center) }.min { $0.frame.minX < $1.frame.minX }
    }

    /// iPhone 没有系统返回键：点返回按钮，没有就从左边缘往右滑
    static func back(_ v: PhoneView) -> Gesture {
        if let b = backButton(v) { return .tap(b.center) }
        let y = v.size.height * 0.5
        return .swipe(from: CGPoint(x: 2, y: y), to: CGPoint(x: v.size.width * 0.7, y: y))
    }

    /// 截图模式的 scroll 一律换成屏幕中部的滑动（同安卓 VisionLoop.scrollSwipe）：看下面的内容 = 手指往上划
    static func scroll(_ direction: String) -> (Int, Int, Int, Int) {
        switch direction {
        case "up": return (500, 300, 500, 720)
        case "right": return (800, 500, 200, 500)
        case "left": return (200, 500, 800, 500)
        default: return (500, 720, 500, 300)
        }
    }
}

/// 截图缩略灰度格的比较（同安卓 ScreenDiff）
enum ScreenGrid {
    static let cellDelta = 24
    static let minCells = 3

    static func changed(_ a: [Int], _ b: [Int]) -> Bool {
        if a.isEmpty || a.count != b.count { return true }
        return zip(a, b).filter { abs($0 - $1) > cellDelta }.count >= minCells
    }

    static func blank(_ g: [Int]) -> Bool { !g.isEmpty && (g.max() ?? 0) < 16 }

    static func digest(_ g: [Int]) -> Int64 { g.reduce(Int64(1125899906842597)) { $0 &* 31 &+ Int64($1 >> 4) } }
}

/// 几页之间来回转圈（同安卓 PageBounce）：最近的动作是同一圈（2–8 步，含返回 / 回桌面 / 打开 App）连着重复超过 [max] 圈就停
final class PageBounce {
    static let maxCycle = 8
    private let max: Int
    private var sigs: [String] = []
    private var descs: [String] = []

    init(_ max: Int) { self.max = max }

    func reset() { sigs.removeAll(); descs.removeAll() }

    func add(_ a: PhoneAction) -> String? {
        guard max > 0, let sig = Self.sig(a) else { return nil }
        sigs.append(sig)
        descs.append(a.describe)
        let keep = Self.maxCycle * (max + 1)
        if sigs.count > keep { sigs.removeFirst(); descs.removeFirst() }
        for len in 2...Self.maxCycle {
            let need = len * (max + 1)
            if sigs.count < need { break }
            let tail = Array(sigs.suffix(need))
            let loop = Array(tail.prefix(len))
            if !loop.contains(where: Self.returns) || Set(loop).count < 2 { continue }
            if tail.indices.allSatisfy({ tail[$0] == loop[$0 % len] }) {
                return Self.message(descs.suffix(len).joined(separator: " → "), max + 1)
            }
        }
        return nil
    }

    static func message(_ path: String, _ rounds: Int) -> String {
        "在几页之间来回了 \(rounds) 圈（\(path)），停下了。任务里的几个目标多半互相冲突（比如要停在某一页，又要去另一页看），请说先做哪个、停在哪一页。"
    }

    private static func returns(_ s: String) -> Bool { s == "back" || s == "home" || s.hasPrefix("open:") }

    static func sig(_ a: PhoneAction) -> String? {
        switch a {
        case .wait: return nil
        case let .tap(x, y, label, _): return "tap:\(label.trimmingCharacters(in: .whitespaces))::\(x / 50),\(y / 50)"
        case .back: return "back"
        case .home: return "home"
        case let .openApp(n): return "open:\(n)"
        case let .openLink(u): return "open:\(u)"
        case let .scroll(d): return "scroll:\(d)"
        case let .swipe(x1, y1, x2, y2): return "swipe:\(x1 / 50),\(y1 / 50),\(x2 / 50),\(y2 / 50)"
        case let .type(t, _, _, _): return "type:\(t)"
        default: return a.describe
        }
    }
}

/// 卡住判定（同安卓 StallClock）：从上一次界面变了算起 5 分钟没进展就收；等用户、等审批的时间不算
final class StallClock {
    static let limit: TimeInterval = 5 * 60
    static let retries = 2
    private let now: () -> Date
    private var from: Date

    init(now: @escaping () -> Date = Date.init) { self.now = now; from = now() }

    func moved() { from = now() }
    func credit(_ s: TimeInterval) { if s > 0 { from = from.addingTimeInterval(s) } }
    var stalled: Bool { now().timeIntervalSince(from) >= Self.limit }

    func excluding<T>(_ body: () async throws -> T) async rethrows -> T {
        let t0 = now()
        defer { credit(now().timeIntervalSince(t0)) }
        return try await body()
    }

    static func stuckLine(_ where_: String?, _ step: Int, _ last: String?) -> String {
        "在" + (where_.map { "「\($0)」" } ?? "这一页") + "卡了 \(Int(limit / 60)) 分钟没有进展，我先收了（停在第 \(step) 步"
            + (last.flatMap { $0.isEmpty ? nil : "，最后一下是「\(String($0.prefix(60)))」" } ?? "") + "）"
    }

    static func retryLine(_ where_: String?, _ step: Int, _ why: String) -> String {
        "卡在第 \(step) 步" + (where_.map { "（\($0)）" } ?? "") + "：重试了 \(retries) 次仍不行，\(why.trimmingCharacters(in: CharacterSet(charactersIn: "。")))"
    }

    static func retrying(_ n: Int) -> String { "这一下没成，正在重试（第 \(n)/\(retries) 次）" }
}

/// 报给 Core 的 permissions.phone_control（契约「手机操作器」iPhone 段；Core 的 phone_use.IOS_CONTROL 每个值一句事实）
enum PhoneControl {
    /// 自动化层的状态，去掉私有细节（操控版 Node 层从 AutomationStatus 换过来）
    enum Automation: Equatable {
        case usable            // 会话开着，或关着、下一次调用自动开
        case waitingForPasscode, passcodeDeclined, openFamiliarFirst
        case imageMissing, automationRefused
        case unsupported       // 系统太旧、iOS 27 那条路还没做、私有接口对不上
        case failed
    }

    /// [link]：接通层报的（unpaired / developer_off / not_running / no_image / ready），没有为 nil
    static func state(locked: Bool, automation: Automation, link: String?) -> String {
        if let l = link, l != "ready" { return l }
        switch automation {
        case .unsupported: return "unsupported"
        case .imageMissing: return "no_image"
        case .automationRefused: return "automation_off"
        case .waitingForPasscode, .passcodeDeclined: return "passcode"
        case .openFamiliarFirst: return "open_familiar"
        case .failed: return "not_running"
        case .usable: return locked ? "locked" : "ready"
        }
    }
}
