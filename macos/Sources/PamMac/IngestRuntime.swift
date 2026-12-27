// C0 摄取在 App 里的运行时：把各 SyncSource 接到当前 Core 连接（ingest-schema §5：sources.register 登记、sources.publish 带游标上报），按轮调度；
// 接 FSEvents、EventKit / Contacts 变更、前台 App 切换三种事件触发增量；跟踪 agent.status，有进行中的回合时回填停在批边界（设计 §3「节奏与退让」）。
// 开关以 Core 为准（设置 › 数据源 → sources.set）：读取关的源不读不推，持续同步关的只响应 sources.sync（ingest.sync_requested）；默认都开（用户 11-09 定）。
// 换 Core 后水位为空才清掉本机游标重填。整源删除保留水位，避免重新采集用户删掉的内容。
// 缺完全磁盘访问时复用 SystemAccess 的引导（本次启动只提示一次）；日历 / 提醒 / 通讯录在第一次连上 Core 后向系统要一次授权。
// 前台被动观察：停留 ≥30 s 读一次焦点窗口的无障碍树（ScreenReader），AXDigest 降噪；密码管理器、用户屏蔽的 App、本 App 不读；不截图。
// 读图（docs/design/portrait.md §A）：screenshots / pictures 两个源排在最后，先截图后照片；取文字、缩图、传图的系统调用在这里注入（IngestImageReader）。
// 其他 AI 工具的会话（IngestAgents.swift）不走 SyncSource：Core 只下发身份密钥与允许来源，本机解析 worker 产出匿名计量后经 agents.ingest.aggregate 上报；这里只在连上时启动、断开时停。
import AppKit
import ApplicationServices
import Foundation

@MainActor
final class IngestHub {
    static let shared = IngestHub()

    let flags = IngestFlags()
    let store: IngestCursorStore
    let pim = IngestPIMStore()
    let files = FilesSource()
    let screen = ScreenSource()
    let images: ImageIndex
    let screenshots: ImagesSource
    let pictures: ImagesSource
    let agents = AgentReader()
    private(set) var runner: IngestRunner!
    private var client: CoreClient?
    private var connection = 0
    private var loop: Task<Void, Never>?
    private var fsWatcher: FSEventsWatcher?
    private var screenObserver: NSObjectProtocol?
    private var dwellTask: Task<Void, Never>?
    private var guidedFDA = false
    private var askedPIM = false
    /// 已登记给当前 Core 的 (permission, state)；变了才重新 sources.register
    private var registered: [String: String] = [:]
    private var listStale = true

    /// 每轮间隔；增量由各源自己的 forwardInterval 和事件触发决定
    static let tick: UInt64 = 15_000_000_000
    static let dwell: TimeInterval = 30
    /// 要完全磁盘访问才读得到的源
    static let fdaSources: Set<String> = ["safari", "bookmarks", "mail", "imessage", "files", "screenshots", "pictures"]

