// 服务器凭据库（密码模块）：所有要存 / 读服务器密码的地方都走这里。照搬 Muse 的 Secure credentials store（docs/design/vault-muse-re.md）：
// 元数据（地址、端口、用户名、方式、私钥路径、备注）存 UserDefaults pam.vault.credentials；密码只进本机凭据文件
// `~/Library/Application Support/Familiar/secrets/vault.json`（目录 0700、文件 0600，与 Core 的 relay.token / core.json 同一安全边界），
// 一台服务器一个用户一条（id = "host:port:username"），不上传 Core、不走中继、不进 iCloud。私钥只存路径，不读内容。
// 以前密码在登录钥匙串里，ad-hoc 编译 / OTA 覆盖更新后会反复弹「始终允许」，还会被 -34018 拒掉；现在整条路径零 SecItem，
// 旧条目只在「vault.json 还不存在」的第一次打开被读一次做迁移（KeychainGate 守门，写完 migrated_from_keychain=1）。
// 用法：CredentialVault.shared.save(ServerCredential(...))、.list()、.load(id:)、.delete(id:)；Web 经桥 vault.list/save/delete（WebView.swift）。
import Foundation

/// 列表用的摘要：不含密码
struct ServerCredentialSummary: Codable, Equatable {
    let id: String            // "host:port:username"
    let host: String
    let port: Int
    let username: String
    let authKind: String      // "password" | "privateKey"
    let privateKeyPath: String?
    let label: String?
    let updatedAt: String     // ISO 8601
}

struct ServerCredential: Codable, Equatable {
    let id: String
    let host: String
    let port: Int
    let username: String
    let authKind: String      // "password" | "privateKey"
    var password: String?     // 只存本机凭据文件；保存时为空 = 不改原密码
    var privateKeyPath: String?
    var label: String?
    let updatedAt: String

    /// 一台服务器一个用户一条：地址去掉 scheme、尾斜杠、转小写
    static func makeID(host: String, port: Int, username: String) -> String {
        "\(normalizeHost(host)):\(port):\(username)"
    }

    static func normalizeHost(_ host: String) -> String {
        var h = host.trimmingCharacters(in: .whitespacesAndNewlines)
        for s in ["ssh://", "http://", "https://"] where h.lowercased().hasPrefix(s) { h = String(h.dropFirst(s.count)) }
        return h.trimmingCharacters(in: CharacterSet(charactersIn: "/")).lowercased()
    }

    /// 新建一条（时间戳取现在）
    static func make(host: String, port: Int = 22, username: String, password: String? = nil,
                     privateKeyPath: String? = nil, label: String? = nil) -> ServerCredential {
        let h = normalizeHost(host)
        return ServerCredential(id: makeID(host: h, port: port, username: username), host: h, port: port, username: username,
                                authKind: privateKeyPath == nil ? "password" : "privateKey", password: password,
                                privateKeyPath: privateKeyPath, label: label,
                                updatedAt: ISO8601DateFormatter().string(from: Date()))
    }
}

enum CredentialVaultError: LocalizedError {
    case invalidInput
    /// 元数据在、密码没了（文件被删 / 迁移没带上 / 手工改过）：这次连不上，要重新输入
    case passwordMissing
    /// 应用数据目录不可写（HOME 只读、磁盘满、secrets 被别的东西占了位置）：这次没保存，别的功能照常
    case storageUnavailable
    var errorDescription: String? {
        switch self {
        case .invalidInput: return L("无效输入")
        case .passwordMissing: return L("没有这条服务器的密码，需要重新输入")
        case .storageUnavailable: return L("这台 Mac 存不下服务器密码，这次没有保存。")
        }
    }
}

final class CredentialVault {
    static let shared = CredentialVault()

    private let metaKey: String
    private let defaults: UserDefaults
    /// 旧凭据库的条目名（只用于「vault.json 不存在时迁移一次」）：中文包沿用 dev.yoli.pam.vault，英文包 / 测试构建各用各的
    private let legacyService: String
    private let queue = DispatchQueue(label: "dev.yoli.pam.vault")  // 读写串行，不和别的写交错

