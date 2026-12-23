// 持久化：node_id、名册、last_seq、权限、前端地址存 UserDefaults；刷新令牌存应用专属 0600 文件（SecretsFile.swift，design.md §9）。
// 访问令牌只在内存（CoreClient 里）。
import Foundation

enum Policy: String, Codable, CaseIterable {
    case ask, allow, deny
    var label: String {
        switch self {
        case .ask: return L("每次询问")
        case .allow: return L("始终允许")
        case .deny: return L("始终拒绝")
        }
    }
}

enum Store {
    private static let d = UserDefaults.standard

    /// 设备身份持久化，重启不变（echo BUG-014 教训）。只在还没身份时生成一个，不做轮换。
    static var nodeID: String {
        if let v = d.string(forKey: "node_id") { return v }
        return freshNodeID()
    }

    /// 生成并落盘一个新的设备标识（没有语义，只负责写）。首次读取和显式轮换都走这里。
    private static func freshNodeID() -> String {
        let v = "mac-" + UUID().uuidString.lowercased().prefix(8)
        d.set(v, forKey: "node_id")
        return v
    }

    /// 换一个设备标识：旧值直接丢掉、重新生成并立刻落盘，返回新值（P0-3）。
    /// 这是一件「换一台机器」量级的动作：Core 上会多出一行新设备，旧那行的 perm.* 与配对都留在旧身份上。
    /// 所以只在两处显式调，别处一律保留原身份（否则设备列表出现重复条目、原设备的权限配置也丢）：
    ///   1. AppState.useOwnFamiliar（被移除页「用我自己的 Familiar」：换核 / 被移除后换机）
    ///   2. FirstOpenView 的 node_taken 脱困按钮「用新设备标识重试」
    /// 普通退出登录、设备被移除后点「重新连接」（AppState.rejoin）、重置本机设置（AppState.resetThisMac → forgetCore）都不换。
    @discardableResult
    static func rotateNodeID() -> String {
        freshNodeID()
    }

    /// 设备名：本机名；display_name 键（调试 / 测试构建用，免得测试设备的登录确认看着像这台 Mac 本身）优先
    static var displayName: String { d.string(forKey: "display_name").flatMap { $0.isEmpty ? nil : $0 } ?? Host.current().localizedName ?? "Mac" }

    /// 出厂默认入口（没连过 Core、名册还没拿到时用）：Info.plist 的 PamBootstrap（按优先级的地址数组，部署到自己的服务器只改那里），
    /// 也可 defaults write … bootstrap "url1,url2" 覆盖。代码里不认具体主机，入口类型一律按 RosterEntry.kindOf 判断。
    /// 安装包会被转给别人（分享页、下载页）：包里的入口只对自己连过那台 Core 的 Mac 生效（会话地址、存下的名册、自选入口里有它），
    /// 新装的 Mac 一律从首次分流开始，只能走配对进别人的 Core。defaults 里显式写的 bootstrap 是调试覆盖，照用。
    static var bootstrap: [String] {
        if let o = d.string(forKey: "bootstrap") { return clean(o.split(separator: ",").map(String.init)) }
        let seed = clean(Bundle.main.object(forInfoDictionaryKey: "PamBootstrap") as? [String] ?? [])
        return seedApplies(seed, own: ownURLs) ? seed : []
    }

    private static func clean(_ v: [String]) -> [String] {
        v.map { $0.trimmingCharacters(in: CharacterSet(charactersIn: " /")) }.filter { !$0.isEmpty }
    }

    /// 这台 Mac 自己连过的地址：上次会话地址、Core 下发后存下的名册、自选入口
    static var ownURLs: [String] {
        let saved = d.data(forKey: "roster").flatMap { try? JSONDecoder().decode([RosterEntry].self, from: $0) }?.map(\.url) ?? []
        return saved + [d.string(forKey: "core_url"), customEntry?.url].compactMap { $0 }
    }

    static func seedApplies(_ seed: [String], own: [String]) -> Bool {
        let mine = Set(clean(own))
        return seed.contains { mine.contains($0) }
    }

    /// 乙来源（user journey 2.4）：首次打开时剪贴板里识别到的共享算力链接，还没有 Core 时先记下，Core 就绪后由页面自动兑换
    /// （web 读 __PAM_NATIVE__.pending_share_code；浏览器里对应 localStorage pam.pending_share_code）。页面读到后经桥 share.pending.clear 清掉（之后由页面自己的暂存接手）
    static var pendingShareCode: String? {
        get { d.string(forKey: "pending_share_code").flatMap { $0.isEmpty ? nil : $0 } }
        set { if let v = newValue, !v.isEmpty { d.set(v, forKey: "pending_share_code") } else { d.removeObject(forKey: "pending_share_code") } }
    }

