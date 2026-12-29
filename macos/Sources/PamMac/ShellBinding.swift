// Mac 壳的绑定快照和离线冷启动判定。登录时与凭据一起原子写到 session.json。
// 在 macos 目录用 swift test --filter ShellBindingTests 验证，测试 HOME 与偏好域须隔离。
// 只从旧版偏好迁移一次，当前网络是否可用不参与判定。
import CryptoKit
import Foundation

struct ShellBinding: Codable, Equatable {
    enum Startup { case unconfigured, local, remote }
    struct CustomEntry: Codable, Equatable {
        var url: String
        var host_id: String?
        var core_pub: String?
        var saved_at: Double?

        /// 入口与已握手的会话必须指向同一主机。旧会话刷新不会附带这个字段。
        static func verified(_ value: Any, host: String, pub: String, base: String? = nil) -> Self? {
            guard Binding.valid(host), let object = value as? [String: Any],
                  let data = try? JSONSerialization.data(withJSONObject: object),
                  var entry = try? JSONDecoder().decode(Self.self, from: data),
                  entry.host_id?.lowercased() == host, ShellBinding.usable(entry.url) else { return nil }
            let slash = CharacterSet(charactersIn: "/")
            entry.url = entry.url.trimmingCharacters(in: slash)
            if let base, entry.url != base.trimmingCharacters(in: slash) { return nil }
            if let pin = entry.core_pub, pin != pub { return nil }
            if !pub.isEmpty, !RelayPairing.verifyHostId(host, corePub: pub) { return nil }
            if RosterEntry.isRelay(entry.url), pub.isEmpty || URL(string: entry.url)?.lastPathComponent != host { return nil }
            return entry
        }
    }

    var roster: [RosterEntry] = []
    var customEntry: CustomEntry?
    var adopted: AdoptedMachine?
    var boundHost = ""
    var boundLocal = false
    var corePub = ""
    var coreURL: String?
    var lastGood: String?
    var deviceRemoved = false
    var firstOpenPending = false
    var nodeID: String?

    /// 已确认的本机绑定才可自愈。只剩 LaunchAgent 或上次的回环地址不能授权启动。
    var ownsLocalCore: Bool {
        OwnMachineEntry.ownsLocalCore(adopted: adopted, boundLocal: boundLocal)
    }

    static func usable(_ raw: String) -> Bool {
        guard let c = URLComponents(string: raw), let scheme = c.scheme?.lowercased(), ["http", "https"].contains(scheme),
              let host = c.host, !host.isEmpty, c.user == nil, c.password == nil, c.query == nil, c.fragment == nil,
              c.url != nil else { return false }
        return true
    }