    private init() {
        SQLiteReader.sweepLeftovers()
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("\(AppVariant.current.supportDir)/ingest")
        store = IngestCursorStore(url: dir.appendingPathComponent("cursors.json"))
        images = ImageIndex(url: dir.appendingPathComponent("images_seen.json"))
        screenshots = ImagesSource(name: "screenshots", type: "screenshot", index: images)
        pictures = ImagesSource(name: "pictures", type: "photo", index: images)
        files.blocked = { Store.blockedFolders }
        // 文件源换了规则（0.3.9 C1）：旧规则回填过的按新规则再走一遍（有近 90 天和总量上限；Core 按 dedup_key 去重，已有的不会重复入库）
        var fc = store.get("files")
        if !fc.isEmpty, fc["rules"] != FilesSource.rules {
            fc["backfill_done"] = nil; fc["last"] = nil
            store.set("files", fc)
        }
        var sources: [SyncSource] = [SafariHistorySource()]
        sources += ChromiumHistorySource.all()
        sources += [BookmarksSource(), MailSource(), MessagesSource()]
        sources += pim.sources()
        sources += [files, screen, screenshots, pictures]
        let flags = self.flags
        images.blocked = { Store.blockedFolders }
        images.probe = ImageReader.probe
        images.screens = ImageReader.screens
        for s in [screenshots, pictures] {
            s.busy = { flags.busy }
            s.powerOK = ImageReader.powerOK
            s.read = ImageReader.text
            s.shrink = { ImageReader.jpeg($0) }
            s.upload = Self.uploadImage
        }
        // 先截图后照片：截图源开着、还没读到底时照片源让路（截图源被用户关了就不等它）
        pictures.hold = { [store] in
            flags.enabled("screenshots") && flags.syncing("screenshots") && store.get("screenshots")["state"] != "done"
        }
        runner = IngestRunner(sources: sources, store: store) { @MainActor [weak self] source, items, cursor in
            guard let c = self?.client else { throw IngestError.failed("offline") }
            var p: [String: Any] = ["source": source, "items": items, "device_id": Store.nodeID]
            if let cursor { p["cursor"] = cursor }
            do {
                let r = try await c.request("sources.publish", p)
                if let ms = ((r["history"] as? [String: Any])?["wait_ms"] as? NSNumber)?.doubleValue { flags.setHistoryPause(min(600, max(0, ms / 1000))) }
                // 读取已关时 Core 回旧水位、什么都不写：本机据此停读，等 sources.list 刷新开关
                guard let cursor else { return true }
                if (r["cursor"] as? [String: Any]).map(Self.strings) == cursor { return true }
                self?.refreshSoon()
                return false
            } catch {
                if case CoreError.remote(let code, _) = error {
                    if let k = IngestFlags.backoffKey(code, source: source) { flags.pause(k) }
                    if code == "not_found" { self?.forgetRegistration(source) }
                }
                throw error
            }
        }
        runner.isBusy = { flags.busy }
        runner.historyPause = { flags.historyPause }
        runner.isEnabled = { flags.enabled($0) && !flags.paused(Ingest.contract($0).id) }
        runner.autoSync = { flags.syncing($0) }
        agents.busy = { flags.busy }
        agents.onPermission = { Task { @MainActor in IngestHub.shared.guideFDA() } }
        agents.selectRuntime = { Self.agentWorkerRuntime() }
        agents.blockedPaths = { Store.blockedFolders }
        runner.onError = { _, e in
            guard case .permission(let what) = e, what == "full_disk_access" else { return }
            Task { @MainActor in IngestHub.shared.guideFDA() }
        }
    }

    var sourceNames: [String] { runner.sources.map(\.name) }

    nonisolated static func strings(_ d: [String: Any]) -> [String: String] {
        d.compactMapValues { $0 as? String ?? ($0 as? NSNumber)?.stringValue }
    }

    /// 本机解析 worker 的 runtime 根目录：PAM_RUNTIME_DIR 优先，默认 ~/Library/Application Support/Familiar/runtime
    /// （与 macos/scripts/run_core.sh / install_core.py 同口径）；只找已匹配 uv.lock 的 env，不联网、不装依赖、不解 seed。
    nonisolated static func agentRuntimeRoot(env: [String: String] = ProcessInfo.processInfo.environment,
                                             home: URL = FileManager.default.homeDirectoryForCurrentUser) -> URL {
        if let p = env["PAM_RUNTIME_DIR"], !p.isEmpty { return URL(fileURLWithPath: p, isDirectory: true) }
        return home.appendingPathComponent("Library/Application Support/Familiar/runtime", isDirectory: true)
    }

    /// 默认 runtime 选择：bundle Core 路径来自 LocalCore，envs/<lock_hash>/bin/python 来自本机 runtime 目录
    nonisolated static func agentWorkerRuntime() -> AgentWorkerRuntime? {
        AgentRuntimeSelector.select(bundleCore: LocalCore.runtimeURL, runtimeRoot: agentRuntimeRoot())
    }