    /// 云端核心默认地址：core_url（defaults write … core_url URL 或 --args -core_url URL）优先，否则第一个出厂入口。
    static var defaultCoreURL: String { d.string(forKey: "core_url") ?? bootstrap.first ?? AppVariant.current.coreFallbackURL }

    /// 默认名册：core_url + 出厂入口，按给的顺序当优先级；连上后以 Core 给的名册为准。都连不上才拉起本地核。
    static var defaultRoster: [RosterEntry] {
        var seen = Set<String>()
        return ([defaultCoreURL] + bootstrap).filter { seen.insert($0).inserted }.enumerated()
            .map { RosterEntry(core_id: "bootstrap-\($0.offset)", url: $0.element, priority: $0.offset) }
    }

    /// 名册：自选入口（customEntry）恒排第一，其后是 Core 给的 / 出厂名册。自选入口单独存，不写进 roster 键，清掉后不残留。
    static var roster: [RosterEntry] {
        get {
            var v = (d.data(forKey: "roster").flatMap { try? JSONDecoder().decode([RosterEntry].self, from: $0) }).flatMap { $0.isEmpty ? nil : $0 } ?? defaultRoster
            v.sort { $0.priority < $1.priority }
            guard let c = customEntry else { return v }
            return [RosterEntry(core_id: customID, url: c.url, priority: -2)] + v.filter { $0.url != c.url }
        }
        set { d.set(try? JSONEncoder().encode(newValue.filter { $0.core_id != customID && $0.url != customEntry?.url }), forKey: "roster") }
    }

    /// 自选入口（设置 › 用我自己的机器，web pages/OwnMachine.tsx 经桥 entry.custom.set 写）：配对成功后的 <relay>/h/<host_id>。
    /// App 自己写 UserDefaults（custom_entry 键，JSON），不需要用户 defaults write；注入页面为 __PAM_NATIVE__.custom_entry。
    struct CustomEntry: Codable, Equatable { var url: String; var host_id: String?; var core_pub: String?; var saved_at: Double? }
    static let customID = "custom"
    static var customEntry: CustomEntry? {
        get {
            guard let data = d.data(forKey: "custom_entry"), var v = try? JSONDecoder().decode(CustomEntry.self, from: data) else { return nil }
            v.url = v.url.trimmingCharacters(in: CharacterSet(charactersIn: " /"))
            return v.url.isEmpty ? nil : v
        }
        set {
            if let v = newValue, !v.url.trimmingCharacters(in: CharacterSet(charactersIn: " /")).isEmpty { d.set(try? JSONEncoder().encode(v), forKey: "custom_entry") }
            else { d.removeObject(forKey: "custom_entry") }
        }
    }

    /// 这台设备加入的那台 Familiar（host_id，登录响应给的）：第一次登录成功时记下，之后登录 / 刷新 / 握手都带上（bound），
    /// 对不上就不连、不换（docs/design/one-core-per-user.md）。boundLocal：当时是经本机回环绑上的（绑的就是本机核，本机核回退才合理）
    static var boundHost: String {
        get { d.string(forKey: "bound_host") ?? "" }
        set { newValue.isEmpty ? d.removeObject(forKey: "bound_host") : d.set(newValue, forKey: "bound_host") }
    }
    static var boundLocal: Bool {
        get { d.bool(forKey: "bound_local") }
        set { d.set(newValue, forKey: "bound_local") }
    }

    /// Core 的 Noise 静态公钥（base64url）：连 /v1/noise 时钉住
    static var corePub: String {
        get { d.string(forKey: "core_pub") ?? "" }
        set { d.set(newValue, forKey: "core_pub") }
    }

    static var lastSeq: Int {
        get { d.integer(forKey: "last_seq") }
        set { d.set(newValue, forKey: "last_seq") }
    }

    /// Core 的数据纪元（hello_ok.epoch）：hello 带上，别的设备重置 / 导入后对不上，Core 回 reset
    static var dataEpoch: String {
        get { d.string(forKey: "data_epoch") ?? "" }
        set { d.set(newValue, forKey: "data_epoch") }
    }

    /// 本地核地址；平时待命，云端两台都不可用时接管（design.md §5.1）。
    static var localURL: String {
        get { d.string(forKey: "local_url") ?? AppVariant.current.coreFallbackURL }
        set { d.set(newValue, forKey: "local_url") }
    }

