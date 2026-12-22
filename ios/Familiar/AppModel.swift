// 连接状态（照 macos AppState 精简）：登录 / 刷新 / 新设备确认码、名册选路、原生长连接、被移除。
// iPhone 不常驻后台：进后台断开长连接、停掉循环；回前台重新选路连上（scenePhase 驱动，FamiliarApp）。
// 页面（WebContainer）从 pageBase 加载；中继只走 Noise 长连接、不转 HTTP，页面只能从局域网 / https 公网入口加载（FrontEntries）。
import Foundation
import SwiftUI

@MainActor
final class AppModel: ObservableObject {
    static let shared = AppModel()

    enum Screen: Equatable { case firstOpen, main }
    enum Link: Equatable { case connecting, online, offline(String) }

    @Published var screen: Screen
    @Published private(set) var link: Link = .connecting
    /// 页面候选（第一条先试，打不开换下一条）；空 = 只有中继，页面打不开
    @Published private(set) var pageCandidates: [String] = []
    @Published private(set) var approvalCode: String?
    @Published private(set) var approvalDeclined = false
    @Published private(set) var removed = Store.removed
    /// lan_only / too_many：登录被拒但不是令牌问题
    @Published private(set) var issue: String?
    /// 会话变了（登录、刷新）：WebContainer 把新会话推给页面
    @Published private(set) var sessionVersion = 0
    /// 要整页重载（换了 Core、口令链接）：WebContainer 重新注入 __PAM_NATIVE__ 再加载
    @Published private(set) var reloadVersion = 0

    private(set) var auth: AuthResult?
    private var coreLink: CoreLink?
    private var loop: Task<Void, Never>?
    private var refreshTask: Task<Void, Never>?
    private var approvalTask: Task<Bool, Never>?
    private var approvalRetry: CheckedContinuation<Void, Never>?
    private var loginBase: String?
    private var activeURL: String?
    private let stats = RouteStats()

    private init() {
        screen = Store.roster.isEmpty ? .firstOpen : .main
    }

    var device: DeviceIdentity { Store.device }
    var hasCore: Bool { !Store.roster.isEmpty }

    // MARK: 前后台

    /// 没同意告知页之前不连（ConsentCenter）
    func foreground() {
        guard ConsentCenter.shared.dataAgreed, screen == .main, loop == nil, !removed else { return }
        loop = Task { await runLoop() }
    }

    func background() {
        loop?.cancel()
        loop = nil
        coreLink?.close()
        coreLink = nil
        refreshTask?.cancel()
        approvalRetry?.resume(); approvalRetry = nil
    }

    private func restart() {
        background()
        foreground()
    }

    // MARK: 主循环

    private func runLoop() async {
        var failures = 0, drops = 0
        link = .connecting
        while !Task.isCancelled {
            if auth == nil, !(await refresh()) {
                if removed || Task.isCancelled { break }
                failures += 1
                link = .offline(offlineText)
                await sleep(Shell.backoff(failures: failures, drops: drops))
                continue
            }
            guard let entry = await pickEntry() else {
                failures += 1
                link = .offline(offlineText)
                await sleep(Shell.backoff(failures: failures, drops: drops))
                continue
            }
            let (why, ready) = await connect(entry)
            if Task.isCancelled { break }
            if ready { failures = 0; drops += 1 } else { failures += 1; stats.handshakeFail(entry.url) }
            if why == CoreLink.removedReason {
                markRemoved()
                return
            }
            if why == "unauthorized" || why.hasPrefix("hello 被拒") {
                if !(await refresh()) { auth = nil }
            }
            link = .offline(offlineText)
            await sleep(Shell.backoff(failures: failures, drops: drops))
        }
    }

    private var offlineText: String {
        switch issue {
        case "lan_only": return "这个入口只允许局域网里的设备登录"
        case "too_many": return "登录太频繁，稍后自动重试"
        default: return "连不上你的 Familiar，正在重试"
        }
    }

    private func sleep(_ s: TimeInterval) async {
        guard s > 0 else { return }
        try? await Task.sleep(nanoseconds: UInt64(s * 1_000_000_000))
    }

