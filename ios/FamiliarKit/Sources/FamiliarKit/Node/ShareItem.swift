// 分享给 Familiar（分享扩展 ios/FamiliarShare 写、App 读）：别的 App 里点「分享 › Familiar」的一份内容，存进 App Group 的 share-inbox/<id>/；
// 太大、超过个数没收下的附件在分享框关掉前告诉用户（skippedText），不悄悄丢。
// item.json 是 ShareItem，附件文件和它放在一起。App 下次连上 Core（打开、后台刷新）时把附件经续传会话（POST/PUT /v1/uploads）传上去，
// 再以一条用户消息发进主聊天（chat.stream items，client_message_id = share_<id>，断线重发不重复），发成了删掉这个目录。
// 分享扩展也编这个文件（只依赖 Foundation），两边的格式只此一份。
import Foundation

struct ShareItem: Codable, Equatable {
    struct File: Codable, Equatable {
        var name: String
        var mime: String
    }

    var id: String
    var createdAt: Date
    /// 用户在分享框里写的话
    var note: String
    var texts: [String]
    var urls: [String]
    var files: [File]

    static let maxFiles = 10
    static let maxFileBytes = 100 * 1024 * 1024
    static let maxText = 60_000
    static let inbox = "share-inbox"
    static let itemFile = "item.json"
    /// Info.plist 里 App Group 的键（同操控版）；没有这个键（还没配 App Group）时分享扩展说这一版还不能分享
    static let groupKey = "FamiliarShareGroup"

    var messageID: String { "share_" + id.replacingOccurrences(of: "-", with: "").lowercased() }

    /// 发进聊天的文字：先是用户写的话，再是分享的文字和链接，去掉重复和空的；太长截断（附件另传）
    var text: String {
        var seen = Set<String>()
        let parts = ([note] + texts + urls)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty && seen.insert($0).inserted }
        return String(parts.joined(separator: "\n\n").prefix(Self.maxText))
    }

    var isEmpty: Bool { text.isEmpty && files.isEmpty }

    /// chat.stream 的参数：文字一段 + 每个附件一段
    func streamParams(fileIDs: [String], tz: TimeZone = .current) -> [String: Any] {
        var items: [[String: Any]] = []
        if !text.isEmpty { items.append(["type": "text", "text": text]) }
        items += fileIDs.prefix(Self.maxFiles).map { ["type": "file", "file_id": $0] }
        return ["items": items, "client_message_id": messageID, "client_tz": tz.identifier]
    }

    /// 附件存盘时的文件名：去掉路径分隔符和控制字符，重名加序号
    static func safeName(_ raw: String, taken: Set<String>) -> String {
        var base = String(raw.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) && $0 != "/" && $0 != "\\" && $0 != ":" })
            .trimmingCharacters(in: .whitespaces)
        if base.isEmpty || base == "." || base == ".." || base == itemFile { base = "file" }
        if !taken.contains(base) { return base }
        let ext = (base as NSString).pathExtension, stem = (base as NSString).deletingPathExtension
        var i = 2
        while true {
            let n = ext.isEmpty ? "\(stem) \(i)" : "\(stem) \(i).\(ext)"
            if !taken.contains(n) { return n }
            i += 1
        }
    }

    /// 没收下的附件：太大的（按名字）、超过个数的（只计数）
    struct Skipped: Equatable {
        var tooBig: [String] = []
        var overLimit = 0
        var isEmpty: Bool { tooBig.isEmpty && overLimit == 0 }
    }

    /// 分享框关掉前告诉用户哪些没收下、为什么；saved = 其余的有没有存下
    static func skippedText(_ s: Skipped, saved: Bool, zh: Bool) -> String? {
        guard !s.isEmpty else { return nil }
        let mb = maxFileBytes / 1024 / 1024
        var parts: [String] = []
        if !s.tooBig.isEmpty {
            let shown = s.tooBig.prefix(3)
            if zh {
                let names = shown.map { "「\($0)」" }.joined()
                parts.append(s.tooBig.count > 3 ? "\(names)等 \(s.tooBig.count) 个文件超过 \(mb) MB，我没收下，太大的文件我传不过去。"
                                                : "\(names)超过 \(mb) MB，我没收下，太大的文件我传不过去。")
            } else {
                let names = shown.map { "“\($0)”" }.joined(separator: ", ")
                parts.append(s.tooBig.count > 3 ? "\(names) and \(s.tooBig.count - 3) more are over \(mb) MB, so I didn’t take them. Files that big are too large for me to send."
                                                : "\(names) \(s.tooBig.count == 1 ? "is" : "are") over \(mb) MB, so I didn’t take \(s.tooBig.count == 1 ? "it" : "them"). Files that big are too large for me to send.")
            }
        }
        if s.overLimit > 0 {
            parts.append(zh ? "一次最多收 \(maxFiles) 个文件，多出来的 \(s.overLimit) 个我没收下。"
                            : "I take at most \(maxFiles) files at a time, so I left out \(s.overLimit).")
        }
        parts.append(saved ? (zh ? "其余的我收下了，会发进我们的聊天。" : "I kept the rest and will send it to our chat.")
                           : (zh ? "这次没有能收下的内容。" : "There was nothing I could take this time."))
        return parts.joined(separator: zh ? "" : " ")
    }

    static func encoder() -> JSONEncoder {
        let e = JSONEncoder()
        e.dateEncodingStrategy = .secondsSince1970
        return e
    }

    static func decoder() -> JSONDecoder {
        let d = JSONDecoder()
        d.dateDecodingStrategy = .secondsSince1970
        return d
    }
}
