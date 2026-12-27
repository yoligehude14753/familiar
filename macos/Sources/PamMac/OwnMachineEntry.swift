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
        guard let data = d.data(forKey: key) else { return nil }
        return try? JSONDecoder().decode(AdoptedMachine.self, from: data)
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

    /// 接管后的连接顺序：上次成功地址 → 这台 Core 下发的名册（剔除出厂 bootstrap，保持原 priority）→ 中继入口 <relayURL>/h/<hostId>。
    /// 出厂地址任何情况下都不放进来；按地址去重。没接管过原样返回 roster，老用户行为不变。
    static func connectionPlan(adopted: AdoptedMachine?, roster: [RosterEntry], bootstrap: [String]) -> [RosterEntry] {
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

    /// 是否存在「外部绑定」：明确绑过外部 Familiar（bound_host 非空且不是仅本机 bound_local），
    /// 或保存的 roster 里含非 loopback 外部入口，或自选入口 custom_entry 非空。
    /// 无凭据时这类状态更像令牌丢失而不是本机空态残骸：必须保留 roster / bound_host / core_pub / last_seq / node_id
    /// 并进入 reverify，绝不能调用 Store.forgetCore()。
    static func hasExternalBinding(boundHost: String, boundLocal: Bool, rosterURLs: [String], hasCustomEntry: Bool) -> Bool {
        let host = boundHost.trimmingCharacters(in: .whitespacesAndNewlines)
        if !host.isEmpty, !boundLocal { return true }
        if hasCustomEntry { return true }
        return rosterURLs.contains { url in
            let u = url.trimmingCharacters(in: .whitespacesAndNewlines)
            return !u.isEmpty && !RosterEntry.isLoopback(u)
        }
    }

    /// 只有真正空态残骸才进首次：无会话、无刷新令牌、无设备凭据、无外部绑定、本机核不在、公开包无 bootstrap。
    /// 老用户保护：有刷新令牌或设备凭据（可恢复凭据），或接管的是本机核且数据目录 / plist 还在 → 保持非首次。
    /// 无凭据但存在外部绑定 → 也保持非首次（交给 AppState 置 reverify，保留外部绑定等待重新验证）。
    /// 公开包（bootstrap 为空）下只剩本机 loopback / 无凭据 mac-solo 接管记录且本机核不在，才是干净首次态。
    /// bootstrap 省略 = 当公开包（老测试沿用）；localCorePresent = 本机核数据目录或 plist 存在 / 本机核已装。
    static func isFirstRun(hasSession: Bool, hasRefreshToken: Bool, hasRoster: Bool, adopted: AdoptedMachine?,
                           bootstrap: [String] = [], localCorePresent: Bool = false,
                           hasDeviceSecret: Bool = false, hasExternalBinding: Bool = false) -> Bool {
        guard bootstrap.isEmpty else { return false }
        if hasSession || hasRefreshToken || hasDeviceSecret { return false }
        if hasExternalBinding { return false }
        if let a = adopted {
            if a.hostId.trimmingCharacters(in: .whitespacesAndNewlines) == soloHostID {
                // 本机核数据目录 / plist 还在：老用户的本机核，保持正常启动；否则是悬挂记录，进首启
                return !localCorePresent
            }
            // 外部自有机器接管记录：保持原有非首次（不把它当成本机核残骸清掉）
            return false
        }
        // 没有接管记录：本机核还在（数据 / plist）就不算干净首次；否则无论是否只剩旧 roster 都进首次
        return !localCorePresent
    }

    /// 启动期是否需要静默清理「悬挂的 mac-solo 接管 / 本机 loopback 旧 roster / 无凭据残骸」：
    /// 公开包 + 无会话 + 无刷新令牌 + 无设备凭据 + 无外部绑定 + 本机核不在 + 至少残留 roster 或 mac-solo 接管记录。
    /// 有可恢复凭据 / 外部绑定 / 外部自有机器接管记录都不清（外部绑定保留给 reverify）。
    static func shouldCleanDanglingStartup(hasSession: Bool, hasRefreshToken: Bool, hasRoster: Bool, adopted: AdoptedMachine?,
                                           bootstrap: [String] = [], localCorePresent: Bool = false,
                                           hasDeviceSecret: Bool = false, hasExternalBinding: Bool = false) -> Bool {
        guard bootstrap.isEmpty, !hasSession, !hasRefreshToken, !hasDeviceSecret, !hasExternalBinding, !localCorePresent else { return false }
        if let a = adopted, a.hostId.trimmingCharacters(in: .whitespacesAndNewlines) != soloHostID { return false }
        return hasRoster || adopted != nil
    }

    // MARK: 情况 D「在这台 Mac 上运行」：独立本机核 mac-solo 当成「已接管的自有机器」

    /// 独立核的 host_id 占位（没有中继、没有配对）；AppState 据此只连 lastOkURL，不起 HA 本地核、不回退出厂地址
    static let soloHostID = "mac-solo"

    static func adoptSolo(url: String, _ d: UserDefaults = .standard) {
        save(AdoptedMachine(hostId: soloHostID, corePub: "", relayURL: "", coreId: soloHostID,
                            adoptedAt: Date().timeIntervalSince1970 * 1000, lastOkURL: url), d)
    }
}