    /// 名册里的入口一起探 health，按档位和质量选一条（RoutePick）；中继要有 Core 公钥才连得上
    private func pickEntry() async -> RosterEntry? {
        let pin = Store.corePub
        let entries = Store.roster.filter { !RosterEntry.isLoopback($0.url) && (pin != nil || !RosterEntry.isRelay($0.url)) }
        guard !entries.isEmpty else { return nil }
        let i = await RoutePick.pick(entries.map(\.url), kinds: entries.map(\.resolvedKind), stats: stats) { await CoreHTTP.healthy($0) }
        return i.map { entries[$0] }
    }

    /// 连上一条入口，等它断开；返回断开原因和期间有没有 hello_ok
    private func connect(_ entry: RosterEntry) async -> (String, Bool) {
        guard let a = auth else { return ("没有令牌", false) }
        var ready = false
        let why: String = await withCheckedContinuation { c in
            let l = CoreLink(entry: entry, accessToken: a.access, device: device,
                             pin: Store.corePub.flatMap { NoiseXX.pin(fromB64url: $0) },
                             lastSeq: { Store.lastSeq }, saveSeq: { Store.lastSeq = $0 })
            l.onReady = { [weak self] _ in
                guard let self else { return }
                ready = true
                self.stats.handshakeOk(entry.url)
                self.activeURL = entry.url
                Store.lastGood = entry.url
                self.link = .online
                self.updatePage(active: entry.url)
                NodeHost.shared.onChange = { [weak l] in Task { await l?.registerNode() } }
            }
            l.onPong = { [weak self] rtt in if let rtt { self?.stats.echo(entry.url, rtt: rtt) } }
            l.onClose = { why in c.resume(returning: why) }
            coreLink = l
            l.connect()
        }
        if coreLink?.entry == entry { coreLink = nil }
        return (why, ready)
    }

    /// 页面候选按当前入口更新；已经在候选里的页面不整页换（页面自己的 WebSocket 会重新选路）
    private func updatePage(active: String) {
        let c = FrontEntries.candidates(active: active, roster: Store.roster.map(\.url).filter { !RosterEntry.isLoopback($0) }, onLocal: false)
        if c != pageCandidates { pageCandidates = c }
    }

    // MARK: 登录 / 刷新

    /// 登录 / 刷新试哪些地址：当前的、上次连上的在前；中继换成公网入口；回环地址不要（那是 Core 机器自己）
    private func authTargets() -> [String] {
        let known = Store.roster.map(\.url)
        var seen = Set<String>()
        return ([activeURL, loginBase, Store.lastGood].compactMap { $0 } + known)
            .filter { !RosterEntry.isLoopback($0) }
            .flatMap { RosterEntry.httpBases($0, known: known) }
            .filter { !RosterEntry.isRelay($0) && seen.insert($0).inserted }
    }

    @discardableResult
    func refresh() async -> Bool {
        if removed { return false }
        guard let rt = auth?.refresh ?? Keychain.get() else { return await autoLogin() }
        var rejected = false
        for base in authTargets() {
            do {
                let a = try await CoreHTTP.refresh(base, token: rt, nodeID: device.nodeID)
                loginBase = base
                apply(a)
                return true
            } catch CoreError.deviceRemoved {
                markRemoved()
                return false
            } catch CoreError.lanOnly {
                issue = "lan_only"
            } catch CoreError.tooMany {
                issue = "too_many"
            } catch CoreError.http(let code, _) where code == 401 || code == 403 {
                rejected = true
            } catch {
                continue
            }
        }
        return rejected ? await autoLogin() : false
    }

    /// 免登录（局域网 auto_login）；公网入口回 401 / 503 时转新设备确认码
    func autoLogin(rejoin: Bool = false) async -> Bool {
        var needApproval: String?
        for base in authTargets() {
            do {
                let a = try await CoreHTTP.login(base, device: device, rejoin: rejoin)
                loginBase = base
                apply(a)
                return true
            } catch CoreError.deviceRemoved {
                markRemoved()
                return false
            } catch CoreError.lanOnly {
                issue = "lan_only"
            } catch CoreError.tooMany {
                issue = "too_many"
            } catch CoreError.http(let c, _) where c == 401 || c == 503 {
                if needApproval == nil { needApproval = base }
            } catch {
                continue
            }
        }
        guard let base = needApproval else { return false }
        return await awaitApproval(base)
    }