    /// 显式 local_cmd 保留给开发；默认入口随 .app 打包，路径含空格也不经 shell 拆错。
    static var localCommandOverride: String? {
        let value = d.string(forKey: "local_cmd")?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return value.isEmpty ? nil : value
    }
    static var localCommand: String {
        get {
            localCommandOverride ?? "/bin/bash '" + LocalCore.runtimeURL.appendingPathComponent("run-core").path.replacingOccurrences(of: "'", with: "'\\''") + "'"
        }
        set { d.set(newValue, forKey: "local_cmd") }
    }

    /// 前端地址覆盖（开发时指向 Vite dev server）；空 = 用当前核心的 GET /。
    /// 「接受算力分享」已处理过的口令（确认框显示过，或 Core 说已经加过；页面经桥 share.pending.clear {handled} 记进来，最多 50 条）：
    /// 启动 / 首次分流页读剪贴板时不再把这些口令记成待兑换，免得剪贴板里留着同一个口令就每次启动都弹
    static var handledShareCodes: [String] {
        get { d.stringArray(forKey: "handled_share_codes") ?? [] }
        set { d.set(newValue, forKey: "handled_share_codes") }
    }

    /// 用户明确点过「不用这条算力」的口令（规范形，最新在前，最多 50 条）。
    /// 与 handledShareCodes 分开存：那份是「问过 / 兑换过，别再自动问」，这份是「用户说了不要」——
    /// 换核（useOwnFamiliar）本来会把上一次问过的码重新记成待兑换，但显式拒绝不该被换核这个动作推翻，
    /// 只有用户重新粘贴同一条（或换成另一条新码）才允许再进队列。重置本机设置也不清它。
    static var rejectedShareCodes: [String] {
        get { d.stringArray(forKey: "rejected_share_codes") ?? [] }
        set { d.set(newValue, forKey: "rejected_share_codes") }
    }

    /// 忘掉原来连的那台 Core：名册、会话地址、Core 公钥、自选入口、序号、首次分流标记、绑定关系一起清；没了这些，包里的入口也不再生效（bootstrap）。
    /// 这里**不换设备标识**：清入口不等于换一台机器。node_id 一变，Core 上就多一行新设备，原设备的 perm.* 与配对全留在旧身份上，
    /// 而「重置本机设置」的语义只是重置这台 Mac 自己的设置（AppState.resetThisMac），重置后用口令 / 加入链接连回同一台 Familiar 必须还是同一台设备。
    /// 真要换身份只有两处，由调用方显式调 Store.rotateNodeID()：AppState.useOwnFamiliar 与「用新设备标识重试」。
    static func forgetCore() {
        for k in ["roster", "core_url", "core_pub", "custom_entry", "last_seq", "first_open_pending", "device_removed", "bound_host", "bound_local"] { d.removeObject(forKey: k) }
    }

    /// 这台设备已在设备页被移除（settings-devices §7.4）：落盘，重启后也不再自动登录，等用户点「重新连接」
    static var deviceRemoved: Bool {
        get { d.bool(forKey: "device_removed") }
        set { d.set(newValue, forKey: "device_removed") }
    }

    /// 分流页贴的入口 / 加入链接还没连上过：连接页 / 「需要重新加入」页给「换一个入口」回分流页；第一次连上就清掉（AppState）
    static var firstOpenPending: Bool {
        get { d.bool(forKey: "first_open_pending") }
        set { d.set(newValue, forKey: "first_open_pending") }
    }

    /// 乙链路（2.4）：启动时剪贴板识别到的 FAMILIAR- 口令；连上 Core 后自动兑换（4.4），兑换后清空
    /// 调试开关「只走公网入口」（模拟在外面的 Wi-Fi）：名册只用 https 入口，不碰局域网 / tailnet，也不起、不切本地核。
    /// pin_entry 非空时只用这一条入口（逐条实测 CF / edge1 / 中继）。defaults write <bundle id> public_only -bool YES；默认关，界面上没有入口
    static var publicOnly: Bool { d.bool(forKey: "public_only") || pinEntry != nil }
    static var pinEntry: String? { d.string(forKey: "pin_entry").map { $0.trimmingCharacters(in: CharacterSet(charactersIn: " /")) }.flatMap { $0.isEmpty ? nil : $0 } }

    /// 前端地址覆盖；release 构建恒为空（DevOverride.swift）
    static var webOverride: String {
        get { DevOverride.effective(d.string(forKey: "web_override")) }
        set { d.set(newValue, forKey: "web_override") }
    }

