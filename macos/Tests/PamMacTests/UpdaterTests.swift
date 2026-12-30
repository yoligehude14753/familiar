import Foundation
import XCTest
@testable import PamMac

/// Updater 候选排序、回退、CheckFlight 取消/顶替、下载非阻塞、中继相对下载回退公网直链、lastAuto 按 coreID 隔离（全部纯内存确定性单测，不联网、不碰全局 AppState / Store）。
@MainActor
final class UpdaterTests: XCTestCase {
    private let validSHA = String(repeating: "a", count: 64)

    private func manifestJSON(version: String, build: Int, url: String, sha256: String? = nil, mirror: String? = nil) -> Data {
        var obj: [String: Any] = [
            "version": version,
            "build": build,
            "url": url,
            "sha256": sha256 ?? validSHA,
        ]
        if let mirror { obj["mirror"] = mirror }
        return try! JSONSerialization.data(withJSONObject: obj)
    }

    private func makeEnv(
        currentBuild: Int = 500,
        firstRun: @escaping @MainActor () -> Bool = { false },
        conn: @escaping @MainActor () -> AppState.Conn = { .offline },
        activeURL: @escaping @MainActor () -> String? = { nil },
        lastGood: @escaping @MainActor () -> String? = { nil },
        roster: @escaping @MainActor () -> [RosterEntry] = { [] },
        bootstrap: @escaping @MainActor () -> [String] = { [] },
        publicOnly: @escaping @MainActor () -> Bool = { false },
        pinEntry: @escaping @MainActor () -> String? = { nil },
        boundLocal: @escaping @MainActor () -> Bool = { false },
        localURL: String = "http://127.0.0.1:18820",
        defaultCoreURL: String = "http://127.0.0.1:18820",
        accessToken: String? = "tok-test",
        uptime: @escaping @MainActor () -> TimeInterval = { 1000 },
        now: @escaping @MainActor () -> Date = { Date(timeIntervalSince1970: 1000) },
        isActive: @escaping @MainActor () -> Bool = { false },
        idleSeconds: @escaping @MainActor () -> TimeInterval = { 0 },
        installBlocked: @escaping @MainActor () -> Bool = { false },
        onPrompt: (@MainActor (Updater.Release) async -> Void)? = nil,
        fetch: @escaping (URLRequest) async -> (Data, Int)?,
        stage: @escaping (_ src: String, _ sha256: String, _ token: String?, _ build: Int) async throws -> URL = { _, _, _, build in
            URL(fileURLWithPath: "/tmp/pam-ota-test-\(build)/Familiar.app")
        }
    ) -> Updater.Env {
        Updater.Env(
            isAppBundle: { true },
            currentBuild: { currentBuild },
            channel: { "zh" },
            uptime: uptime,
            now: now,
            isActive: isActive,
            idleSeconds: idleSeconds,
            installBlocked: installBlocked,
            firstRun: firstRun,
            accessToken: { accessToken },
            conn: conn,
            activeURL: activeURL,
            boundLocal: boundLocal,
            localURL: { localURL },
            lastGood: lastGood,
            roster: roster,
            bootstrap: bootstrap,
            publicOnly: publicOnly,
            pinEntry: pinEntry,
            defaultCoreURL: { defaultCoreURL },
            fetch: fetch,
            stage: stage,
            onPrompt: onPrompt
        )
    }

    // MARK: 1. 离家公网优先（排序过滤 + 候选回退 + 探测超时）

