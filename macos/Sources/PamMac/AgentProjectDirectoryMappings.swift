import AppKit
import Foundation

@MainActor
final class AgentProjectDirectoryMappings {
    static let shared = AgentProjectDirectoryMappings()
    static let changedNote = Notification.Name("pam.agent-worker-project-mappings-changed")

    private static let defaultsKey = "agent_worker.project_directory_bookmarks"
    private let defaults: UserDefaults
    private var activeScopes: [String: URL] = [:]

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    /// Resolves only locally saved bookmarks. These paths are passed to the local Python worker over stdin.
    func startWorkerAccess() -> [String: String] {
        stopWorkerAccess()
        var roots: [String: String] = [:]
        for (projectID, entry) in storedEntries().sorted(by: { $0.key < $1.key }) {
            guard let bookmark = entry["bookmark"] as? Data else { continue }
            let securityScoped = entry["security_scoped"] as? Bool ?? true
            var stale = false
            let options: URL.BookmarkResolutionOptions = securityScoped ? [.withSecurityScope] : []
            guard let url = try? URL(
                resolvingBookmarkData: bookmark,
                options: options,
                relativeTo: nil,
                bookmarkDataIsStale: &stale
            ), url.isFileURL else { continue }
            if securityScoped {
                guard url.startAccessingSecurityScopedResource() else { continue }
                activeScopes[projectID] = url
            }
            guard Self.projectID(at: url) == projectID else {
                if securityScoped { url.stopAccessingSecurityScopedResource() }
                activeScopes.removeValue(forKey: projectID)
                continue
            }
            let root = url.resolvingSymlinksInPath().standardizedFileURL
            roots[projectID] = root.path
            if stale, let replacement = try? Self.bookmark(for: root) {
                var updated = entry
                updated["bookmark"] = replacement.data
                updated["security_scoped"] = replacement.securityScoped
                replaceEntry(projectID, with: updated)
            }
        }
        return roots
    }

    func stopWorkerAccess() {
        for url in activeScopes.values {
            url.stopAccessingSecurityScopedResource()
        }
        activeScopes.removeAll()
    }

    func saveMapping(root: URL) throws {
        guard root.isFileURL, let projectID = Self.projectID(at: root) else {
            throw CocoaError(.fileReadCorruptFile)
        }
        let canonicalRoot = root.resolvingSymlinksInPath().standardizedFileURL
        let bookmark = try Self.bookmark(for: canonicalRoot)
        var entries = storedEntries()
        entries[projectID] = [
            "bookmark": bookmark.data,
            "security_scoped": bookmark.securityScoped,
            "name": Self.projectName(at: canonicalRoot) ?? canonicalRoot.lastPathComponent,
            "display_path": canonicalRoot.path,
        ]
        defaults.set(entries, forKey: Self.defaultsKey)
        NotificationCenter.default.post(name: Self.changedNote, object: nil)
    }

    // MARK: - 统一传输桥的 node.projects.*（React 设置页 / E2E 共用）