    /// 本机动作三档，按能力存（settings-permissions 4.3、4.13）：perm.<能力>，键名不跟版本走，OTA 覆盖安装后还在。
    /// 没设过的默认始终允许（本机能力不在应用内另要授权，系统授权由 macOS 弹）；只在用户改档时写入。
    static func policy(capability: String) -> Policy {
        migratePerms()
        return Policy(rawValue: d.string(forKey: "perm." + capability) ?? "") ?? .allow
    }

    static func setPolicy(capability: String, _ p: Policy) {
        migratePerms()  // 先迁完再写：否则迁移还没跑过时，用户刚选的「每次询问」会被 v3 清掉
        d.set(p.rawValue, forKey: "perm." + capability)
    }

    /// 被屏蔽的文件夹（settings-permissions SP-24，照 Muse Blocked folders）：存解析过符号链接的绝对路径。
    /// 即使开了完全磁盘访问权限，Familiar 也不读、不改、不在里面运行命令；判断在 NodeCommands.blockedFolder。
    static var blockedFolders: [String] {
        get { d.stringArray(forKey: "perm.blocked_folders") ?? [] }
        set { d.set(newValue, forKey: "perm.blocked_folders"); syncBlockedFolders() }
    }

    /// 本机核、HA 本地核在这台 Mac 上跑命令：清单写进它们的数据目录 blocked_folders.json，Core 的沙箱据此拒读写（credpaths.blocked_folders）。
    /// 数据目录不存在（没装本机核）就不写；启动时也写一次，补上本机核装好之前改过的
    static func syncBlockedFolders() {
        guard let data = try? JSONSerialization.data(withJSONObject: blockedFolders) else { return }
        // 只有本机核一个常驻服务（旧的 HA 本地核 18810 已废弃，它的数据目录不再由我们写）
        for dir in [SoloCore.dataURL] where FileManager.default.fileExists(atPath: dir.path) {
            try? data.write(to: dir.appendingPathComponent("blocked_folders.json"), options: .atomic)
        }
    }

    /// 被屏蔽的 App（照 Muse Blocked apps）：存 App 名或 bundle id，不分大小写比。始终允许也不看、不操作它（NodeCommands.blockedApp）
    static var blockedApps: [String] {
        get { d.stringArray(forKey: "perm.blocked_apps") ?? [] }
        set { d.set(newValue, forKey: "perm.blocked_apps") }
    }

    /// 两步迁移，各只跑一次，v2 在前：
    /// v2 旧键 perm.<命令> → perm.<能力>：一个能力下的旧档位都相同就沿用，不同取最严（拒绝 > 询问 > 允许）；迁完删旧键。
    /// v3（ConsentOnce.clearAskPolicies）：v2 把没设过的旧命令按「每次询问」算，整项能力被推成询问，已分不清是不是用户选的，
    /// 所以值为询问的能力档位一律清回默认始终允许，拒绝和允许保留。
    static func migratePerms() {
        migratePermsV2()
        ConsentOnce.clearAskPolicies(d, capabilities: NodeCommands.capabilities)
    }

    private static func migratePermsV2() {
        guard !d.bool(forKey: "perm.migrated.v2") else { return }
        let rank: [Policy: Int] = [.allow: 0, .ask: 1, .deny: 2]
        for (cap, cmds) in NodeCommands.capabilityCommands {
            let set = cmds.filter { Policy(rawValue: d.string(forKey: "perm." + $0) ?? "") != nil }
            let olds = cmds.map { Policy(rawValue: d.string(forKey: "perm." + $0) ?? "") ?? .ask }  // 没设过的旧命令按旧默认“每次询问”算
            if !set.isEmpty, d.string(forKey: "perm." + cap) == nil,
               let strict = olds.max(by: { rank[$0]! < rank[$1]! }) {
                d.set(strict.rawValue, forKey: "perm." + cap)
            }
        }
        for c in NodeCommands.all.map(\.name) { d.removeObject(forKey: "perm." + c) }
        d.set(true, forKey: "perm.migrated.v2")
    }

    // MARK: 本机侧栏顺序和通知偏好

    /// 侧栏选项卡顺序（web lib/tabOrder.ts 的页面 key 数组）：页面按线路从不同地址加载，localStorage 按地址分开，存在壳里各线路共用一份
    /// （bugs-0.3.9.2 N11）。nil = 没存过（用默认顺序）；注入页面为 __PAM_NATIVE__.tab_order，页面经桥 tab_order.set 写。
    static var tabOrder: [String]? {
        get { d.stringArray(forKey: "web.tab_order") }
        set { if let v = newValue { d.set(v, forKey: "web.tab_order") } else { d.removeObject(forKey: "web.tab_order") } }
    }