    /// 拿确认码、长轮询直到已登录设备允许；被拒 / 过期停住等用户点「重新申请」
    private func awaitApproval(_ base: String) async -> Bool {
        defer { approvalCode = nil; approvalDeclined = false }
        while !Task.isCancelled {
            guard let req = try? await CoreHTTP.loginRequest(base, device: device) else { return false }
            approvalCode = req.code
            approvalDeclined = false
            do {
                while !Task.isCancelled {
                    let asked = Date()
                    if let a = try await CoreHTTP.loginPoll(base, id: req.id, secret: req.secret) {
                        loginBase = base
                        apply(a)
                        return true
                    }
                    let left = 2 - Date().timeIntervalSince(asked)
                    if left > 0 { await sleep(left) }
                }
            } catch {
                approvalDeclined = true
                await withCheckedContinuation { approvalRetry = $0 }
            }
        }
        return false
    }

    func requestApprovalAgain() { approvalRetry?.resume(); approvalRetry = nil }

    /// 确认码页「取消」：停掉等待，回首次打开页（可以换加入链接 / 别的入口）
    func cancelApproval() {
        approvalTask?.cancel()
        approvalRetry?.resume(); approvalRetry = nil
        approvalCode = nil
        if screen == .main { returnToFirstOpen() }
    }