    // MARK: 连接

    /// 连上 Core（node.register 之后）：开始调度
    func attach(_ c: CoreClient) {
        let runner = self.runner!
        connection &+= 1
        let version = connection
        client = c
        loop?.cancel()  // 旧连接的循环不再参与调度
        loop = nil
        registered = [:]
        listStale = true
        flags.resetBusy()
        flags.resetPause()  // 换了连接（可能换了 Core / 用户刚开了模块）重新试
        if !askedPIM {
            askedPIM = true
            Task { await pim.requestIfNeeded(); runner.trigger("calendar"); runner.trigger("reminders"); runner.trigger("contacts") }
            pim.observe { [weak self] name in Task { @MainActor in self?.runner.trigger(name) } }
        }
        startWatchers()
        agents.start(deviceID: Store.nodeID) { [weak c] method, params in
            guard let c else { throw IngestError.failed("offline") }
            return try await c.request(method, params)
        }
        loop = Task.detached(priority: .background) { [weak self] in  // 摄取不抢前台：系统忙时让路
            do { try await Task.sleep(nanoseconds: 5_000_000_000) } catch { return }  // 连上先让页面和审批补推跑完
            while !Task.isCancelled {
                guard let self else { return }
                if await self.isCurrent(version), await self.prepare(version) {
                    if Task.isCancelled { return }
                    await runner.runOnce()
                    if await self.files.permissionDenied { await self.guideFDA() }
                }
                do { try await Task.sleep(nanoseconds: Self.tick) } catch { return }
            }
        }
    }

    func detach(_ c: CoreClient) {
        guard client === c else { return }
        client = nil
        connection &+= 1
        loop?.cancel()
        loop = nil
        agents.stop()
    }

    private func isCurrent(_ version: Int) -> Bool {
        version == connection && client != nil
    }

    /// 每轮之前：登记权限 / 可用性变了的源，开关过期就重拉 sources.list；Core 不收（ingest 模块关、老 Core）回 false
    private func prepare(_ version: Int) async -> Bool {
        guard let c = client, version == connection, !flags.paused("*") else { return false }
        let r = runner!
        let st = await Task.detached { r.status() }.value
        guard version == connection, client === c else { return false }
        let pim = IngestPIMStore.states()
        for s in st {
            let perm = permission(s, pim: pim)
            let state = s.available ? "idle" : "unavailable"
            let sig = perm + "|" + state
            guard registered[s.name] != sig else { continue }
            let (id, origin) = Ingest.contract(s.name)
            do {
                // sources.* 参数契约是宽松档：旧 Core 忽略不认识的 control_only 并回完整行，新 Core 回控制行，都不拒收。
                _ = try await c.request("sources.register", ["source": id, "platform": "macos", "origin_kind": origin,
                                                             "permission": perm, "state": state, "control_only": true])
                guard version == connection, client === c else { return false }
                registered[s.name] = sig
                listStale = true
            } catch {
                guard version == connection, client === c else { return false }
                if case CoreError.remote(let code, _) = error, let k = IngestFlags.backoffKey(code, source: id) { flags.pause(k) }
                if flags.paused("*") { return false }
                break  // 已登记的源仍要刷新开关
            }
        }
        if listStale { await refresh(version) }
        return version == connection && client === c && !listStale
    }

    private func permission(_ s: IngestSourceStatus, pim: [String: String]) -> String {
        if let p = pim[s.name] { return p }
        if s.name == "screen" { return AXIsProcessTrusted() ? "granted" : "denied" }
        guard Self.fdaSources.contains(s.name) else { return "not_required" }
        if s.lastError?.hasPrefix("permission_missing") == true { return "denied" }
        return s.published > 0 || s.backfillDone ? "granted" : "not_determined"
    }

