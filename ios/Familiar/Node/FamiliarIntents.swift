// 快捷指令 / Siri（docs/design/ios-node.md §5）：「问 Familiar」发进主聊天、等这一轮回答（最多 25 秒）；「记一下」发进主聊天、不等回答。
// 都不打开 App，App 在后台临时连 Core（NodeWake）；没连过 Core 时请用户先打开 Familiar。
import AppIntents
import Foundation

struct AskFamiliarIntent: AppIntent {
    static let title: LocalizedStringResource = "问 Familiar"
    static let description = IntentDescription("问 Familiar 一句话，等它回答。")
    static let openAppWhenRun = false

    @Parameter(title: "问什么", requestValueDialog: "想问 Familiar 什么？")
    var question: String

    @MainActor
    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        guard AppModel.shared.hasCore else { return .result(value: "", dialog: "先打开 Familiar，连上你的电脑") }
        let q = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return .result(value: "", dialog: "没听到要问什么") }
        let answer: String
        let messageID = AskFamiliar.newMessageID() // 在重试之外生成一次：连接重试时同一句不会发两遍
        do {
            answer = try await NodeWake.shared.with(timeout: 15) { link -> String in
                let r = try await link.request("chat.stream", AskFamiliar.sendParams(q, messageID: messageID))
                guard let mid = r["message_id"] as? String else { return AskFamiliar.stillThinking }
                let deadline = Date().addingTimeInterval(AskFamiliar.wait)
                while Date() < deadline {
                    try await Task.sleep(nanoseconds: UInt64(AskFamiliar.poll * 1_000_000_000))
                    let h = try await link.request("chat.history", ["session_id": "main", "limit": 10])
                    if let a = AskFamiliar.reply(h["messages"] as? [[String: Any]] ?? [], after: mid) { return a }
                }
                return AskFamiliar.stillThinking
            }
        } catch {
            return .result(value: "", dialog: "连不上你的 Familiar，稍后再试")
        }
        return .result(value: answer, dialog: "\(answer)")
    }
}

struct NoteIntent: AppIntent {
    static let title: LocalizedStringResource = "记一下"
    static let description = IntentDescription("让 Familiar 记下一件事。")
    static let openAppWhenRun = false

    @Parameter(title: "记什么", requestValueDialog: "要记什么？")
    var text: String

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        guard AppModel.shared.hasCore else { return .result(dialog: "先打开 Familiar，连上你的电脑") }
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return .result(dialog: "没听到要记什么") }
        let messageID = AskFamiliar.newMessageID()
        do {
            _ = try await NodeWake.shared.with(timeout: 15) { link in try await link.request("chat.stream", AskFamiliar.sendParams(AskFamiliar.note(t), messageID: messageID)) }
        } catch {
            return .result(dialog: "连不上你的 Familiar，稍后再试")
        }
        return .result(dialog: "\(AskFamiliar.sent)")
    }
}

struct FamiliarShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: AskFamiliarIntent(), phrases: ["问 \(.applicationName)", "用 \(.applicationName) 问一下"],
                    shortTitle: "问 Familiar", systemImageName: "bubble.left")
        AppShortcut(intent: NoteIntent(), phrases: ["用 \(.applicationName) 记一下", "\(.applicationName) 记一下"],
                    shortTitle: "记一下", systemImageName: "square.and.pencil")
    }
}
