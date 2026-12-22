// 告知与同意（App Store 指南 5.1.1 / 5.1.2 / 5.1.3）：连服务器之前说清这台 iPhone 读到的内容和聊天发到哪，第一次读健康数据之前单独再问一次。
// 记录只存本机（UserDefaults）；文案改了实质内容就把 version 加一，旧的同意作废、重新问。
// 文案照隐私政策里核过的事实写（数据存在用户连接的服务器、服务器发给用户配置的模型服务、朋友分享的算力经官方中转、我们不存内容）。
import Foundation

enum ConsentLang {
    case zh, en
    static var current: ConsentLang { (Locale.preferredLanguages.first ?? "zh").lowercased().hasPrefix("zh") ? .zh : .en }
}

enum ConsentTopic: String, CaseIterable {
    /// 连服务器、读这台 iPhone 上的内容
    case data = "consent.data"
    /// 读「健康」App 的数据
    case health = "consent.health"

    var version: Int {
        switch self {
        case .data: return 1
        case .health: return 1
        }
    }
}

struct ConsentRecord: Codable, Equatable {
    var agreed: Bool
    var version: Int
    var at: Date
}

struct ConsentLedger {
    let defaults: UserDefaults

    /// 当前版本的记录；没问过或文案版本变了回 nil
    func record(_ t: ConsentTopic) -> ConsentRecord? {
        guard let data = defaults.data(forKey: t.rawValue), let r = try? JSONDecoder().decode(ConsentRecord.self, from: data), r.version == t.version else { return nil }
        return r
    }

    func agreed(_ t: ConsentTopic) -> Bool { record(t)?.agreed == true }
    func declined(_ t: ConsentTopic) -> Bool { record(t)?.agreed == false }

    func set(_ t: ConsentTopic, agreed: Bool, now: Date = Date()) {
        defaults.set(try? JSONEncoder().encode(ConsentRecord(agreed: agreed, version: t.version, at: now)), forKey: t.rawValue)
    }
}

enum ConsentCopy {
    struct Page: Equatable {
        var title: String
        var paragraphs: [String]
        var agree: String
        var decline: String
    }

    static func data(_ l: ConsentLang) -> Page {
        switch l {
        case .zh:
            return Page(title: "开始之前，先说清楚你的内容去哪", paragraphs: [
                "我是你自己那台 Familiar 服务器在这台 iPhone 上的窗口。你在这里和我的聊天，以及你允许我读的这台 iPhone 上的内容（日历、提醒事项、通讯录、位置、照片和截图里的文字等），都会发到你连接的那台服务器，存在那里。",
                "为了回答你、替你做事，那台服务器会把聊天和用得上的资料发给你在「设置 › 模型」里配置的模型服务。模型服务怎么处理这些内容，看它自己的隐私政策。用朋友分享的算力时，这些内容会经过我们的中转到朋友的服务器，中转不保存，朋友的服务器能看到。",
                "每一项都要你在系统弹窗里允许后我才读，随时可以在 iPhone 的「设置 › Familiar」里关掉。照片交不交给模型服务看、读不读健康数据，我会另外问你。",
                "我们（Familiar 的开发者）不保存你的聊天和这些内容。",
            ], agree: "同意并继续", decline: "不同意")
        case .en:
            return Page(title: "Before we start: where your content goes", paragraphs: [
                "I’m the window on this iPhone to your own Familiar server. Our chats here, and the content on this iPhone you let me read (calendar, reminders, contacts, location, text in photos and screenshots, and so on), are sent to the server you connect to and stored there.",
                "To answer you and get things done, that server sends the chat and the material it needs to the model service you set up in Settings › Models. How the model service handles it is governed by its own privacy policy. If you use compute a friend shared with you, this content goes through our relay to your friend’s server; the relay doesn’t keep it, and your friend’s server can see it.",
                "I only read each item after you allow it in the system prompt, and you can turn any of them off in iPhone Settings › Familiar. I’ll ask you separately before showing photos to the model service or reading health data.",
                "We, the developers of Familiar, don’t keep your chats or this content.",
            ], agree: "Agree and Continue", decline: "Don’t Agree")
        }
    }

