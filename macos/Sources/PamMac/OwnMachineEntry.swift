// 「用自己的机器当 Core」接管后的连接策略（纯逻辑，无 UI、无网络）：首次不连出厂 heyi；连过一次就记住，之后每次启动自动连、不回退出厂地址。
// 用法：启动时 OwnMachineEntry.connectionPlan(adopted: load(), roster:, bootstrap:) 得到按顺序试的名册；
// 连上后 markReachable(base:hostId:)（严校 host_id：只有接管的那台才记，地址用这次真正连上的那个）；
// 配对刚存下接管记录那条路（OwnMachineModel.adopt）用 markReachable(url:)。
// 测试：bash macos/scripts/test_own_machine_entry.sh
import Foundation

/// 已接管的用户自有机器（配对认领成功后保存）
struct AdoptedMachine: Codable, Equatable {
    let hostId: String
    let corePub: String
    let relayURL: String
    let coreId: String?
    let adoptedAt: Double
    /// 最近一次连上的地址，下次启动直接先试它，省掉探测
    var lastOkURL: String?
}

enum OwnMachineEntry {
    static let key = "own_machine_adopted"

    static func load(_ d: UserDefaults = .standard) -> AdoptedMachine? {
        if d === UserDefaults.standard { return ShellBinding.current.adopted }
        return legacyAdoption(d)
    }

    private static func legacyAdoption(_ d: UserDefaults) -> AdoptedMachine? {
        guard let data = d.data(forKey: key) else { return nil }
        return try? JSONDecoder().decode(AdoptedMachine.self, from: data)
    }

    /// v0.6.3 换到远端时，本机服务若已停机，旧偏好仍可能留着 mac-solo。
    static func clearLegacySolo(_ d: UserDefaults) {
        guard let adopted = legacyAdoption(d), allowsLocalCore(adopted: adopted) else { return }
        d.removeObject(forKey: key)
    }

    static func save(_ m: AdoptedMachine, _ d: UserDefaults = .standard) {
        if d === UserDefaults.standard { ShellBinding.update { $0.adopted = m }; return }
        if let data = try? JSONEncoder().encode(m) { d.set(data, forKey: key) }
    }

    /// 加入了别处的 Familiar、本机独立核退休后：不再算「已接管的自有机器」（LocalRetire，docs/design/one-core-per-user.md）
    static func clear(_ d: UserDefaults = .standard) {
        if d === UserDefaults.standard { ShellBinding.update { $0.adopted = nil }; return }
        d.removeObject(forKey: key)
    }

    /// 连上后记下这次成功的地址（AppState.apply）：只认接管的那台 Familiar（hostId 对不上就不动，绝不让别的 Familiar 的地址
    /// 挤进接管记录），地址用调用方实际连上的那个（base），不是名册 / 刷新列表里另外挑的。
    /// 本机核（占位 hostId = soloHostID）只记回环地址：它的 host_id 是 Core 自己签的，和占位符对不上，用地址判
    static func markReachable(base: String, hostId: String, _ d: UserDefaults = .standard) {
        guard var m = load(d), accepts(m, hostId: hostId, url: base) else { return }
        let u = base.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !u.isEmpty, norm(m.lastOkURL ?? "") != norm(u) else { return }
        m.lastOkURL = u
        save(m, d)
    }

    /// 接管记录里的那台是不是这次连上的：真机按 host_id 严格相等；本机核按回环地址
    static func accepts(_ m: AdoptedMachine, hostId: String, url: String) -> Bool {
        let mine = m.hostId.trimmingCharacters(in: .whitespaces).lowercased()
        let got = hostId.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if mine == soloHostID { return RosterEntry.isLoopback(url) }
        return Binding.valid(got) && got == mine
    }

    /// 配对 / 装好本机核时刚存下接管记录（OwnMachineModel.adopt 那条路：记录就是刚连上的这台），只校地址；
    /// 新写的记录一定会先于这个调用落盘，所以这里不再要求调用方带 host_id
    static func markReachable(url: String, _ d: UserDefaults = .standard) {
        guard var m = load(d) else { return }
        let u = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !u.isEmpty, norm(m.lastOkURL ?? "") != norm(u) else { return }
        m.lastOkURL = u
        save(m, d)
    }

    /// 比较地址时忽略末尾斜杠和大小写
    private static func norm(_ u: String) -> String {
        var s = u.trimmingCharacters(in: .whitespaces).lowercased()
        while s.hasSuffix("/") { s.removeLast() }
        return s
    }