    static let notifyKeys = ["enabled"]
    /// 总开关；没写过的一律开
    static var notifyPrefs: [String: Bool] {
        get { Dictionary(uniqueKeysWithValues: notifyKeys.map { ($0, d.object(forKey: "notify." + $0) as? Bool ?? true) }) }
        set { for k in notifyKeys { if let v = newValue[k] { d.set(v, forKey: "notify." + k) } } }
    }

    /// 总开关开着；category 参数保留签名兼容性但已忽略
    static func notifyAllowed(_ category: String?) -> Bool {
        return d.object(forKey: "notify.enabled") as? Bool ?? true
    }
}

/// 刷新令牌与设备凭据存**应用专属 0600 文件**（`~/Library/Application Support/Familiar/secrets/session.json`，
/// 见 SecretsFile.swift），不再进钥匙串：
///   * 开源用户本机 ad-hoc 编译 / HOME 隔离时 secd 回 -34018 / -25294，存也存不下、清也清不掉；
///   * 正式包每次 OTA 更新 CDHash 变了，老钥匙串条目还会再弹一次「始终允许」。
/// 主路径只读文件（零 SecItem）；文件不存在时**最多迁移一次**旧钥匙串条目（KeychainGate 守门，读完写
/// migrated_from_keychain=1，此后永不读），所以登录状态照旧跨启动保留——这是底线，不接受「不记住登录」的降级。
/// 类型名沿用 Keychain（AppState / PamMacApp / FirstRun 都按这套 API 调），实现已经不是钥匙串了。
enum Keychain {
    /// 读写串行队列：拿令牌 / 写令牌不跟主线程抢，退出前 flush() 等它写完
    private static let queue = DispatchQueue(label: "dev.yoli.pam.secrets")

    /// 条目名 / 迁移来源按 bundle id 分（规则见 FirstRun.keychainService）：中文包沿用旧条目，英文包 / 测试构建各用各的
    private static var bundleID: String { FirstRun._testBundleID ?? Bundle.main.bundleIdentifier ?? "" }

    static func get() async -> String? {
        await withCheckedContinuation { c in
            queue.async { c.resume(returning: SecretSession.load(bundleID: bundleID).refresh) }
        }
    }

    /// 同一台设备的长期凭据（内存里不必留：只在 4401 回退那一次读）
    static func deviceSecret() async -> String? {
        await withCheckedContinuation { c in
            queue.async { c.resume(returning: SecretSession.load(bundleID: bundleID).secret) }
        }
    }

    /// 存刷新令牌；nil = 清掉（过期令牌被 Core 拒、重置本机设置、换核都走这里）
    static func set(_ token: String?) {
        queue.async { _ = SecretSession.setToken(token, bundleID: bundleID) }
    }

    static func setDeviceSecret(_ secret: String?) {
        queue.async { _ = SecretSession.setSecret(secret, bundleID: bundleID) }
    }

    /// 退出登录：文件里的会话凭据一起清（刷新令牌 + 设备凭据）。
    /// 其他「换入口 / 令牌作废」只清刷新令牌（set(nil)）：设备凭据还要留给契约 2 的 hello 回退。
    static func clearSession() {
        queue.async { _ = SecretSession.clearSession(bundleID: bundleID) }
    }

    /// 同步清掉凭据文件里的 refresh_token + device_secret（重置本机设置）：立刻落盘，避免紧接着的首启判定或立刻退出又读到旧凭据。
    static func clearSessionNow() {
        queue.sync { _ = SecretSession.clearSession(bundleID: bundleID) }
    }

    /// 启动期清理无凭据残骸：只清已有文件里的 refresh_token / device_secret，不新建文件、不把旧迁移标记钉成已迁移
    /// （旧钥匙串这次读不出明确答复时留给下次 P5 补迁，绝不封死老用户登录）。
    static func clearDanglingCredentialRemnants() {
        queue.sync { _ = SecretSession.clearDangling(bundleID: bundleID) }
    }

    /// 首启判断用：文件里存过刷新令牌没有（没有文件时在调用线程做那一次迁移；迁移撞上授权框也只可能一次）
    static func hasToken(bundleID: String) -> Bool { SecretSession.hasToken(bundleID: bundleID) }

    /// 退出前等写完（applicationWillTerminate 调），否则轮换后的刷新令牌没落盘，下次启动用作废的旧令牌被 401 登出。
    static func flush() { queue.sync {} }
}