    static func health(_ l: ConsentLang) -> Page {
        switch l {
        case .zh:
            return Page(title: "读你的健康数据之前", paragraphs: [
                "你让我看健康数据时，我会读「健康」App 里的步数、距离、消耗、心率、静息心率、睡眠、锻炼、体重和血氧，发到你连接的服务器。",
                "回答你的时候，那台服务器会把用到的健康数据发给你配置的模型服务。",
                "同意后，步数和心率有新数据时，我也会在后台读一次、发到你的服务器。",
                "我只读不写，健康数据不用于广告，也不交给我们。同意后 iPhone 还会让你选允许我读哪几项。",
            ], agree: "同意", decline: "不同意")
        case .en:
            return Page(title: "Before I read your health data", paragraphs: [
                "When you ask me about your health, I read steps, distance, energy burned, heart rate, resting heart rate, sleep, workouts, weight and blood oxygen from the Health app and send them to the server you connect to.",
                "To answer you, that server sends the health data it uses to the model service you set up.",
                "Once you agree, I also read your steps and heart rate in the background when there’s new data, and send them to your server.",
                "I only read, never write. Health data is never used for advertising and never given to us. After you agree, your iPhone lets you choose which items I can read.",
            ], agree: "Agree", decline: "Don’t Agree")
        }
    }

    struct Declined: Equatable {
        var title: String
        var body: String
        var again: String
    }

    static func declined(_ l: ConsentLang) -> Declined {
        switch l {
        case .zh: return Declined(title: "好的，我不连接", body: "你同意之前，我不连接你的服务器，也不读这台 iPhone 上的任何内容。想好了再看一遍说明。", again: "再看一遍")
        case .en: return Declined(title: "OK, I won’t connect", body: "Until you agree, I won’t connect to your server or read anything on this iPhone. Read it again whenever you’re ready.", again: "Read Again")
        }
    }

    struct Notice: Equatable {
        var title: String
        var done: String
        var healthHeader: String
        var withdraw: String
        var withdrawConfirm: String
        var withdrawHealth: String
        var cancel: String
    }

    /// 设置里再看这段说明的那一页
    static func notice(_ l: ConsentLang) -> Notice {
        switch l {
        case .zh:
            return Notice(title: "内容会发到哪里", done: "完成", healthHeader: "健康数据", withdraw: "撤回同意",
                          withdrawConfirm: "撤回后我会断开和服务器的连接，不再读这台 iPhone 上的内容。iPhone 系统里已经给我的授权还在，要关掉请到「设置 › Familiar」。",
                          withdrawHealth: "撤回同意", cancel: "取消")
        case .en:
            return Notice(title: "Where your content goes", done: "Done", healthHeader: "Health data", withdraw: "Withdraw Consent",
                          withdrawConfirm: "I’ll disconnect from your server and stop reading content on this iPhone. Permissions you gave in iOS stay on; to turn them off, go to iPhone Settings › Familiar.",
                          withdrawHealth: "Withdraw Consent", cancel: "Cancel")
        }
    }

    static func policyLabel(_ l: ConsentLang) -> String { l == .zh ? "隐私政策" : "Privacy Policy" }

    /// 「你在…同意了」一行；没记录时说还没问过
    static func status(_ r: ConsentRecord?, _ l: ConsentLang, tz: TimeZone = .current) -> String {
        guard let r else { return l == .zh ? "还没问过你。" : "You haven’t been asked yet." }
        let f = DateFormatter()
        f.locale = Locale(identifier: l == .zh ? "zh_CN" : "en_US")
        f.timeZone = tz
        f.dateStyle = .medium
        f.timeStyle = .short
        let when = f.string(from: r.at)
        switch (l, r.agreed) {
        case (.zh, true): return "你在 \(when) 同意了。"
        case (.zh, false): return "你在 \(when) 选了不同意。"
        case (.en, true): return "You agreed on \(when)."
        case (.en, false): return "You chose not to agree on \(when)."
        }
    }

    /// 隐私政策网址：Info.plist 的 FamiliarPrivacyURL；没有这个键用站点的 /privacy，填空字符串就不显示链接；只认 https
    static let defaultPolicyURL = "https://familiar.yoliyoli.uk/privacy"
    static let policyKey = "FamiliarPrivacyURL"

    static func policyURL(_ info: Any?) -> URL? {
        let raw = (info as? String) ?? (info == nil ? defaultPolicyURL : "")
        let s = raw.trimmingCharacters(in: .whitespaces)
        guard !s.isEmpty, let u = URL(string: s), u.scheme == "https", u.host != nil else { return nil }
        return u
    }

    /// 告诉 Core 的话（模型读，转述给用户）：没同意读健康数据
    static let healthDeclinedForCore = "用户没同意把健康数据发给模型服务，所以没读。不要再催；他想改可以在 Familiar 的 设置 › 关于 ›「内容会发到哪里」里同意。"
}