    /// 本机绑定只走当前渠道的回环。名册里的 LAN 地址供其他设备使用，不能和本机回环竞速。
    /// 远端接管后的连接顺序：上次成功地址 → 这台 Core 下发的名册（剔除出厂 bootstrap，保持原 priority）→ 中继入口 <relayURL>/h/<hostId>。
    /// 出厂地址任何情况下都不放进来；按地址去重。没接管过原样返回 roster，老用户行为不变。
    static func connectionPlan(adopted: AdoptedMachine?, roster: [RosterEntry], bootstrap: [String],
                               boundLocal: Bool = false, variant: AppVariant = .current) -> [RosterEntry] {
        if ownsLocalCore(adopted: adopted, boundLocal: boundLocal) {
            return [RosterEntry(core_id: adopted?.coreId ?? soloHostID, url: variant.soloURL, priority: 0, kind: "local")]
        }
        guard let a = adopted else { return roster }
        let factory = Set(bootstrap.map(norm))
        let cid = a.coreId ?? "own-\(a.hostId)"
        var seen = Set<String>()
        var out: [RosterEntry] = []
        func add(_ e: RosterEntry) {
            let n = norm(e.url)
            guard !n.isEmpty, !factory.contains(n), seen.insert(n).inserted else { return }
            out.append(e)
        }
        let own = roster.filter { $0.core_id.hasPrefix("bootstrap-") == false && !factory.contains(norm($0.url)) }
            .sorted { $0.priority < $1.priority }
        let low = own.map(\.priority).min() ?? 0
        if let last = a.lastOkURL {
            add(RosterEntry(core_id: cid, url: last, priority: low - 1, kind: RosterEntry.kindOf(last)))
        }
        own.forEach(add)
        var relay = a.relayURL
        while relay.hasSuffix("/") { relay.removeLast() }
        if !relay.isEmpty {
            let u = "\(relay)/h/\(a.hostId)"
            add(RosterEntry(core_id: cid, url: u, priority: (own.map(\.priority).max() ?? low) + 1, kind: "relay"))
        }
        return out
    }

    /// 接管了自己的机器就不拉起本地核顶替它。唯一例外是本机核 mac-solo：它本身就是「这台 Mac 上的 Core」，
    /// 不是外部远端机器，必须允许 SoloCore.ensureRunning / W6 登录项自愈正常跑到。
    static func allowsLocalCore(adopted: AdoptedMachine?) -> Bool {
        guard let a = adopted else { return true }
        return a.hostId.trimmingCharacters(in: .whitespacesAndNewlines) == soloHostID
    }

    static func ownsLocalCore(adopted: AdoptedMachine?, boundLocal: Bool) -> Bool {
        adopted == nil ? boundLocal : allowsLocalCore(adopted: adopted)
    }

    /// 外部主机和自选入口都要保留。归属未确认时，非回环地址和中继也要保留。
    /// 无凭据时这类状态更像令牌丢失而不是本机空态残骸：必须保留 roster / bound_host / core_pub / last_seq / node_id
    /// 并进入 reverify，绝不能调用 Store.forgetCore()。
    static func hasExternalBinding(boundHost: String, boundLocal: Bool, rosterURLs: [String], hasCustomEntry: Bool,
                                   adopted: AdoptedMachine? = nil) -> Bool {
        let host = boundHost.trimmingCharacters(in: .whitespacesAndNewlines)
        if hasCustomEntry || (!host.isEmpty && !boundLocal) { return true }
        if let adopted { return !allowsLocalCore(adopted: adopted) }
        if !host.isEmpty { return !Binding.valid(host) }
        return rosterURLs.contains { url in
            let u = url.trimmingCharacters(in: .whitespacesAndNewlines)
            return !u.isEmpty && (!RosterEntry.isLoopback(u) || RosterEntry.isRelay(u))
        }
    }

    /// 本机核已删除时，只有明确属于它的凭据才失效。来源不明的凭据仍可恢复。
    /// 名册即使只有回环地址，也不能证明凭据属于这台 Mac。
    static func isFirstRun(hasSession: Bool, hasRefreshToken: Bool, hasRoster: Bool, adopted: AdoptedMachine?,
                           bootstrap: [String] = [], localCorePresent: Bool = false,
                           hasDeviceSecret: Bool = false, hasExternalBinding: Bool = false, boundLocal: Bool = false) -> Bool {
        guard bootstrap.isEmpty, !hasExternalBinding, !localCorePresent, allowsLocalCore(adopted: adopted) else { return false }
        if ownsLocalCore(adopted: adopted, boundLocal: boundLocal) { return true }
        return !hasSession && !hasRefreshToken && !hasDeviceSecret
    }

    /// 真正的新安装没有旧绑定可清。清理与首次分流共用同一组保护条件。
    static func shouldCleanDanglingStartup(hasSession: Bool, hasRefreshToken: Bool, hasRoster: Bool, adopted: AdoptedMachine?,
                                           bootstrap: [String] = [], localCorePresent: Bool = false,
                                           hasDeviceSecret: Bool = false, hasExternalBinding: Bool = false, boundLocal: Bool = false) -> Bool {
        guard hasRoster || adopted != nil || boundLocal else { return false }
        return isFirstRun(hasSession: hasSession, hasRefreshToken: hasRefreshToken, hasRoster: hasRoster, adopted: adopted,
                          bootstrap: bootstrap, localCorePresent: localCorePresent, hasDeviceSecret: hasDeviceSecret,
                          hasExternalBinding: hasExternalBinding, boundLocal: boundLocal)
    }

    // MARK: 情况 D「在这台 Mac 上运行」：独立本机核 mac-solo 当成「已接管的自有机器」

    /// 独立核的 host_id 占位。宿主 Mac 只连当前渠道的回环，不使用上次的网络地址。
    static let soloHostID = "mac-solo"

    static func adoptSolo(url: String, _ d: UserDefaults = .standard) {
        save(AdoptedMachine(hostId: soloHostID, corePub: "", relayURL: "", coreId: soloHostID,
                            adoptedAt: Date().timeIntervalSince1970 * 1000, lastOkURL: url), d)
    }
}
