// 「复制给 AI 助手，让它帮我装好」：给电脑上能执行命令的 AI 助手（Claude Code、Codex、Cursor……）的一段话：
// 一句话 + 公开安装文档的链接（download/ai-server*.md：自己有服务器；ai-join*.md：用朋友的口令或别人给的接入链接）+ 一份能独立走完的精简步骤。只进剪贴板，不上传。
// 文案在 site/agent-prompt/*.md，gen.py 生成 AgentPromptText.swift（web / site / Android 同一份）。测试：macos/scripts/test_first_run_view.sh。
import AppKit

enum AgentPrompt {
    enum Kind: String { case server, join }

    static var docBase: String { Endpoints.siteURL("/download") }
    static var english: Bool { (Bundle.main.object(forInfoDictionaryKey: "PamLocale") as? String) == "en" }

    static func docURL(_ kind: Kind, english: Bool) -> String { "\(docBase)/ai-\(kind.rawValue)\(english ? ".en" : "").md" }

    /// have：口令、加入链接或入口地址（只用于 join）
    static func text(_ kind: Kind, english: Bool, have: String? = nil) -> String {
        guard let e = AgentPromptText.all["\(kind.rawValue).\(english ? "en" : "zh")"] else { return docURL(kind, english: english) }
        let h = have?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return Endpoints.rebaseText((h.isEmpty ? e.head : e.headWith.replacingOccurrences(of: "{x}", with: h)) + "\n\n" + e.body)
    }

    @discardableResult
    static func copy(_ kind: Kind, have: String? = nil) -> Bool {
        let pb = NSPasteboard.general
        pb.clearContents()
        return pb.setString(text(kind, english: english, have: have), forType: .string)
    }
}