    func testAwayFromHomePrefersPublicDirectOverLANAndFallbacks() async {
        let lan = RosterEntry(core_id: "home", url: "http://192.168.1.20:18820", priority: 0, kind: "lan")
        let ts = RosterEntry(core_id: "home", url: "http://100.64.2.9:18820", priority: 1, kind: "tailscale")
        let pub1 = RosterEntry(core_id: "home", url: "https://edge1.example.com/", priority: 2, kind: "public")
        let pub2 = RosterEntry(core_id: "home", url: "https://edge2.example.com", priority: 3, kind: "public")
        let relay = RosterEntry(core_id: "home", url: "https://relay.example.com/h/abcdefghijklmnop", priority: 4, kind: "relay")
        let local = RosterEntry(core_id: RosterEntry.localID, url: "http://127.0.0.1:18820", priority: 99, kind: "local")

        let away = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: nil,
            lastGood: lan.url,
            roster: [local, relay, pub2, ts, lan, pub1],
            publicOnly: false,
            pinEntry: nil,
            defaultCoreURL: "http://127.0.0.1:18820"
        )
        XCTAssertEqual(away, [
            "https://edge1.example.com",
            "https://edge2.example.com",
            "http://192.168.1.20:18820",
            "http://100.64.2.9:18820",
        ], "离家未连上：公网直连优先 → lastGood → 其余非本机非中继，过滤 local 与纯中继")

