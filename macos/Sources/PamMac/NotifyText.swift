// 系统通知里的打扰程度和标题组合（同 Android Notifier.Kind，bugs-0.3.9.1 M13）：
// - 文字：Core 给成品，端上只显示——bot_message 的 notify_body（正文）、notify_title（条目标题）、label.text（标签行）；
//   审批通知的 notify.title / notify.body 在 AppState.showApproval 里直接用。端上不再清洗 Markdown / 内部 id / 时区名，也不再自己挑用哪段。
// - 打扰程度：审批、到点提醒、主动结果、定时任务结果弹横幅并响；聊天回复（source=reply 等）只进通知中心、不响、不弹横幅。
// 纯逻辑，只依赖 Foundation。测试：bash macos/scripts/test_notify.sh
import Foundation

enum NotifyText {
    /// 标题里的会话名：旁聊标题常是第一句话，留出「提醒 · 」后横幅一行放得下（版面上限，不是清洗）
    static let convMax = 24

    /// bot_message 归哪一类：notify_kind=reminder 是到点提醒；其余按 source
    enum Kind: Equatable { case reminder, task, proactive, reply }

    static func kind(source: String?, notifyKind: String?) -> Kind {
        if notifyKind == "reminder" { return .reminder }
        switch source {
        case "task": return .task
        case "proactive": return .proactive
        default: return .reply
        }
    }

    /// 聊天回复不打扰：只进通知中心，不弹横幅、不响
    static func quiet(_ k: Kind) -> Bool { k == .reply }

    private static func nonEmpty(_ s: String?) -> String? {
        guard let t = s?.trimmingCharacters(in: .whitespacesAndNewlines), !t.isEmpty else { return nil }
        return t
    }

    private static func fit(_ s: String?, _ max: Int) -> String? {
        nonEmpty(s).map { $0.count <= max ? $0 : String($0.prefix(max - 1)) + "…" }
    }

    /// 一条 bot_message 的通知文字。标题「类别 · 会话名」：category 是到点提醒「提醒」、定时任务结果「定时任务」，聊天回复和主动结果没有类别；
    /// conversation 是旁聊标题，主聊天是助理名字。这一条的标题（notify_title）放副标题，标题为空时它升为标题；到点提醒不要条目标题，免得又冒出任务名。
    /// label：Core 给的标签那一行（bot_message.label.text，「哪一类 · 哪一件 · 状态」）。有它就整行当标题，不再拼类别和会话名；条目标题已经在这一行里的不再放副标题。
    /// 正文是 Core 的 notify_body 成品，原样显示（没有就空）
    static func note(kind: Kind, category: String = "", conversation: String, notifyTitle: String?, notifyBody: String?, label: String? = nil) -> (title: String, subtitle: String, body: String) {
        let body = notifyBody ?? ""
        let item = kind == .reminder ? nil : nonEmpty(notifyTitle)
        let lab = nonEmpty(label)
        let parts = lab.map { [$0] } ?? [category.trimmingCharacters(in: .whitespacesAndNewlines), fit(conversation, convMax) ?? ""].filter { !$0.isEmpty }
        let head = parts.joined(separator: " · ")
        if head.isEmpty { return (item ?? "", "", body) }
        return (head, item.map { parts.contains($0) || $0 == head || (lab != nil && head.contains($0)) } == true ? "" : item ?? "", body)
    }
}

/// Core 的站外通知判定在本机怎么照做（docs/design/push.md、proto/CONTRACT.md「站外通知」）：推不推、属于哪类由 Core 盖在事件的 push 字段上，
/// 端上只再管一件事：Familiar 在前台就不弹（你要的提醒只有正看着那个会话才不弹）。本机自己发起的通知（权限、确认）看 push.settings 里那类开没开。
enum PushGate {
    static let classesKey = "push_classes"
    static let all = ["blocked", "asked", "urgent"]

    enum Stamp: Equatable { case legacy, off, on(cls: String, alert: Bool) }

    /// 没有 push 键 = 旧 Core（按旧规则）；push 为 null = 只在站内
    static func stamp(_ p: [String: Any]) -> Stamp {
        guard p.keys.contains("push") else { return .legacy }
        guard let o = p["push"] as? [String: Any], let cls = o["cls"] as? String else { return .off }
        return .on(cls: cls, alert: o["alert"] as? Bool ?? true)
    }

    static func showNow(cls: String, foreground: Bool, viewing: Bool) -> Bool { cls == "security" || !(foreground && (cls != "asked" || viewing)) }  // 登录安全通知在前台也弹

    /// push.key：这件事的去重键，真弹出来了用它报 push.shown（旧 Core 不带）
    static func key(_ p: [String: Any]) -> String? { (p["push"] as? [String: Any])?["key"] as? String }

    /// 响到什么程度按 Core 给的类（同 Android Notifier.Kind.forLevel）：blocked 审批级、asked 提醒级，都弹横幅加声音；
    /// 其余（urgent、旧 Core 没盖戳）按来源，聊天回复只进通知中心。来源只决定标题
    static func loud(cls: String?, kind: NotifyText.Kind) -> Bool { cls == "blocked" || cls == "asked" || !NotifyText.quiet(kind) }

    /// 断线超过这么久再连上，补推来的事件只弹还在等他点头的（blocked）
    static let longOfflineMs: Double = 600_000

    /// 这条是离线超过 10 分钟后重连补推来的：只有卡在你身上的还弹，到点提醒、任务结果、主动消息不补、不汇总。
    /// 「补推来的」按 seq 判：seq ≤ hello_ok.seq（连上那一刻 Core 的最大 seq）。不拿事件的 ts_ms（Core 钟）比本机钟（r2 S20-F1）。
    /// 用例：proto/vectors/notify_replay.json（同 web notifyPrefs.ts、Android PushGate）
    static func replaySkips(seq: Int, helloSeq: Int, offlineMs: Double, cls: String?) -> Bool {
        offlineMs > longOfflineMs && seq > 0 && seq <= helloSeq && cls != "blocked" && cls != "security"
    }

    /// 没存过（旧 Core、还没连上过）= 三类都推
    static func classes(_ d: UserDefaults = .standard) -> [String] {
        d.string(forKey: classesKey).map { $0.split(separator: ",").map(String.init).filter(all.contains) } ?? all
    }

    static func pushes(_ cls: String, _ d: UserDefaults = .standard) -> Bool { classes(d).contains(cls) }

    /// push.settings 的返回 / push.settings.updated 的 payload
    static func save(_ s: [String: Any], _ d: UserDefaults = .standard) {
        if let cs = s["classes"] as? [String] { d.set(cs.joined(separator: ","), forKey: classesKey) }
    }
}