    /// A project may predate display names. Never use its storage key as a label.
    static func displayName(_ name: String?, folder: String?) -> String {
        for candidate in [name, folder.flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0).lastPathComponent }] {
            guard let label = candidate?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !label.isEmpty, !label.contains("/"), !label.contains("\\"),
                  label.range(of: #"^(prj_[A-Za-z0-9_-]+|[a-fA-F0-9]{16,})$"#, options: .regularExpression) == nil else { continue }
            return label
        }
        return L("未命名项目")
    }

    private func displayName(_ entry: [String: Any]) -> String {
        Self.displayName(entry["name"] as? String, folder: entry["display_path"] as? String)
    }

    /// For projects with the same name, show a distinguishing folder without the full path.
    static func menuLabels(_ entries: [[String: Any]]) -> [String] {
        let names = entries.map { displayName($0["name"] as? String, folder: $0["display_path"] as? String) }
        return entries.indices.map { i in
            let name = names[i]
            let peers = entries.indices.filter { $0 != i && names[$0] == name }
            guard !peers.isEmpty else { return name }
            let parts = (entries[i]["display_path"] as? String ?? "").split(separator: "/").reversed()
            for part in parts where part != name && displayName(String(part), folder: nil) == part {
                if peers.allSatisfy({ !(entries[$0]["display_path"] as? String ?? "").split(separator: "/").contains(part) }) {
                    return "\(name) · \(part)"
                }
            }
            return "\(name) (\(i + 1))"
        }
    }

    func listProjects() -> [[String: Any]] {
        storedEntries().sorted { $0.key < $1.key }.map { id, value in
            [
                "project_id": id,
                "name": displayName(value),
                "path": value["display_path"] as? String ?? "",
                "display_path": value["display_path"] as? String ?? "",
            ]
        }
    }

    /// path 给了就直接授权并保存；没给弹原生选目录面板。返回 {ok, project?} / {ok:false, error:{code,message}}。
    func addProject(path: String?) -> [String: Any] {
        let selected: URL
        if let path, !path.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            selected = URL(fileURLWithPath: path)
        } else {
            let panel = NSOpenPanel()
            panel.title = L("选择 Agent Computer 项目目录")
            panel.message = L("请选择这个 Familiar 项目的文件夹。")
            panel.prompt = L("授权此项目")
            panel.canChooseFiles = false
            panel.canChooseDirectories = true
            panel.canCreateDirectories = false
            panel.allowsMultipleSelection = false
            guard panel.runModal() == .OK, let url = panel.url else {
                return ["ok": false, "error": ["code": "cancelled", "message": L("未选择文件夹")]]
            }
            selected = url
        }
        let scoped = selected.startAccessingSecurityScopedResource()
        defer { if scoped { selected.stopAccessingSecurityScopedResource() } }
        let root = selected.resolvingSymlinksInPath().standardizedFileURL
        guard let id = Self.projectID(at: root) else {
            return ["ok": false, "error": ["code": "invalid_project", "message": L("这里没有找到 Familiar 项目。请选择项目所在的文件夹。")]]
        }
        do {
            try saveMapping(root: root)
            return ["ok": true, "project": ["project_id": id, "name": Self.displayName(Self.projectName(at: root), folder: root.path), "path": root.path, "display_path": root.path]]
        } catch {
            return ["ok": false, "error": ["code": "save_failed", "message": L("无法保存此项目的本机目录授权。请重新选择目录。")]]
        }
    }

    func removeProject(projectID: String) -> Bool {
        var values = storedEntries()
        guard values.removeValue(forKey: projectID) != nil else { return false }
        defaults.set(values, forKey: Self.defaultsKey)
        NotificationCenter.default.post(name: Self.changedNote, object: nil)
        return true
    }

    func manage() {
        while true {
            let entries = storedEntries().sorted { $0.key < $1.key }
            let labels = Self.menuLabels(entries.map(\.value))
            let alert = NSAlert()
            alert.messageText = L("Agent Computer 项目目录")
            alert.informativeText = entries.isEmpty
                ? L("选择项目在这台 Mac 上的文件夹。")
                : labels.joined(separator: "\n")
            alert.addButton(withTitle: L("选择项目目录…"))
            if !entries.isEmpty { alert.addButton(withTitle: L("移除项目文件夹…")) }
            alert.addButton(withTitle: L("完成"))
            let response = alert.runModal()
            if response == .alertFirstButtonReturn {
                chooseAndSave()
            } else if !entries.isEmpty && response == .alertSecondButtonReturn {
                removeMapping(from: entries, labels: labels)
            } else {
                return
            }
        }
    }

    private func chooseAndSave() {
        let panel = NSOpenPanel()
        panel.title = L("选择 Agent Computer 项目目录")
        panel.message = L("请选择这个 Familiar 项目的文件夹。")
        panel.prompt = L("授权此项目")
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.canCreateDirectories = false
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let selected = panel.url else { return }
        let scopedAccess = selected.startAccessingSecurityScopedResource()
        guard scopedAccess || Self.projectID(at: selected) != nil else {
            showError(L("Familiar 无法访问所选目录。请重新选择并授予访问权限。"))
            return
        }
        defer { if scopedAccess { selected.stopAccessingSecurityScopedResource() } }
        let root = selected.resolvingSymlinksInPath().standardizedFileURL
        guard Self.projectID(at: root) != nil else {
            showError(L("这里没有找到 Familiar 项目。请选择项目所在的文件夹。"))
            return
        }
        do {
            try saveMapping(root: root)
        } catch {
            showError(L("无法保存此项目的本机目录授权。请重新选择目录。"))
        }
    }

    private func removeMapping(from entries: [(key: String, value: [String: Any])], labels: [String]) {
        let picker = NSAlert()
        picker.messageText = L("移除项目文件夹授权")
        picker.informativeText = L("移除后，这台 Mac 将不再领取该项目的新任务。")
        let popup = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 360, height: 28))
        for (index, entry) in entries.enumerated() {
            let item = NSMenuItem(title: labels[index], action: nil, keyEquivalent: "")
            item.representedObject = entry.key
            popup.menu?.addItem(item)
        }
        popup.selectItem(at: 0)
        picker.accessoryView = popup
        picker.addButton(withTitle: L("移除"))
        picker.addButton(withTitle: L("取消"))
        guard picker.runModal() == .alertFirstButtonReturn,
              let projectID = popup.selectedItem?.representedObject as? String else { return }
        var values = storedEntries()
        values.removeValue(forKey: projectID)
        defaults.set(values, forKey: Self.defaultsKey)
        NotificationCenter.default.post(name: Self.changedNote, object: nil)
    }

    private func storedEntries() -> [String: [String: Any]] {
        defaults.dictionary(forKey: Self.defaultsKey) as? [String: [String: Any]] ?? [:]
    }

    private func replaceEntry(_ projectID: String, with entry: [String: Any]) {
        var values = storedEntries()
        values[projectID] = entry
        defaults.set(values, forKey: Self.defaultsKey)
    }

    private func showError(_ message: String) {
        let alert = NSAlert()
        alert.messageText = L("项目目录未授权")
        alert.informativeText = message
        alert.addButton(withTitle: L("知道了"))
        alert.runModal()
    }

    private static func bookmark(for url: URL) throws -> (data: Data, securityScoped: Bool) {
        do {
            return (try url.bookmarkData(
                options: [.withSecurityScope],
                includingResourceValuesForKeys: nil,
                relativeTo: nil
            ), true)
        } catch let error as NSError where error.domain == NSCocoaErrorDomain && error.code == 256 {
            // Unsandboxed builds cannot create a security-scoped bookmark. Keep a regular
            // persistent bookmark and enforce the mapping in this app plus DSH --add-dir.
            return (try url.bookmarkData(options: [], includingResourceValuesForKeys: nil, relativeTo: nil), false)
        }
    }

    private static func metadata(at root: URL) -> [String: Any]? {
        let file = root.appendingPathComponent(".familiar/project.json")
        guard let data = try? Data(contentsOf: file),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return object
    }

    private static func projectID(at root: URL) -> String? {
        guard root.isFileURL, let id = metadata(at: root)?["project_id"] as? String,
              id.range(of: #"^prj_[A-Za-z0-9_-]{1,64}$"#, options: .regularExpression) != nil else { return nil }
        return id
    }

    private static func projectName(at root: URL) -> String? {
        guard let name = metadata(at: root)?["name"] as? String, !name.isEmpty else { return nil }
        return name
    }
}