    init(defaults: UserDefaults = .standard, legacyService: String? = nil, metaKey: String = "pam.vault.credentials") {
        self.legacyService = legacyService
            ?? FirstRun.keychainService("dev.yoli.pam.vault", bundleID: FirstRun._testBundleID ?? Bundle.main.bundleIdentifier ?? "")
        self.defaults = defaults
        self.metaKey = metaKey
    }

    // MARK: 公开接口（与 WebView 桥约定）

    func list() -> [ServerCredentialSummary] { queue.sync { loadMeta() }.sorted { ($0.host, $0.username) < ($1.host, $1.username) } }

    /// 保存或覆盖。password 为空 = 保留原密码（编辑时不重输）；改成私钥方式会删掉原密码。
    func save(_ c: ServerCredential) throws {
        guard !c.host.isEmpty, !c.username.isEmpty, (1...65535).contains(c.port),
              c.authKind == "password" || c.authKind == "privateKey" else { throw CredentialVaultError.invalidInput }
        if c.authKind == "privateKey", (c.privateKeyPath ?? "").isEmpty { throw CredentialVaultError.invalidInput }
        try queue.sync {
            if c.authKind == "password" {
                if let pw = c.password, !pw.isEmpty {
                    try secretWrite(id: c.id, secret: pw)
                } else if secretRead(id: c.id) == nil && !loadMeta().contains(where: { $0.id == c.id }) {
                    throw CredentialVaultError.invalidInput  // 新建的密码条目必须有密码
                }
            } else {
                _ = SecretVault.remove(service: legacyService, id: c.id)
            }
            var meta = loadMeta().filter { $0.id != c.id }
            meta.append(ServerCredentialSummary(id: c.id, host: c.host, port: c.port, username: c.username, authKind: c.authKind,
                                                privateKeyPath: c.authKind == "privateKey" ? c.privateKeyPath : nil,
                                                label: c.label, updatedAt: c.updatedAt))
            saveMeta(meta)
        }
    }

    func delete(id: String) throws {
        queue.sync {
            _ = SecretVault.remove(service: legacyService, id: id)
            saveMeta(loadMeta().filter { $0.id != id })
        }
    }

    /// 取一条（含密码）。只给本机代用户 ssh 用，不要回给页面。
    func load(id: String) throws -> ServerCredential? {
        try queue.sync {
            guard let m = loadMeta().first(where: { $0.id == id }) else { return nil }
            var pw: String?
            if m.authKind == "password" {
                pw = secretRead(id: id)
                if pw == nil { throw CredentialVaultError.passwordMissing }
            }
            return ServerCredential(id: m.id, host: m.host, port: m.port, username: m.username, authKind: m.authKind,
                                    password: pw, privateKeyPath: m.privateKeyPath, label: m.label, updatedAt: m.updatedAt)
        }
    }

    // MARK: 内部（元数据仍走 UserDefaults：本来就不是秘密）

    private func loadMeta() -> [ServerCredentialSummary] {
        guard let data = defaults.data(forKey: metaKey),
              let list = try? JSONDecoder().decode([ServerCredentialSummary].self, from: data) else { return [] }
        return list
    }

    private func saveMeta(_ list: [ServerCredentialSummary]) { defaults.set(try? JSONEncoder().encode(list), forKey: metaKey) }

    /// 密码读：`secrets/vault.json` 里按 id 取一条；没有这条 = nil（不认识 OSStatus，也不会弹任何系统窗）
    private func secretRead(id: String) -> String? {
        SecretVault.items(service: legacyService)[id]
    }

    private func secretWrite(id: String, secret: String) throws {
        guard SecretVault.set(service: legacyService, id: id, secret: secret) else {
            throw CredentialVaultError.storageUnavailable  // 目录不可写：这次没保存，不把 errno 摔给用户
        }
    }
}