    /// 名册里可能有 Core 自己的 127.0.0.1，远端客户端不得把它当成本机入口。
    var base: String? {
        if ownsLocalCore { return Store.localURL }
        let known = [customEntry?.url, adopted?.lastOkURL] + roster.sorted { $0.priority < $1.priority }.map { Optional($0.url) } + [coreURL]
        var urls = known.compactMap { $0 }
        if let m = adopted, !m.relayURL.isEmpty, Binding.valid(m.hostId) {
            urls.append(m.relayURL.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/h/" + m.hostId)
        }
        if let lastGood, urls.contains(lastGood) { urls.insert(lastGood, at: 0) }
        return urls.first { url in
            guard Self.usable(url) else { return false }
            if RosterEntry.isRelay(url) {
                guard !corePub.isEmpty || !(customEntry?.core_pub ?? "").isEmpty || !(adopted?.corePub ?? "").isEmpty else { return false }
                return !Binding.mismatch(bound: boundHost, got: URL(string: url)?.lastPathComponent ?? "")
            }
            return !RosterEntry.isLoopback(url)
        }
    }

    func startup(hasToken: Bool, localData: Bool) -> Startup {
        guard hasToken, !firstOpenPending, base != nil, boundHost.isEmpty || Binding.valid(boundHost) else { return .unconfigured }
        if let m = adopted, m.hostId != OwnMachineEntry.soloHostID {
            guard !boundLocal, Binding.valid(m.hostId), !Binding.mismatch(bound: boundHost, got: m.hostId) else { return .unconfigured }
        }
        if ownsLocalCore { return localData ? .local : .unconfigured }
        return .remote
    }

    private static let lock = NSLock()
    nonisolated(unsafe) private static var active = ShellBinding()
    static var current: ShellBinding { lock.withLock { active } }

    /// 尚未通过登录的新地址只在内存中试用。退出、断网或失败都保留上一次完整的磁盘绑定。
    static func stage(_ candidate: ShellBinding = ShellBinding()) {
        lock.withLock {
            active = candidate
            active.firstOpenPending = true
        }
    }

    /// 只有一个写入口。refresh 轮换和换主机不得分次写，否则中断后会拿旧机凭据连新机。
    @discardableResult
    static func update(refresh: String? = nil, secret: String? = nil, replace: Bool = false,
                       _ edit: (inout ShellBinding) -> Void) -> Bool {
        lock.withLock {
            var next = active
            edit(&next)
            if refresh == nil && secret == nil && !replace {
                if next == active { return true }
                if active.firstOpenPending { active = next; return true }
            }
            guard let data = try? JSONEncoder().encode(next),
                  SecretSession.commitBinding(data, refresh: refresh, secret: secret, replace: replace) else { return false }
            active = next
            return true
        }
    }

    private static let legacyKeys = ["roster", "core_url", "local_url", "core_pub", "custom_entry", "first_open_pending", "device_removed",
                                     "bound_host", "bound_local", OwnMachineEntry.key, "pam.coldstart.last_entry"]
    private static func removeLegacy(_ d: UserDefaults) { for key in legacyKeys { d.removeObject(forKey: key) } }

    @discardableResult
    static func reset(_ d: UserDefaults = .standard) -> Bool {
        // 写入空快照是重置的提交点。磁盘失败时保留旧文件、内存和旧偏好，用户可以重试。
        guard update(replace: true, { $0 = ShellBinding() }) else { return false }
        removeLegacy(d)
        for key in ["last_seq", "data_epoch", "pam.coldstart.last_chat", "pending_share_code"] { d.removeObject(forKey: key) }
        return true
    }

    /// Core 首次创建的身份必须与保存的绑定一致。目录为空、已退休或换成别的 Core 都不能自动拉起。
    static func matchesLocalIdentity(in dataDir: URL, host: String, corePub: String) -> Bool {
        guard !RetireMarker.exists(in: dataDir), !host.isEmpty || !corePub.isEmpty else { return false }
        let keyURL = dataDir.appendingPathComponent("keys/noise.key")
        guard let bytes = try? Data(contentsOf: keyURL), bytes.count == 32,
              let key = try? Curve25519.KeyAgreement.PrivateKey(rawRepresentation: bytes) else { return false }
        let pub = key.publicKey.rawRepresentation.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
            .trimmingCharacters(in: CharacterSet(charactersIn: "="))
        guard corePub.isEmpty || corePub == pub else { return false }
        return host.isEmpty || RelayPairing.verifyHostId(host, corePub: pub)
    }

    func allowsRecovery(in dataDir: URL) -> Bool {
        ownsLocalCore && !deviceRemoved && !firstOpenPending &&
            Self.matchesLocalIdentity(in: dataDir, host: boundHost, corePub: corePub)
    }

    /// 只在第一次启动读旧偏好。已有新版文件时，即使文件损坏，也不能从旧记录拼凑出一份新绑定。
    static func restore(defaults d: UserDefaults, bundleID: String, dataDir: URL) -> Startup {
        lock.withLock { active = ShellBinding() }
        guard let file = SecretFile.read(SecretSession.fileName) else { return .unconfigured }
        let modern = (file["version"] as? Int ?? 0) >= 2
        var profile = ShellBinding()
        if modern {
            guard let object = file["binding"] as? [String: Any],
                  let bytes = try? JSONSerialization.data(withJSONObject: object),
                  let saved = try? JSONDecoder().decode(ShellBinding.self, from: bytes) else { return .unconfigured }
            profile = saved
            removeLegacy(d)
        } else {
            func legacy<T: Decodable>(_ key: String) -> T? { d.data(forKey: key).flatMap { try? JSONDecoder().decode(T.self, from: $0) } }
            profile.roster = legacy("roster") ?? []
            profile.customEntry = legacy("custom_entry")
            profile.adopted = legacy(OwnMachineEntry.key)
            profile.boundHost = d.string(forKey: "bound_host") ?? ""
            profile.boundLocal = d.bool(forKey: "bound_local") || profile.adopted?.hostId == OwnMachineEntry.soloHostID
            profile.corePub = d.string(forKey: "core_pub") ?? ""
            profile.coreURL = d.string(forKey: "core_url")
            profile.lastGood = d.string(forKey: "pam.coldstart.last_entry")
            profile.firstOpenPending = d.bool(forKey: "first_open_pending")
            profile.deviceRemoved = d.bool(forKey: "device_removed")
            profile.nodeID = d.string(forKey: "node_id")
        }
        if profile.corePub.isEmpty { profile.corePub = profile.customEntry?.core_pub ?? profile.adopted?.corePub ?? "" }
        if profile.boundHost.isEmpty, let host = profile.adopted?.hostId ?? profile.customEntry?.host_id, Binding.valid(host) { profile.boundHost = host }
        // 同一次读取取得快照和凭据。刷新令牌和设备凭据任一存在都算可恢复凭据（只剩设备凭据时走 .secret 握手，
        // 不能因为 refresh_token 不在就踢回首次/重新加入）；历史系统凭据不能重新授权连接。
        let token = ((file["refresh_token"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let secret = ((file["device_secret"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty || !secret.isEmpty, !profile.firstOpenPending else { return .unconfigured }
        let localData = profile.ownsLocalCore && matchesLocalIdentity(in: dataDir, host: profile.boundHost, corePub: profile.corePub)
        let state = profile.startup(hasToken: true, localData: localData)
        guard state != .unconfigured else { return state }
        if modern { lock.withLock { active = profile } }
        else {
            guard update(refresh: token.isEmpty ? nil : token, secret: secret.isEmpty ? nil : secret, { $0 = profile }) else { return .unconfigured }
            removeLegacy(d)
        }
        if let node = profile.nodeID, !node.isEmpty, node != d.string(forKey: "node_id") { d.set(node, forKey: "node_id") }
        return state
    }
}
