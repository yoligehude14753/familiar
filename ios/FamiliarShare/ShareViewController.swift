// 分享扩展：别的 App 里「分享 › Familiar」，文字、链接、图片、文件（最多 10 个，单个 ≤ 100 MB）连同用户写的一句话存进 App Group 的 share-inbox，
// 交给 Familiar 下次打开或后台刷新时发进主聊天（格式见 FamiliarKit ShareItem）。扩展里不联网、不读别的数据。
// 工程里还没配 App Group（Info.plist 没有 FamiliarShareGroup）时告诉用户这一版还不能分享，不存任何东西。
// 太大（> 100 MB）或超过个数的附件不收，关掉分享框前说一句哪些没收、为什么（ShareItem.skippedText）。
import Social
import UIKit
import UniformTypeIdentifiers

final class ShareViewController: SLComposeServiceViewController {
    private var container: URL? {
        guard let g = Bundle.main.object(forInfoDictionaryKey: ShareItem.groupKey) as? String, !g.isEmpty else { return nil }
        return FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: g)
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        title = "Familiar"
        placeholder = zh ? "想让我做什么？（可以不写）" : "What should I do with it? (optional)"
    }

    override func isContentValid() -> Bool { true }

    override func configurationItems() -> [Any]! { [] }

    override func didSelectPost() {
        guard let root = container else {
            fail(zh ? "这一版的 Familiar 还不能接收分享，更新后再试。" : "This version of Familiar can’t take shares yet. Try again after updating.")
            return
        }
        let note = contentText ?? ""
        let providers = (extensionContext?.inputItems as? [NSExtensionItem] ?? []).flatMap { $0.attachments ?? [] }
        Task { @MainActor in
            do {
                let (saved, skipped) = try await save(note: note, providers: providers, root: root)
                if let text = ShareItem.skippedText(skipped, saved: saved, zh: zh) {
                    if saved { tell(text) } else { fail(text) }
                } else if saved {
                    extensionContext?.completeRequest(returningItems: nil)
                } else {
                    fail(zh ? "这里没有能交给我的内容。" : "There’s nothing here I can take.")
                }
            } catch {
                fail((zh ? "没存下来：" : "I couldn’t save it: ") + error.localizedDescription)
            }
        }
    }

    private var zh: Bool { (Locale.preferredLanguages.first ?? "zh").lowercased().hasPrefix("zh") }

    /// 存下了一部分：说完哪些没收再关
    private func tell(_ message: String) {
        let a = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: zh ? "好" : "OK", style: .default) { [weak self] _ in
            self?.extensionContext?.completeRequest(returningItems: nil)
        })
        present(a, animated: true)
    }

    private func fail(_ message: String) {
        let a = UIAlertController(title: nil, message: message, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: zh ? "好" : "OK", style: .default) { [weak self] _ in
            self?.extensionContext?.cancelRequest(withError: NSError(domain: "dev.yoli.pam.share", code: 1))
        })
        present(a, animated: true)
    }

    /// 存进收件箱；返回存下了没有、哪些附件没收
    private func save(note: String, providers: [NSItemProvider], root: URL) async throws -> (Bool, ShareItem.Skipped) {
        let id = UUID().uuidString
        let dir = root.appendingPathComponent(ShareItem.inbox).appendingPathComponent(id)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        var item = ShareItem(id: id, createdAt: Date(), note: note, texts: [], urls: [], files: [])
        var taken = Set<String>()
        var skipped = ShareItem.Skipped()
        for p in providers {
            if p.hasItemConformingToTypeIdentifier(UTType.url.identifier), !p.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier),
               let u = try? await p.loadItem(forTypeIdentifier: UTType.url.identifier) as? URL {
                item.urls.append(u.absoluteString)
                continue
            }
            if p.hasItemConformingToTypeIdentifier(UTType.plainText.identifier), !p.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier),
               let s = try? await p.loadItem(forTypeIdentifier: UTType.plainText.identifier) as? String {
                item.texts.append(s)
                continue
            }
            guard let type = p.registeredTypeIdentifiers.compactMap(UTType.init).first(where: { $0.conforms(to: .data) || $0.conforms(to: .image) }) else { continue }
            guard item.files.count < ShareItem.maxFiles else { skipped.overLimit += 1; continue }
            switch try await copy(p, type: type, into: dir, taken: &taken) {
            case .saved(let f): item.files.append(f)
            case .tooBig(let name): skipped.tooBig.append(name)
            case .unreadable: break
            }
        }
        guard !item.isEmpty else {
            try? FileManager.default.removeItem(at: dir)
            return (false, skipped)
        }
        try ShareItem.encoder().encode(item).write(to: dir.appendingPathComponent(ShareItem.itemFile), options: .atomic)
        return (true, skipped)
    }

    private enum Copied {
        case saved(ShareItem.File)
        case tooBig(String)
        case unreadable
    }

    /// 系统给的临时文件只在回调里有效：在回调里拷进收件箱
    private func copy(_ p: NSItemProvider, type: UTType, into dir: URL, taken: inout Set<String>) async throws -> Copied {
        let suggested = p.suggestedName.map { n in (n as NSString).pathExtension.isEmpty ? n + "." + (type.preferredFilenameExtension ?? "bin") : n }
        let name = ShareItem.safeName(suggested ?? "file." + (type.preferredFilenameExtension ?? "bin"), taken: taken)
        taken.insert(name)
        let dest = dir.appendingPathComponent(name)
        let r: Copied = try await withCheckedThrowingContinuation { c in
            _ = p.loadFileRepresentation(forTypeIdentifier: type.identifier) { url, error in
                guard let url else { c.resume(returning: .unreadable); return }
                let size = (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
                guard size <= ShareItem.maxFileBytes else { c.resume(returning: .tooBig(name)); return }
                do {
                    try FileManager.default.copyItem(at: url, to: dest)
                    c.resume(returning: .saved(ShareItem.File(name: name, mime: type.preferredMIMEType ?? "application/octet-stream")))
                } catch {
                    c.resume(throwing: error)
                }
            }
        }
        return r
    }
}