    /// 拉 sources.list：开关照抄；Core 水位空了而本机回填过 = 换了 Core，清本机游标重来（整源删除时 Core 不清水位，删掉的也不会再收）
    private func refresh(_ version: Int) async {
        guard let c = client, version == connection else { return }
        // 先消费本次刷新，等待期间的新开关通知留给下一轮。旧 Core 宽松忽略 control_only 并回完整列表，新 Core 回控制行。
        listStale = false
        guard let r = try? await c.request("sources.list", ["control_only": true]),
              version == connection, client === c, !listStale,
              let list = r["sources"] as? [[String: Any]] else {
            if version == connection { listStale = true }
            return
        }
        let byID = Dictionary(sourceNames.map { (Ingest.contract($0).id, $0) }, uniquingKeysWith: { a, _ in a })
        for row in list {
            guard let id = row["source"] as? String, let name = byID[id] else { continue }
            let was = flags.enabled(name)
            flags.set(name, read: IngestFlags.readOn(row, device: Store.nodeID), sync: row["sync_enabled"] as? Bool ?? true)
            let local = store.get(name)
            if row["cursor"] is NSNull || row["cursor"] == nil, local["backfill_done"] == "1" || local["published"] != nil {
                store.reset(name)
                if name == "files" { files.resetQueue() }
                if name == "screenshots" || name == "pictures" { images.reset(name) }
            }
            if !was, flags.enabled(name) { runner.trigger(name) }
        }
    }

    private func refreshSoon() { listStale = true }

    private func forgetRegistration(_ source: String) {
        registered = registered.filter { Ingest.contract($0.key).id != source }
    }

    /// 图片源传图（ImagesSource.upload）：基址和令牌同 fs.upload。在摄取的后台任务里同步调，回主线程只为取这两个值。
    /// Core 回「读取已关」→ 重拉开关；回「没登记」→ 下一轮重新登记
    nonisolated private static func uploadImage(_ source: String, _ name: String, _ jpeg: Data) throws -> String? {
        let (base, token) = DispatchQueue.main.sync { MainActor.assumeIsolated { (AppState.shared.activeURL, AppState.shared.accessToken) } }
        guard let base, let token else { throw IngestError.failed("offline") }
        do {
            return try ImageReader.post(base: base, token: token, source: source, name: name, jpeg: jpeg)
        } catch {
            if case IngestError.unavailable = error { Task { @MainActor in IngestHub.shared.refreshSoon() } }
            if case IngestError.failed("image_upload_404") = error { Task { @MainActor in IngestHub.shared.forgetRegistration(source) } }
            throw error
        }
    }

    /// Core 发来的事件：agent.status（有进行中的回合 = 忙）、ingest.sync_requested（设置里点了「立即同步」）、ingest.updated（开关 / 整源删除）
    func noteEvent(_ name: String, _ payload: [String: Any]) {
        switch name {
        case "agent.status":
            guard let sid = payload["session_id"] as? String else { return }
            flags.status(session: sid, activity: payload["activity"] as? String ?? "idle")
        case "ingest.sync_requested":
            guard payload["platform"] as? String == "macos", let id = payload["source"] as? String,
                  let n = sourceNames.first(where: { Ingest.contract($0).id == id }) else { return }
            let r = runner!
            Task.detached(priority: .utility) { _ = await r.sync(n, mode: nil) }
        case "ingest.updated":
            if let ch = payload["change"] as? String, ["settings", "forgotten"].contains(ch) { listStale = true }
        default: break
        }
    }

    private func guideFDA() {
        guard !guidedFDA else { return }
        guidedFDA = true
        SystemAccess.guide(.files)
    }

    // MARK: 事件源

