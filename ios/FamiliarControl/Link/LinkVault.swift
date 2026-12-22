// 配对文件放哪：
//   钥匙串（只在这台设备、首次解锁后可读）存一份正本：App 删了重装、换签名重装都还在（同一开发者团队）。
//   App Group 容器里放一份文件给 launcher 读（它要路径），丢了就从钥匙串补回来。
// 进来的路：Mac 上的准备脚本放进 App 的「文稿」（Documents/），隔空投送 / 文件 App「用 Familiar 操控打开」，
//   或引导页里选文件。收进来以后删掉原件。做法同 Poki SetupState.swift 的 SetupVault。
import Foundation
import Security

enum LinkVault {
    private static let service = "dev.yoli.pam.ios.control.link"
    private static let pairingAccount = "pairing"

    // MARK: 路径

    /// App Group 容器（签名里没有时退回 App 自己的目录）下的 Link/
    static var dir: URL {
        let fm = FileManager.default
        let base = fm.containerURL(forSecurityApplicationGroupIdentifier: ControlLink.appGroup)
            ?? fm.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        var url = base.appendingPathComponent("Library/Application Support/Link", isDirectory: true)
        if !fm.fileExists(atPath: url.path) {
            try? fm.createDirectory(at: url, withIntermediateDirectories: true)
            // 镜像是下载来的、配对文件正本在钥匙串（只在本机）：整个目录不进备份
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try? url.setResourceValues(values)
        }
        return url
    }
    static var pairingFile: URL { dir.appendingPathComponent("pairing.plist") }
    /// 开发者磁盘镜像（launcher 的 ddi_dir）
    static var diskImageDir: URL { dir.appendingPathComponent("ddi", isDirectory: true) }

    // MARK: 配对文件

    /// 现在手上的配对文件（文件丢了从钥匙串补）
    static func pairing() -> (data: Data, parsed: LinkPairingFile.Parsed)? {
        if let data = try? Data(contentsOf: pairingFile), let parsed = try? LinkPairingFile.parse(data) {
            if keychainRead() != data { keychainWrite(data) }
            return (data, parsed)
        }
        guard let data = keychainRead(), let parsed = try? LinkPairingFile.parse(data) else { return nil }
        try? writeFile(data)
        return (data, parsed)
    }

    /// 收下一份配对文件；格式不对抛 LinkPairingFile.Problem
    @discardableResult
    static func save(_ data: Data) throws -> LinkPairingFile.Parsed {
        let parsed = try LinkPairingFile.parse(data)
        try writeFile(data)
        keychainWrite(data)
        return parsed
    }

    static func forget() {
        try? FileManager.default.removeItem(at: pairingFile)
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                    kSecAttrAccount as String: pairingAccount]
        SecItemDelete(query as CFDictionary)
    }

    /// Documents/ 里 Mac 脚本放进来的、或「打开方式」拷进 Documents/Inbox/ 的配对文件：收下第一个能用的，原件都删掉。
    /// 回 true 表示收到了新的。
    static func importFromDocuments() -> Bool {
        let fm = FileManager.default
        guard let docs = fm.urls(for: .documentDirectory, in: .userDomainMask).first else { return false }
        var candidates: [URL] = []
        for folder in [docs, docs.appendingPathComponent("Inbox"), docs.appendingPathComponent("FamiliarLink")] {
            let items = (try? fm.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
            candidates += items.filter { ["plist", "mobiledevicepairing"].contains($0.pathExtension.lowercased()) }
        }
        var got = false
        for url in candidates {
            if !got, let data = try? Data(contentsOf: url), (try? save(data)) != nil { got = true }
            try? fm.removeItem(at: url)
        }
        return got
    }

    /// 「用 Familiar 操控打开」的文件
    static func importFile(at url: URL) throws -> LinkPairingFile.Parsed {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        let data = try Data(contentsOf: url)
        let parsed = try save(data)
        if url.path.contains("/Documents/Inbox/") { try? FileManager.default.removeItem(at: url) }
        return parsed
    }

    private static func writeFile(_ data: Data) throws {
        // 首次解锁后后台也读得到（launcher 在后台挂镜像）
        try data.write(to: pairingFile, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    private static func keychainRead() -> Data? {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                    kSecAttrAccount as String: pairingAccount, kSecReturnData as String: true,
                                    kSecMatchLimit as String: kSecMatchLimitOne]
        var out: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &out) == errSecSuccess else { return nil }
        return out as? Data
    }

    private static func keychainWrite(_ data: Data) {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                    kSecAttrAccount as String: pairingAccount]
        let attrs: [String: Any] = [kSecValueData as String: data,
                                    kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
        if SecItemUpdate(query as CFDictionary, attrs as CFDictionary) == errSecItemNotFound {
            SecItemAdd(query.merging(attrs) { $1 } as CFDictionary, nil)
        }
    }
}
