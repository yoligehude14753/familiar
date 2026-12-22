// 接通层的总入口（接口见 README.md）：收集事实 → LinkState 归成现在差哪一步；prepare() 把我自己能做的做掉
// （收配对文件、开本机连接、下载镜像、挂镜像）；自动化层报来的情况经 report(automation:) 记下。
import Foundation
import UIKit

@MainActor
final class LinkHub: ObservableObject {
    static let shared = LinkHub()

    @Published private(set) var facts = LinkFacts()
    @Published private(set) var readiness: LinkReadiness {
        didSet { if readiness != oldValue { for c in watchers.values { c.yield(readiness) } } }
    }
    /// 镜像下载进度 0...1
    @Published private(set) var downloadProgress: Double?

    let tunnel = LinkTunnel()
    private let launcher = LinkLauncher()
    private let keeper = LinkHold()
    private var watchers: [UUID: AsyncStream<LinkReadiness>.Continuation] = [:]
    private var preparing: Task<LinkReadiness, Never>?
    private var downloading: Task<Void, Never>?
    /// 这次挂镜像是我开的本机连接：挂好后关掉，不占着用户的 VPN
    private var openedTunnel = false
    /// 镜像文件校验过没有（算一次 17 MB 的哈希，不每次都算）
    private var imageOK: Bool?
    private let defaults = UserDefaults(suiteName: ControlLink.appGroup) ?? .standard

    private enum Key {
        static let mountedBoot = "link.mountedBootID"
        static let automation = "link.automation"
        static let automationBoot = "link.automationBootID"
    }

    private init() {
        readiness = LinkState.evaluate(LinkFacts())
        var f = LinkFacts()
        let v = ProcessInfo.processInfo.operatingSystemVersion
        f.os = (v.majorVersion, v.minorVersion)
        f.bootID = Self.bootID()
        f.mountedBootID = defaults.string(forKey: Key.mountedBoot)
        f.automation = Self.decode(defaults.string(forKey: Key.automation))
        f.automationBootID = defaults.string(forKey: Key.automationBoot)
        facts = f
        reload()
    }

    // MARK: 给 ios-ctl-node 的接口

    /// 现在能不能操控、不能的话差哪一步（不动手，只看）
    func current() -> LinkReadiness {
        reload()
        return readiness
    }

    /// 把我自己能做的做掉，最多等 timeout 秒，回做完以后的情况。同时只跑一个，重复调用等同一个。
    func prepare(timeout: TimeInterval = 150) async -> LinkReadiness {
        if let preparing { return await preparing.value }
        let task = Task { await self.runPrepare(timeout: timeout) }
        preparing = task
        let result = await task.value
        preparing = nil
        return result
    }

    /// 情况一变就给一份（先给一份现在的）；不再迭代时自动退订
    func changes() -> AsyncStream<LinkReadiness> {
        let id = UUID()
        let (stream, cont) = AsyncStream.makeStream(of: LinkReadiness.self, bufferingPolicy: .bufferingNewest(1))
        cont.onTermination = { _ in Task { @MainActor in LinkHub.shared.watchers[id] = nil } }
        watchers[id] = cont
        cont.yield(readiness)
        return stream
    }

    /// 手机任务进行中留在后台（phone.task 开始时 hold、结束时 release，按次数配对）
    func hold() { keeper.hold() }
    func release() { keeper.release() }

    /// 自动化层（ios-ctl-core）报来的情况，记在这次开机上
    func report(automation: AutomationFact) {
        facts.automation = automation
        facts.automationBootID = facts.bootID
        defaults.set(Self.encode(automation), forKey: Key.automation)
        defaults.set(facts.bootID, forKey: Key.automationBoot)
        reload()
    }

    /// 自动化层发现镜像没了（被卸载、或开机标识没变但其实重启过）：下次 prepare 重新挂
    func imageLost() {
        facts.mountedBootID = nil
        defaults.removeObject(forKey: Key.mountedBoot)
        reload()
    }

    // MARK: App 生命周期（ios-release 在操控版的 App 里调）

    /// App 启动、回到前台时调：收 Documents 里的配对文件，看本机连接；没挂镜像就在后台准备
    func foreground() {
        _ = LinkVault.importFromDocuments()
        Task {
            await tunnel.refresh()
            reload()
            if !facts.mountedThisBoot, facts.pairing != .missing { _ = await prepare() }
        }
    }

    /// 「用 Familiar 操控打开」的文件（.onOpenURL）；不是配对文件回 false
    @discardableResult
    func handleOpen(_ url: URL) -> Bool {
        guard url.isFileURL, (try? LinkVault.importFile(at: url)) != nil else { return false }
        facts.launcherCode = nil
        reload()
        Task { _ = await prepare() }
        return true
    }

    /// 引导页：选了一个文件
    func importPairing(from url: URL) -> Bool { handleOpen(url) }

    /// 引导页：打开本机连接
    func connectTunnel() async {
        await tunnel.connect()
        reload()
        if facts.tunnel == .connected || facts.tunnel == .connecting { _ = await prepare() }
    }

    /// 引导页：重试（下载失败、挂不上）
    func retry() {
        facts.launcherCode = nil
        if facts.imageFiles == .failed { facts.imageFiles = .missing; imageOK = nil }
        reload()
        Task { _ = await prepare() }
    }