    private func startWatchers() {
        if fsWatcher == nil {
            let files = self.files, runner = self.runner!
            let w = FSEventsWatcher { events in
                for (p, id, dir) in events { files.enqueue(p, id: id, isDir: dir) }
                runner.trigger("files")
            }
            w.start(paths: [NSHomeDirectory()], since: UInt64(store.get("files")["event_id"] ?? ""))
            fsWatcher = w
        }
        if screenObserver == nil {
            screenObserver = NSWorkspace.shared.notificationCenter.addObserver(
                forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { [weak self] n in
                let app = n.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
                Task { @MainActor in self?.activated(app) }
            }
        }
    }

    /// 前台换了：30 s 后还是它就读一次
    private func activated(_ app: NSRunningApplication?) {
        dwellTask?.cancel()
        guard let app, flags.enabled("screen") else { return }
        let pid = app.processIdentifier
        let since = Date()
        dwellTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(Self.dwell * 1_000_000_000))
            guard !Task.isCancelled, NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else { return }
            await self?.observe(app, since: since)
        }
    }

    static func skipped(_ app: NSRunningApplication) -> Bool {
        let bid = app.bundleIdentifier ?? ""
        if bid == Bundle.main.bundleIdentifier || ["com.apple.loginwindow", "com.apple.ScreenSaver.Engine", "com.apple.SecurityAgent"].contains(bid) { return true }
        if IngestDeny.passwordManager(bundleID: bid) { return true }
        return ScreenModel.appBlocked(app.localizedName, bundleID: bid, in: Store.blockedApps) != nil
    }

    private func observe(_ app: NSRunningApplication, since: Date) async {
        guard AXIsProcessTrusted(), !Self.skipped(app) else { return }
        let name = app.localizedName ?? "", bid = app.bundleIdentifier ?? ""
        let got: (String, String, Int)? = await Task.detached(priority: .utility) {
            guard let root = ScreenReader.window(of: app) else { return nil }
            let title = ScreenReader.str(root, kAXTitleAttribute)
            let els = ScreenReader.flatten(root, maxDepth: 25).elements
            let d = AXDigest.render(els)
            return (title, d.text, d.count)
        }.value
        guard let (title, digest, count) = got else { return }
        if screen.add(app: name, bundleID: bid, window: title, digest: digest, elements: count, dwell: Date().timeIntervalSince(since), at: Date()) {
            runner.trigger("screen")
        }
    }

    // MARK: 节点命令（ingest.*）

    func status() async -> [String: Any] {
        let r = runner!
        let list = await Task.detached { r.status().map { $0.dict() } }.value.map { d -> [String: Any] in
            var d = d; d["core_source"] = Ingest.contract(d["source"] as? String ?? "").id; return d
        }
        var perms = IngestPIMStore.states()
        perms["accessibility"] = AXIsProcessTrusted() ? "granted" : "denied"
        return ["sources": list, "permissions": perms, "busy": flags.busy, "connected": client != nil]
    }

    func sync(_ name: String?, mode: SyncMode?) async -> InvokeResult {
        let r = runner!
        if let n = name {
            guard sourceNames.contains(n) else { return .fail("bad_params", L("没有这个数据源：%@", n)) }
            let count = await Task.detached { await r.sync(n, mode: mode) }.value
            guard let count else { return .fail("unavailable", L("这个数据源现在不可用（关着、本机没有或缺权限）：%@", n)) }
            return InvokeResult(ok: true, result: ["source": n, "published": count])
        }
        for n in sourceNames { r.trigger(n) }
        return InvokeResult(ok: true, result: ["triggered": sourceNames])
    }

    static func run(_ cmd: String, _ p: [String: Any]) async -> InvokeResult {
        let hub = IngestHub.shared
        switch cmd {
        case "ingest.status": return InvokeResult(ok: true, result: await hub.status())
        case "ingest.sync":
            let mode = (p["mode"] as? String).flatMap(SyncMode.init(rawValue:))
            if let m = p["mode"] as? String, !m.isEmpty, mode == nil { return .fail("bad_params", L("mode 取 backfill / forward / reconcile")) }
            return await hub.sync((p["source"] as? String).flatMap { $0.isEmpty ? nil : $0 }, mode: mode)
        default: return .fail("unknown_command", cmd)
        }
    }
}
