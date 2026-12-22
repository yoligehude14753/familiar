// 快捷指令「问 Familiar」「记一下」（docs/design/ios-node.md §5）：chat.stream 发进主聊天；「问」之后轮询 chat.history 等这一轮的回答（最多 wait 秒）。
// 不挂长连接的事件：快捷指令可能在 App 没开时跑，连接是临时连的，轮询最省事。
import Foundation

enum AskFamiliar {
    static let wait: TimeInterval = 25
    static let poll: TimeInterval = 1.5
    static let notePrefix = "记一下："
    static let stillThinking = "Familiar 还在想，打开 App 看回答"
    static let sent = "记下了"

    static func note(_ s: String) -> String {
        let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.hasPrefix(notePrefix) || t.hasPrefix("记一下:") ? t : notePrefix + t
    }

    /// 这一次发送的 client_message_id（Core 按它去重，`[A-Za-z0-9_.:-]{8,128}`）：一次快捷指令运行生成一个，里面任何重发（连接重试）都用同一个，
    /// 回执丢了而 Core 已收下的话不会多一条；用户再跑一次快捷指令是新的一句，编号也新。
    static func newMessageID() -> String { "ask_" + UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased() }

    /// chat.stream 的参数：messageID 由调用方在重发的外面生成一次（不要在重试闭包里每次现生成）
    static func sendParams(_ text: String, messageID: String) -> [String: Any] {
        ["text": text, "client_message_id": messageID, "client_tz": TimeZone.current.identifier]
    }

    /// chat.history 的 messages 里，排在 userMessageID 之后的第一条写完了的回答（去掉卡片记号）；还没有回 nil
    static func reply(_ messages: [[String: Any]], after userMessageID: String) -> String? {
        guard let i = messages.firstIndex(where: { $0["message_id"] as? String == userMessageID }) else { return nil }
        for m in messages[(i + 1)...] where m["role"] as? String == "assistant" {
            if m["streaming"] as? Bool == true { return nil }
            let t = plain(m["text"] as? String ?? "")
            if !t.isEmpty { return t }
        }
        return nil
    }

    /// 去掉 [[widget:…]] 这类记号和多余空行
    static func plain(_ s: String) -> String {
        let noTokens = s.replacingOccurrences(of: #"\[\[[^\]]*\]\]"#, with: "", options: .regularExpression)
        return noTokens.replacingOccurrences(of: #"\n{3,}"#, with: "\n\n", options: .regularExpression).trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