    // MARK: 内部

    private func reload() {
        facts.pairing = LinkVault.pairing().map { .present($0.parsed.kind) } ?? (facts.pairing == .rejected ? .rejected : .missing)
        if facts.launcherCode == "pairing" { facts.pairing = .rejected }
        facts.tunnel = tunnel.fact
        if case .downloading = facts.imageFiles {} else {
            if imageOK == nil { imageOK = DiskImage.verify(LinkVault.diskImageDir) != nil }
            facts.imageFiles = imageOK == true ? .ready : (facts.imageFiles == .failed ? .failed : .missing)
        }
        let next = LinkState.evaluate(facts)
        if next != readiness { readiness = next }
    }

    private func runPrepare(timeout: TimeInterval) async -> LinkReadiness {
        let until = Date().addingTimeInterval(timeout)
        _ = LinkVault.importFromDocuments()
        reload()
        guard case .present = facts.pairing, !facts.mountedThisBoot, readiness.step != .unsupported else { return readiness }
        // 本机连接（用户在设置里关掉的不自己开）
        if facts.tunnel != .connected, !tunnel.endedByOwner, facts.tunnel != .unavailable {
            await tunnel.connect()
            if await tunnel.waitConnected(seconds: 15) { openedTunnel = true }
            reload()
            guard facts.tunnel == .connected else { return readiness }
        }
        // 镜像文件
        if facts.imageFiles != .ready {
            await downloadImage()
            reload()
            guard facts.imageFiles == .ready else { return readiness }
        }
        // 挂镜像
        await mount(until: until)
        reload()
        if facts.mountedThisBoot, openedTunnel {
            tunnel.disconnect()
            openedTunnel = false
        }
        return readiness
    }

    private func downloadImage() async {
        facts.imageFiles = .downloading(nil)
        downloadProgress = 0
        reload()
        let config = Bundle.main.url(forResource: "ControlLinkConfig", withExtension: "json").flatMap { try? Data(contentsOf: $0) }
        do {
            try await DiskImage.ensure(in: LinkVault.diskImageDir, sources: LinkConfig.sources(from: config), http: LinkHTTPSession(), progress: { done, total in
                Task { @MainActor in
                    let p = total > 0 ? Double(done) / Double(total) : nil
                    self.downloadProgress = p
                    if case .downloading = self.facts.imageFiles { self.facts.imageFiles = .downloading(p) }
                }
            })
            imageOK = true
            facts.imageFiles = .ready
        } catch {
            imageOK = false
            facts.imageFiles = .failed
        }
        downloadProgress = nil
    }

    private func mount(until: Date) async {
        guard LinkVault.pairing() != nil else { return }
        facts.mounting = true
        facts.launcherCode = nil
        reload()
        let (events, cont) = AsyncStream.makeStream(of: LinkLauncher.Event.self)
        do {
            try launcher.start(.init(pairing_file: LinkVault.pairingFile.path, ddi_dir: LinkVault.diskImageDir.path)) { cont.yield($0) }
        } catch {
            cont.finish()
        }
        // launcher 没网时自己一直退避重试：到点就收
        let deadline = Task { try? await Task.sleep(nanoseconds: UInt64(max(1, until.timeIntervalSinceNow) * 1e9)); cont.finish() }
        for await event in events {
            switch event.state {
            case "running":
                facts.mountedBootID = facts.bootID
                defaults.set(facts.bootID, forKey: Key.mountedBoot)
                facts.launcherCode = nil
            case "failed", "waiting_network":
                facts.launcherCode = event.code
                if event.code == "ddi_bad" {
                    // 文件坏了：删掉，下次重下（ddi.rs DDI_BAD_FIX）
                    try? FileManager.default.removeItem(at: LinkVault.diskImageDir)
                    imageOK = nil
                }
            default: break
            }
            reload()
            // failed 里只有「要用户动手」的才停；没网、超时之类 launcher 会自己再试
            if event.state == "running" || event.state == "idle" || (event.state == "failed" && event.code != nil) { break }
        }
        deadline.cancel()
        cont.finish()
        launcher.stop()
        facts.mounting = false
    }

    /// 这次开机的标识：kern.boottime 的秒数
    static func bootID() -> String {
        var tv = timeval()
        var size = MemoryLayout<timeval>.size
        var mib: [Int32] = [CTL_KERN, KERN_BOOTTIME]
        guard sysctl(&mib, 2, &tv, &size, nil, 0) == 0 else { return "" }
        return String(tv.tv_sec)
    }

    private static func encode(_ a: AutomationFact) -> String {
        switch a {
        case .unknown: "unknown"
        case .uiAutomationOff: "ui_automation_off"
        case .waitingForPasscode: "waiting_for_passcode"
        case .passcodeDeclined: "passcode_declined"
        case .ready: "ready"
        }
    }

    private static func decode(_ s: String?) -> AutomationFact {
        switch s {
        case "ui_automation_off": .uiAutomationOff
        case "waiting_for_passcode": .waitingForPasscode
        case "passcode_declined": .passcodeDeclined
        case "ready": .ready
        default: .unknown
        }
    }
}