    private func apply(_ a: AuthResult) {
        auth = a
        issue = nil
        if removed { removed = false; Store.removed = false }
        Keychain.set(a.refresh)
        Store.ownerID = a.ownerID
        if !a.corePub.isEmpty { Store.corePub = a.corePub }
        if !a.roster.isEmpty { Store.roster = normalized(a.roster) }
        sessionVersion += 1
        refreshTask?.cancel()
        let wait = UInt64(max(60, a.expiresIn - 120)) * 1_000_000_000
        refreshTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: wait)
            guard !Task.isCancelled else { return }
            _ = await self?.refresh()
        }
        if pageCandidates.isEmpty, let b = activeURL ?? loginBase { updatePage(active: b) }
    }

    /// Core 没配 public_url 时名册里是它自己的 127.0.0.1：从 iPhone 看那不是它，换成实际登录地址；按 URL 去重
    private func normalized(_ given: [RosterEntry]) -> [RosterEntry] {
        let base = loginBase ?? activeURL
        var out: [RosterEntry] = []
        for var e in given {
            if RosterEntry.isLoopback(e.url), let base { e.url = base; e.kind = nil }
            out.append(e)
        }
        if let base, !RosterEntry.isRelay(base), !out.contains(where: { $0.url == base }) {
            out.insert(RosterEntry(core_id: given.first?.core_id ?? "primary", url: base, priority: -1), at: 0)
        }
        var seen = Set<String>()
        return out.filter { seen.insert($0.url).inserted }.sorted { $0.priority < $1.priority }
    }

    private func markRemoved() {
        removed = true
        Store.removed = true
        auth = nil
        coreLink?.close()
    }

    /// 被移除后「重新连接」：带 rejoin 登录（公网入口转确认码）
    func rejoin() async -> Bool {
        removed = false
        Store.removed = false
        guard await autoLogin(rejoin: true) else {
            if auth == nil { removed = true; Store.removed = true }
            return false
        }
        reloadVersion += 1
        restart()
        return true
    }

    // MARK: 页面会话

    func webSession() -> [String: Any]? {
        guard let a = auth, let base = activeURL ?? loginBase ?? pageCandidates.first else { return nil }
        return Shell.webSession(auth: a, roster: Store.roster, base: base, nodeID: device.nodeID)
    }

    /// 页面自己刷新了令牌（session.save）：刷新令牌已轮换，原生跟着换
    func adoptWebSession(_ s: [String: Any]) {
        guard let a = try? CoreHTTP.parseAuth(s), a.refresh != auth?.refresh else { return }
        apply(a)
    }

    /// 设置 › 设备「退出登录」：Core 已作废这台的令牌（auth.logout），页面发 session.clear 来：丢掉本机存的令牌，重新走登录
    /// （局域网免登录照旧自动回来，别处出确认码页或口令登录）。入口、名册不动；设备仍在名册里
    func signedOutByWeb() {
        auth = nil
        Keychain.set(nil)
        refreshTask?.cancel()
        restart()
    }

    // MARK: 首次打开

    /// 加入链接：按链接里的名册顺序逐条试；令牌被拒就停（换地址也没用）。返回给用户看的错误（nil = 成功）
    func join(_ j: FirstOpen.Join) async -> String? {
        for (i, a) in j.roster.enumerated() {
            do {
                let raw: [String: Any]
                do { raw = try await ClaimLogin.join(base: a.url, corePub: j.corePub, token: j.token, device: device) }
                catch ClaimLoginError.badResponse {  // 还不认 platform=ios 的旧 Core：改报 web 再试一次
                    raw = try await ClaimLogin.join(base: a.url, corePub: j.corePub, token: j.token, device: device.legacy())
                }
                let s = FirstOpen.joinSession(auth: raw, join: j, worked: i)
                let auth = try CoreHTTP.parseAuth(s)
                adoptNewCore(auth, base: a.url, corePub: s["core_pub"] as? String)
                return nil
            } catch ClaimLoginError.unauthorized {
                return "这个二维码或加入链接已经用过或过期了（只能用一次）。在电脑上 Familiar 的「设备」页点「添加手机」，重新生成一个再扫。"
            } catch {
                continue
            }
        }
        return "链接里的地址都连不上。确认电脑上的 Familiar 开着；iPhone 不和它在同一个网络时，电脑上要打开「在外面也能连回电脑」。"
    }

    /// 入口地址：局域网直接登录，公网入口转确认码。返回错误文案（nil = 成功）
    func connectEntry(_ e: FirstOpen.Entry) async -> String? {
        if e.hostId != nil { return "这是通道地址，要用电脑上生成的加入链接（familiar://join 开头）连接。" }
        guard await CoreHTTP.health(e.url, timeout: 8) != nil else {
            return "连不上 \(e.url)。确认电脑上的 Familiar 开着、iPhone 和它在同一个网络；不在一个网络时用加入链接。"
        }
        loginBase = e.url
        do {
            let a: AuthResult
            do { a = try await CoreHTTP.login(e.url, device: device) }
            catch CoreError.deviceRemoved { a = try await CoreHTTP.login(e.url, device: device, rejoin: true) }
            adoptNewCore(a, base: e.url, corePub: e.corePub)
            return nil
        } catch CoreError.lanOnly {
            return "这个入口只允许局域网里的设备登录。换成局域网地址，或用加入链接。"
        } catch CoreError.tooMany {
            return "登录太频繁，等一会儿再试。"
        } catch CoreError.http(let c, _) where c == 401 || c == 503 {
            let t = Task { await self.awaitApprovalNew(e) }
            approvalTask = t
            return await t.value ? nil : "没有完成确认。"
        } catch {
            return "登录失败：\(error.localizedDescription)"
        }
    }

    /// 首次打开时的确认码：等允许后才换 Core，取消就不动原来的
    private func awaitApprovalNew(_ e: FirstOpen.Entry) async -> Bool {
        guard await awaitApproval(e.url), let a = auth else { return false }
        adoptNewCore(a, base: e.url, corePub: e.corePub)
        return true
    }

    private func adoptNewCore(_ a: AuthResult, base: String, corePub: String?) {
        background()
        Store.forgetCore()
        stats.clear()
        activeURL = nil
        pageCandidates = []
        loginBase = base
        if let p = corePub, !p.isEmpty, a.corePub.isEmpty { Store.corePub = p }
        var a = a
        if a.roster.isEmpty { a.roster = [RosterEntry(core_id: "primary", url: base, priority: 0, kind: RosterEntry.kindOf(base))] }
        apply(a)
        screen = .main
        reloadVersion += 1
        foreground()
    }

    /// 页面里「扫码或粘贴加入链接 / 换一个入口」
    func returnToFirstOpen() {
        background()
        screen = .firstOpen
    }

    func backToMain() {
        guard hasCore else { return }
        screen = .main
        foreground()
    }

    /// 从别处点开的 familiar://join 链接：回首次打开页，由它填进去并连接
    @Published var pendingLink: String?

    func openJoinLink(_ s: String) {
        if screen == .main { returnToFirstOpen() }
        pendingLink = s
    }

    /// familiar://share?code=… 或剪贴板口令：记下，页面重载后读 __PAM_NATIVE__.pending_share_code
    func rememberShareCode(_ code: String) {
        Store.pendingShareCode = code
        if screen == .main { reloadVersion += 1 }
    }
}
