// 截图引擎一步的动作（契约「手机操作器」phone.vision.step 的 action：Core 解析好的 Mika 动作 JSON，坐标是截图上的 0–999）。
// 照安卓 hands/mika/MikaAction.kt 的截图模式那一部分：iPhone 只走截图引擎，不认元素编号、连做几步、要看截图这几样。纯 Swift。
import Foundation

enum PhoneAction: Equatable {
    case tap(x: Int, y: Int, label: String, long: Bool)
    /// [x]/[y] 给了就先点那个框再输；[enter] 输完回车
    case type(text: String, enter: Bool, x: Int?, y: Int?)
    /// [direction] 是想看的内容在哪边：down 看下面的
    case scroll(direction: String)
    case swipe(x1: Int, y1: Int, x2: Int, y2: Int)
    case back
    case home
    case openApp(String)
    case openLink(String)
    case wait(ms: Int)
    case done(answer: String)
    case askUser(question: String, options: [String])
    case handToUser(reason: String)
    case infeasible(reason: String)

    static let maxOptions = 5
    private static let directions: Set<String> = ["up", "down", "left", "right"]

    /// 给循环检测和轨迹用的一句话，同一动作同一写法
    var describe: String {
        switch self {
        case let .tap(x, y, label, long): return (long ? "长按 " : "点 ") + "(\(x),\(y))" + (label.isEmpty ? "" : " 「\(label)」")
        case let .type(text, enter, x, y):
            let at = x != nil && y != nil ? "(\(x!),\(y!))" : "焦点框"
            return "输入 \(at) 「\(String(text.prefix(40)))」" + (enter ? " 回车" : "")
        case let .scroll(d): return "滚动 \(d)"
        case let .swipe(x1, y1, x2, y2): return "滑动 (\(x1),\(y1))→(\(x2),\(y2))"
        case .back: return "返回"
        case .home: return "回桌面"
        case let .openApp(a): return "打开 App 「\(a)」"
        case let .openLink(u): return "打开链接 「\(String(u.prefix(60)))」"
        case let .wait(ms): return "等 \(ms) ms"
        case .done: return "完成"
        case .askUser: return "问用户"
        case .handToUser: return "交给用户"
        case .infeasible: return "做不到"
        }
    }

    /// 给用户看的说法（任务卡、结果）：不带坐标和 up / down
    var said: String {
        switch self {
        case let .tap(_, _, label, long): return (long ? "长按" : "点") + (label.isEmpty ? "屏幕" : "「\(String(label.prefix(20)))」")
        case .type: return "输入文字"
        case let .scroll(d): return ["up": "往上翻", "left": "往左翻", "right": "往右翻"][d] ?? "往下翻"
        case .swipe: return "滑动屏幕"
        case .wait: return "等页面加载"
        default: return describe
        }
    }

    var touches: Bool {
        switch self {
        case .tap, .type, .scroll, .swipe: return true
        default: return false
        }
    }

    /// Core 回的 action 对象；不认识或参数不对为 nil
    static func parse(_ o: [String: Any]?) -> PhoneAction? {
        guard let o, let name = (o["action"] as? String)?.lowercased() else { return nil }
        func s(_ k: String) -> String? { (o[k] as? String).flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 } }
        func i(_ k: String) -> Int? {
            if let n = o[k] as? NSNumber { return n.intValue }
            if let t = o[k] as? String, let d = Double(t) { return Int(d) }
            return nil
        }
        func coord(_ k: String) -> Int? { i(k).flatMap { (0...999).contains($0) ? $0 : nil } }
        func flag(_ k: String) -> Bool { (o[k] as? Bool) ?? (o[k] as? NSNumber)?.boolValue ?? false }
        switch name {
        case "tap", "click", "long_press":
            guard let x = coord("x"), let y = coord("y") else { return nil }
            return .tap(x: x, y: y, label: s("label") ?? "", long: name == "long_press" || flag("long"))
        case "type", "type_text", "input":
            guard let text = o["text"] as? String, !text.isEmpty else { return nil }
            let x = coord("x"), y = coord("y")
            return .type(text: text, enter: flag("enter"), x: y == nil ? nil : x, y: x == nil ? nil : y)
        case "scroll":
            let d = (s("direction") ?? "down").lowercased()
            return directions.contains(d) ? .scroll(direction: d) : nil
        case "swipe":
            guard let x1 = coord("x1"), let y1 = coord("y1"), let x2 = coord("x2"), let y2 = coord("y2") else { return nil }
            return .swipe(x1: x1, y1: y1, x2: x2, y2: y2)
        case "back": return .back
        case "home": return .home
        case "open_app", "launch_app": return (s("app") ?? s("package")).map { .openApp($0) }
        case "open_link": return (s("uri") ?? s("url")).map { .openLink($0) }
        case "wait": return .wait(ms: min(5_000, max(200, i("ms") ?? (i("seconds") ?? 1) * 1000)))
        case "done", "finish": return .done(answer: s("answer") ?? s("result") ?? "")
        case "ask_user":
            guard let q = s("question") else { return nil }
            var seen = Set<String>()
            let all = ((o["options"] as? [Any]) ?? []).compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespaces) }
                .map { String($0.prefix(40)) }.filter { !$0.isEmpty && seen.insert($0).inserted }.prefix(maxOptions)
            return .askUser(question: q, options: all.count >= 2 ? Array(all) : [])
        case "hand_to_user", "handoff": return .handToUser(reason: s("reason") ?? "这一步要你自己在手机上操作")
        case "infeasible": return .infeasible(reason: s("reason") ?? "")
        default: return nil
        }
    }
}