        let pubOnly = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: nil,
            lastGood: lan.url,
            roster: [lan, ts, pub1, relay, local],
            publicOnly: true,
            pinEntry: nil,
            defaultCoreURL: "http://127.0.0.1:18820"
        )
        XCTAssertEqual(pubOnly, ["https://edge1.example.com"], "publicOnly 只保留公网直连")

        let localOnly = Updater.manifestBases(
            boundLocal: true,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: "https://edge1.example.com",
            lastGood: "https://edge1.example.com",
            roster: [pub1],
            publicOnly: true,
            pinEntry: "https://pin.example.com",
            defaultCoreURL: "https://edge1.example.com"
        )
        XCTAssertEqual(localOnly, ["http://127.0.0.1:18820"], "boundLocal 只查本机核")

        let pinned = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: nil,
            lastGood: lan.url,
            roster: [lan, pub1],
            publicOnly: false,
            pinEntry: "https://pin.example.com/",
            defaultCoreURL: "http://127.0.0.1:18820"
        )
        XCTAssertEqual(pinned, ["https://pin.example.com"], "pinEntry 非空时固定单入口")

        // 候选逐条探测：edge1 返回 502 → 立即回退 edge2 返回 200，不碰死 LAN，且 https 超时 8s
        var requested: [(url: String, timeout: TimeInterval)] = []
        let latestData = manifestJSON(version: "0.6.4.2+500", build: 500, url: "/v1/app/i/a/Familiar.zip")
        let updater = Updater(env: makeEnv(
            lastGood: { lan.url },
            roster: { [lan, ts, pub1, pub2, relay, local] },
            fetch: { req in
                let u = req.url?.absoluteString ?? ""
                await MainActor.run { requested.append((u, req.timeoutInterval)) }
                if u.hasPrefix("https://edge1.example.com/") { return (Data(), 502) }
                if u.hasPrefix("https://edge2.example.com/") { return (latestData, 200) }
                XCTFail("不应继续探测后续候选：\(u)")
                return nil
            }
        ))
        await updater.check(auto: true)
        XCTAssertEqual(updater.status, .latest)
        XCTAssertEqual(requested.map(\.url), [
            "https://edge1.example.com/v1/app/manifest?platform=macos&channel=zh",
            "https://edge2.example.com/v1/app/manifest?platform=macos&channel=zh",
        ])
        XCTAssertEqual(requested[0].timeout, 8)
        XCTAssertEqual(requested[1].timeout, 8)
    }

    // MARK: 2. 唤醒忽略过期 LAN activeURL（以及 connected=true 时 activeURL 排第一 + 3s 超时回退公网）

    func testWakeOfflineIgnoresStaleLANActiveURL() async {
        let lan = RosterEntry(core_id: "home", url: "http://192.168.1.20:18820", priority: 0, kind: "lan")
        let pub = RosterEntry(core_id: "home", url: "https://core.example.com", priority: 1, kind: "public")
        let relay = RosterEntry(core_id: "home", url: "https://relay.example.com/h/abcdefghijklmnop", priority: 2, kind: "relay")

        let offlineCandidates = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: lan.url,
            lastGood: lan.url,
            roster: [lan, pub, relay],
            publicOnly: false,
            pinEntry: nil,
            defaultCoreURL: "http://127.0.0.1:18820"
        )
        XCTAssertEqual(offlineCandidates, ["https://core.example.com", "http://192.168.1.20:18820"], "connected=false 忽略过期 LAN activeURL，公网排第一")

        let connectedCandidates = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: true,
            activeURL: lan.url,
            lastGood: lan.url,
            roster: [lan, pub, relay],
            publicOnly: false,
            pinEntry: nil,
            defaultCoreURL: "http://127.0.0.1:18820"
        )
        XCTAssertEqual(connectedCandidates, ["http://192.168.1.20:18820", "https://core.example.com"], "connected=true 时 activeURL 排第一，并追加公网直连兜底")

        // 实跑唤醒未连上场景：即使 activeURL 残存 LAN，首条请求直接打公网；再验证 connected=true 在 LAN 失败时 3s 超时回退公网
        var seenOffline: [String] = []
        let latestData = manifestJSON(version: "0.6.4.2+500", build: 500, url: "/v1/app/i/a/Familiar.zip")
        let offlineUpdater = Updater(env: makeEnv(
            conn: { .offline },
            activeURL: { lan.url },
            lastGood: { lan.url },
            roster: { [lan, pub, relay] },
            fetch: { req in
                let u = req.url?.absoluteString ?? ""
                await MainActor.run { seenOffline.append(u) }
                return u.hasPrefix("https://core.example.com/") ? (latestData, 200) : nil
            }
        ))
        await offlineUpdater.check(auto: true)
        XCTAssertEqual(seenOffline, ["https://core.example.com/v1/app/manifest?platform=macos&channel=zh"])
        XCTAssertEqual(offlineUpdater.status, .latest)

        var seenConnected: [(url: String, timeout: TimeInterval)] = []
        let connectedUpdater = Updater(env: makeEnv(
            conn: { .connected("home") },
            activeURL: { lan.url },
            lastGood: { lan.url },
            roster: { [lan, pub] },
            fetch: { req in
                let u = req.url?.absoluteString ?? ""
                await MainActor.run { seenConnected.append((u, req.timeoutInterval)) }
                if u.hasPrefix("http://192.168.1.20:18820/") { return nil }
                return (latestData, 200)
            }
        ))
        await connectedUpdater.check(auto: true)
        XCTAssertEqual(seenConnected.map(\.url), [
            "http://192.168.1.20:18820/v1/app/manifest?platform=macos&channel=zh",
            "https://core.example.com/v1/app/manifest?platform=macos&channel=zh",
        ])
        XCTAssertEqual(seenConnected[0].timeout, 3, "LAN/http 探测超时应为 RouteStats.probeTimeout = 3s")
        XCTAssertEqual(seenConnected[1].timeout, 8, "https 探测超时应为 RouteStats.probeTimeout = 8s")
        XCTAssertEqual(connectedUpdater.status, .latest)
    }

    // MARK: 3. .connected 取消并顶替死 LAN CheckFlight（同时验证 firstRun 跳过 auto）

    func testConnectedSupersedesStuckLANFlight() async {
        let lan = RosterEntry(core_id: "home", url: "http://192.168.1.20:18820", priority: 0, kind: "lan")
        let pub = RosterEntry(core_id: "home", url: "https://core.example.com", priority: 1, kind: "public")

        var isFirstRun = true
        var conn: AppState.Conn = .offline
        var activeURL: String? = nil
        var roster: [RosterEntry] = [lan]
        var lanStarted: CheckedContinuation<Void, Never>?
        var lanWait: CheckedContinuation<(Data, Int)?, Never>?
        var lanCancelled = false
        var fetchedURLs: [String] = []
        let latestData = manifestJSON(version: "0.6.4.2+500", build: 500, url: "/v1/app/i/a/Familiar.zip")

        let updater = Updater(env: makeEnv(
            firstRun: { isFirstRun },
            conn: { conn },
            activeURL: { activeURL },
            roster: { roster },
            fetch: { req in
                let u = req.url?.absoluteString ?? ""
                await MainActor.run { fetchedURLs.append(u) }
                if u.hasPrefix("http://192.168.1.20:18820/") {
                    return await withTaskCancellationHandler {
                        await withCheckedContinuation { c in
                            Task { @MainActor in
                                lanWait = c
                                lanStarted?.resume()
                                lanStarted = nil
                            }
                        }
                    } onCancel: {
                        Task { @MainActor in
                            lanCancelled = true
                            lanWait?.resume(returning: nil)
                            lanWait = nil
                        }
                    }
                }
                return (latestData, 200)
            }
        ))

        // firstRun == true 时 auto 检查直接跳过，不发任何请求
        await updater.check(auto: true)
        XCTAssertTrue(fetchedURLs.isEmpty, "firstRun 时 auto 检查必须直接返回")

        isFirstRun = false
        let startedSignal = Task { @MainActor in
            await withCheckedContinuation { c in lanStarted = c }
        }
        let stuckTask = Task { @MainActor in
            await updater.check(auto: true)
        }
        await startedSignal.value

        // 连上公网 Core：primary 变为公网入口，立刻取消死 LAN CheckFlight 并顶替执行
        conn = .connected("core-cloud")
        activeURL = pub.url
        roster = [lan, pub]
        await updater.check(auto: true)
        await stuckTask.value

        XCTAssertTrue(lanCancelled, "连上公网后必须取消挂在死 LAN 上的旧 CheckFlight")
        XCTAssertEqual(fetchedURLs, [
            "http://192.168.1.20:18820/v1/app/manifest?platform=macos&channel=zh",
            "https://core.example.com/v1/app/manifest?platform=macos&channel=zh",
        ])
        XCTAssertEqual(updater.status, .latest)
    }

    // MARK: 4. 手动检查顶替 auto 探测，且下载中不阻塞、不取消下载

    func testManualSupersedesAutoProbeAndNeverBlocksOrCancelsDownload() async {
        let pub = RosterEntry(core_id: "home", url: "https://core.example.com", priority: 0, kind: "public")
        let upgradeData = manifestJSON(version: "0.6.4.3+600", build: 600, url: "/v1/app/i/abc/Familiar.zip")

        var fetchCount = 0
        var firstFetchStarted: CheckedContinuation<Void, Never>?
        var firstFetchWait: CheckedContinuation<(Data, Int)?, Never>?
        var autoProbeCancelled = false

        var stageStarted: CheckedContinuation<Void, Never>?
        var stageWait: CheckedContinuation<URL, Error>?
        var stageCancelled = false

        let updater = Updater(env: makeEnv(
            currentBuild: 500,
            conn: { .connected("home") },
            activeURL: { pub.url },
            roster: { [pub] },
            fetch: { _ in
                let idx = await MainActor.run { () -> Int in
                    fetchCount += 1
                    return fetchCount
                }
                if idx == 1 {
                    return await withTaskCancellationHandler {
                        await withCheckedContinuation { c in
                            Task { @MainActor in
                                firstFetchWait = c
                                firstFetchStarted?.resume()
                                firstFetchStarted = nil
                            }
                        }
                    } onCancel: {
                        Task { @MainActor in
                            autoProbeCancelled = true
                            firstFetchWait?.resume(returning: nil)
                            firstFetchWait = nil
                        }
                    }
                }
                return (upgradeData, 200)
            },
            stage: { _, _, _, _ in
                try await withTaskCancellationHandler {
                    try await withCheckedThrowingContinuation { c in
                        Task { @MainActor in
                            stageWait = c
                            stageStarted?.resume()
                            stageStarted = nil
                        }
                    }
                } onCancel: {
                    Task { @MainActor in
                        stageCancelled = true
                        stageWait?.resume(throwing: CancellationError())
                        stageWait = nil
                    }
                }
            }
        ))

        // 1) auto 正在探测时，同入口手动 check(retry: true) 取消并顶替它
        let autoStarted = Task { @MainActor in
            await withCheckedContinuation { c in firstFetchStarted = c }
        }
        let autoTask = Task { @MainActor in
            await updater.check(auto: true)
        }
        await autoStarted.value

        let dlStarted = Task { @MainActor in
            await withCheckedContinuation { c in stageStarted = c }
        }
        let manualTask = Task { @MainActor in
            await updater.check(retry: true)
        }
        await dlStarted.value
        await autoTask.value

        XCTAssertTrue(autoProbeCancelled, "探测阶段手动检查必须取消并顶替 auto CheckFlight")
        XCTAssertEqual(fetchCount, 2)
        XCTAssertEqual(updater.status, .downloading("0.6.4.3"))

        // 2) 进入下载阶段后：再次手动 check(retry: true) 和 auto check 均不取消下载、不阻塞，立刻返回，保持 .downloading
        await updater.check(retry: true)
        await updater.check(auto: true)
        XCTAssertFalse(stageCancelled, "下载阶段绝不可取消正在进行的下载")
        XCTAssertEqual(fetchCount, 2, "下载中不应重发 manifest 请求")
        XCTAssertEqual(updater.status, .downloading("0.6.4.3"), "手动 check 立即返回后 checkByUser 可正常命中 .downloading")

        // 放行下载完成
        stageWait?.resume(returning: URL(fileURLWithPath: "/tmp/pam-ota-test-600/Familiar.app"))
        stageWait = nil
        await manualTask.value

        XCTAssertEqual(updater.status, .ready("0.6.4.3"))
        XCTAssertEqual(updater.ready?.build, 600)
    }

    // MARK: 5. 中继相对下载回退公网直链（保留 rawBase 未提前剥离 /h/<id>）

    func testRelayRelativeDownloadFallsBackToPublicDirect() async {
        let lan = RosterEntry(core_id: "home", url: "http://192.168.1.20:18820", priority: 0, kind: "lan")
        let pub = RosterEntry(core_id: "home", url: "https://core.example.com", priority: 1, kind: "public")
        let relay = RosterEntry(core_id: "home", url: "https://relay.example.com/h/abcdefghijklmnop", priority: 2, kind: "relay")

        let upgradeData = manifestJSON(version: "0.6.4.3+600", build: 600, url: "/v1/app/i/abc/Familiar.zip")
        var manifestURLs: [String] = []
        var stagedCalls: [(src: String, token: String?, build: Int)] = []

        let updater = Updater(env: makeEnv(
            currentBuild: 500,
            conn: { .connected("home") },
            activeURL: { relay.url },
            roster: { [lan, pub, relay] },
            accessToken: "tok-relay",
            fetch: { req in
                await MainActor.run { manifestURLs.append(req.url?.absoluteString ?? "") }
                return (upgradeData, 200)
            },
            stage: { src, _, token, build in
                await MainActor.run { stagedCalls.append((src, token, build)) }
                return URL(fileURLWithPath: "/tmp/pam-ota-test-\(build)/Familiar.app")
            }
        ))

        await updater.check(auto: true)

        XCTAssertEqual(manifestURLs, ["https://relay.example.com/v1/app/manifest?platform=macos&channel=zh"], "manifest 请求应剥离 /h/<id> 走中继根路径")
        XCTAssertEqual(stagedCalls.count, 1)
        XCTAssertEqual(stagedCalls[0].src, "https://core.example.com/v1/app/i/abc/Familiar.zip", "中继相对下载应识别 rawBase 为中继并回退到公网直链")
        XCTAssertEqual(stagedCalls[0].token, "tok-relay")
        XCTAssertEqual(stagedCalls[0].build, 600)
        XCTAssertEqual(updater.status, .ready("0.6.4.3"))

        // 无公网直连（纯中继）时，回退剥离 /h/<id> 的中继根路径走 Noise 隧道
        XCTAssertEqual(
            Updater.relativeDownloadBase(rawBase: relay.url, known: [lan.url, relay.url]),
            "https://relay.example.com"
        )
    }

    // MARK: 6. lastAuto 按 coreID 隔离

    func testLastAutoThrottledPerCoreID() async {
        let pub = RosterEntry(core_id: "core-A", url: "https://core.example.com", priority: 0, kind: "public")
        let latestData = manifestJSON(version: "0.6.4.2+500", build: 500, url: "/v1/app/i/a/Familiar.zip")
        var now: TimeInterval = 1000
        var conn: AppState.Conn = .connected("core-A")
        var fetchCount = 0

        let updater = Updater(env: makeEnv(
            currentBuild: 500,
            conn: { conn },
            activeURL: { pub.url },
            roster: { [pub] },
            uptime: { now },
            fetch: { _ in
                await MainActor.run { fetchCount += 1 }
                return (latestData, 200)
            }
        ))

        // core-A 首次自动检查：放行
        await updater.check(auto: true)
        XCTAssertEqual(fetchCount, 1)

        // 10s 后同一 core-A：60s 内节流
        now = 1010
        await updater.check(auto: true)
        XCTAssertEqual(fetchCount, 1, "同一 coreID 60s 内自动检查应节流")

        // 10s 后切换到 core-B：不同 coreID 不被 core-A 的 lastAuto 节流
        conn = .connected("core-B")
        await updater.check(auto: true)
        XCTAssertEqual(fetchCount, 2, "切换 coreID 后自动检查应立即放行")

        // 20s 后同一 core-B：节流
        now = 1030
        await updater.check(auto: true)
        XCTAssertEqual(fetchCount, 2, "同一 core-B 60s 内自动检查应节流")

        // 手动检查不受 lastAuto 节流
        await updater.check(retry: true)
        XCTAssertEqual(fetchCount, 3)

        // 超过 60s 后同一 core-B：再次放行
        now = 1095
        await updater.check(auto: true)
        XCTAssertEqual(fetchCount, 4)
    }

    // MARK: 7. auto 顶替手动探测后全败：状态必须落到 .failed，绝不卡死在 .checking

    func testAutoSupersedingManualProbeStillSettlesToFailedOnFailure() async {
        let lan = RosterEntry(core_id: "home", url: "http://192.168.1.20:18820", priority: 0, kind: "lan")
        let pub = RosterEntry(core_id: "home", url: "https://core.example.com", priority: 1, kind: "public")

        var conn: AppState.Conn = .offline
        var activeURL: String? = nil
        var roster: [RosterEntry] = [lan]
        var lanStarted: CheckedContinuation<Void, Never>?
        var lanWait: CheckedContinuation<(Data, Int)?, Never>?
        var lanCancelled = false
        var publicAttempted = false

        let updater = Updater(env: makeEnv(
            conn: { conn },
            activeURL: { activeURL },
            roster: { roster },
            fetch: { req in
                let u = req.url?.absoluteString ?? ""
                if u.hasPrefix("http://192.168.1.20:18820/") {
                    return await withTaskCancellationHandler {
                        await withCheckedContinuation { c in
                            Task { @MainActor in
                                lanWait = c
                                lanStarted?.resume()
                                lanStarted = nil
                            }
                        }
                    } onCancel: {
                        Task { @MainActor in
                            lanCancelled = true
                            lanWait?.resume(returning: nil)
                            lanWait = nil
                        }
                    }
                }
                await MainActor.run { publicAttempted = true }
                return nil
            }
        ))

        let startedSignal = Task { @MainActor in
            await withCheckedContinuation { c in lanStarted = c }
        }
        let manualTask = Task { @MainActor in
            await updater.check(retry: true)
        }
        await startedSignal.value
        XCTAssertEqual(updater.status, .checking)

        // 新连上公网后触发 auto 检查顶替死 LAN 的手动探测，且公网也失败
        conn = .connected("core-cloud")
        activeURL = pub.url
        roster = [lan, pub]
        await updater.check(auto: true)
        await manualTask.value

        XCTAssertTrue(lanCancelled, "旧 LAN 手动探测应被取消")
        XCTAssertTrue(publicAttempted, "顶替 flight 应探测新连上的公网入口")
        XCTAssertEqual(updater.status, .failed, "顶替手动检查的 flight 失败后必须收尾成 .failed，绝不可卡死在 .checking")
    }

    // MARK: 8. settle() 复核发现版本撤回，即使刚更新过 lastAuto 也立即清除撤回包

    func testSettleRevocationClearsReadyImmediatelyDespiteRecentLastAuto() async {
        let pub = RosterEntry(core_id: "home", url: "https://core.example.com", priority: 0, kind: "public")
        let v600 = manifestJSON(version: "0.6.4.3+600", build: 600, url: "/v1/app/i/abc/Familiar.zip")
        let v500 = manifestJSON(version: "0.6.4.2+500", build: 500, url: "/v1/app/i/old/Familiar.zip")

        var clock: TimeInterval = 1000
        var active = false
        var idle: TimeInterval = 0
        var manifest = v600

        let updater = Updater(env: makeEnv(
            currentBuild: 500,
            conn: { .connected("home") },
            activeURL: { pub.url },
            roster: { [pub] },
            uptime: { clock },
            now: { Date(timeIntervalSince1970: clock) },
            isActive: { active },
            idleSeconds: { idle },
            installBlocked: { false },
            fetch: { _ in
                let d = await MainActor.run { manifest }
                return (d, 200)
            }
        ))

        // t=1000 下好 build 600
        await updater.check(auto: true)
        XCTAssertEqual(updater.ready?.build, 600)
        XCTAssertEqual(updater.status, .ready("0.6.4.3"))

        // 下好满 1 小时后，刚刷新过一次 lastAuto（t=4610）
        clock = 1000 + UpdatePolicy.autoInstallAfter + 10
        await updater.check(auto: true)
        XCTAssertEqual(updater.ready?.build, 600)

        // 仅 5 秒后（仍在 60s 节流窗内）线上撤回至 build 500，且用户离开电脑
        clock += 5
        idle = UpdatePolicy.idleBeforeInstall + 60
        active = false
        manifest = v500

        updater.settle()
        await updater.waitForSettle()

        XCTAssertNil(updater.ready, "settle 复核发现撤回后，即使刚更新过 lastAuto 也必须立刻清除已撤回的就绪包")
        XCTAssertEqual(updater.status, .latest)
    }

    // MARK: 9. 已删除的历史 lastGood 不得出现在 manifestBases，且仅提升仍在当前名册中的条目

    func testDeletedHistoricalLastGoodExcludedFromManifestBases() {
        let lan = RosterEntry(core_id: "home", url: "http://192.168.1.20:18820", priority: 0, kind: "lan")
        let ts = RosterEntry(core_id: "home", url: "http://100.64.2.9:18820", priority: 1, kind: "tailscale")
        let pub = RosterEntry(core_id: "home", url: "https://core.example.com", priority: 2, kind: "public")

        let withDeletedPublic = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: nil,
            lastGood: "https://deleted-old.example.com",
            roster: [lan, pub],
            publicOnly: false,
            pinEntry: nil,
            defaultCoreURL: "http://127.0.0.1:18820"
        )
        XCTAssertEqual(withDeletedPublic, ["https://core.example.com", "http://192.168.1.20:18820"], "已删除的历史公网 lastGood 绝不能凭空塞回候选并外发 Bearer token")

        let withDeletedLAN = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: nil,
            lastGood: "http://192.168.1.99:18820",
            roster: [lan, pub],
            publicOnly: false,
            pinEntry: nil,
            defaultCoreURL: "http://127.0.0.1:18820"
        )
        XCTAssertEqual(withDeletedLAN, ["https://core.example.com", "http://192.168.1.20:18820"], "已删除的历史 LAN lastGood 绝不能出现在候选中")

        // lastGood 仍在当前名册里时，排在公网直连之后、其余非公网条目之前
        let promoted = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: nil,
            lastGood: ts.url,
            roster: [lan, ts, pub],
            publicOnly: false,
            pinEntry: nil,
            defaultCoreURL: "http://127.0.0.1:18820"
        )
        XCTAssertEqual(promoted, ["https://core.example.com", "http://100.64.2.9:18820", "http://192.168.1.20:18820"])
    }

    // MARK: 10. roster 将 HTTPS 域名显式标为 lan + publicOnly=true：不得被 lastGood / defaultCoreURL 绕过

    func testPublicOnlyExplicitLanHTTPSNotBypassedByLastGoodOrDefaultCoreURL() {
        let lanHTTPS = RosterEntry(core_id: "home", url: "https://intranet.corp.example", priority: 0, kind: "lan")

        let filtered = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: nil,
            lastGood: lanHTTPS.url,
            roster: [lanHTTPS],
            publicOnly: true,
            pinEntry: nil,
            defaultCoreURL: lanHTTPS.url
        )
        XCTAssertEqual(filtered, [], "roster 非空且显式标为 lan 时，publicOnly=true 绝不可经 lastGood 或 defaultCoreURL 绕回")

        // 仅当原始 roster 为空且 defaultCoreURL 满足 publicOnly 时才兜底
        let emptyFallback = Updater.manifestBases(
            boundLocal: false,
            localURL: "http://127.0.0.1:18820",
            connected: false,
            activeURL: nil,
            lastGood: nil,
            roster: [],
            publicOnly: true,
            pinEntry: nil,
            defaultCoreURL: "https://cloud.example.com/"
        )
        XCTAssertEqual(emptyFallback, ["https://cloud.example.com"])
    }

    // MARK: 11. 已有 .ready 且后台探测中，手动检查遇网络失败/无服务仍弹出已有就绪包提示

    func testManualCheckWithReadyStillPromptsOnNetworkFailureOrNoService() async {
        let pub = RosterEntry(core_id: "home", url: "https://core.example.com", priority: 0, kind: "public")
        let v600 = manifestJSON(version: "0.6.4.3+600", build: 600, url: "/v1/app/i/abc/Familiar.zip")
        let noServiceData = #"{"error":{"code":"no_update_service","reason":"disabled"}}"#.data(using: .utf8)!

        var phase = 0  // 0: 返回 v600 下载就绪；1: 挂起后台 auto 探测；2: 手动检查网络失败；3: 手动检查回 no_update_service
        var bgStarted: CheckedContinuation<Void, Never>?
        var bgWait: CheckedContinuation<(Data, Int)?, Never>?
        var bgCancelled = false
        var promptedBuilds: [Int] = []
        var clock: TimeInterval = 1000

        let updater = Updater(env: makeEnv(
            currentBuild: 500,
            conn: { .connected("home") },
            activeURL: { pub.url },
            roster: { [pub] },
            uptime: { clock },
            onPrompt: { rel in promptedBuilds.append(rel.build) },
            fetch: { _ in
                let p = await MainActor.run { phase }
                switch p {
                case 0:
                    return (v600, 200)
                case 1:
                    await MainActor.run { phase = 2 }
                    return await withTaskCancellationHandler {
                        await withCheckedContinuation { c in
                            Task { @MainActor in
                                bgWait = c
                                bgStarted?.resume()
                                bgStarted = nil
                            }
                        }
                    } onCancel: {
                        Task { @MainActor in
                            bgCancelled = true
                            bgWait?.resume(returning: nil)
                            bgWait = nil
                        }
                    }
                case 2:
                    return nil
                default:
                    return (noServiceData, 404)
                }
            }
        ))

        // 先下载就绪 build 600
        await updater.check(auto: true)
        XCTAssertEqual(updater.ready?.build, 600)
        XCTAssertEqual(updater.status, .ready("0.6.4.3"))
        XCTAssertEqual(promptedBuilds, [600])

        // 过节流窗后启动后台 auto 探测，再由用户手动 check(retry: true) 顶替且网络失败
        clock = 1200
        phase = 1
        let started = Task { @MainActor in
            await withCheckedContinuation { c in bgStarted = c }
        }
        let bgTask = Task { @MainActor in
            await updater.check(auto: true)
        }
        await started.value

        await updater.check(retry: true)
        await bgTask.value

        XCTAssertTrue(bgCancelled, "手动检查应取消并顶替后台探测")
        XCTAssertEqual(updater.status, .ready("0.6.4.3"))
        XCTAssertEqual(updater.ready?.build, 600)
        XCTAssertEqual(promptedBuilds, [600, 600], "网络失败保留旧 .ready 时，手动检查必须弹出已有就绪包提示")

        // Core 返回 no_update_service 时同样保留旧 .ready 并弹出提示
        phase = 3
        await updater.check(retry: true)
        XCTAssertEqual(updater.status, .ready("0.6.4.3"))
        XCTAssertEqual(promptedBuilds, [600, 600, 600], "no_update_service 保留旧 .ready 时，手动检查仍须弹出提示")
    }
}
