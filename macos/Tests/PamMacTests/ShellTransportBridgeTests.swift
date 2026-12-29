// 统一 Native Transport Bridge（ShellTransportBridge）单元测试：
// 协议版本 / status 形状、事件缓冲与去重、session.save / session.clear 的精确 ack 与落盘清理、
// 请求头清洗与错误码映射、中继 / 本机入口解析（CoreClient.resolveHTTPTarget）。
// WebSocket 只连临时回环监听器，不碰真钥匙串（脚本用临时 HOME 隔离）。
import XCTest
import Network
@testable import PamMac

// 只拦截测试域名和本渠道的回环请求。由用例决定回包先后，走实际的 URLSession 和 CoreHTTP 错误映射。
private final class RefreshResponse: URLProtocol {
    @MainActor static var receive: ((RefreshResponse) -> Void)?
    override class func canInit(with request: URLRequest) -> Bool {
        guard let url = request.url else { return false }
        return ["refresh.invalid", "lan.invalid", "relay.invalid"].contains(url.host ?? "") || LocalAuth.isLocalCore(url.absoluteString)
    }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() { Task { @MainActor in Self.receive?(self) } }
    override func stopLoading() {}
    func reply(_ status: Int, _ body: [String: Any] = [:]) {
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: try! JSONSerialization.data(withJSONObject: body))
        client?.urlProtocolDidFinishLoading(self)
    }
}

class ShellTransportBridgeTests: XCTestCase {
    private func session(_ suffix: String) -> [String: Any] {
        ["access_token": "access-" + suffix, "refresh_token": "refresh-" + suffix,
         "base": "https://refresh.invalid", "node_id": "mac-test", "host_id": "abcdefghijklmnop"]
    }

    @MainActor private func withTestState(_ check: (AppState) async throws -> Void) async rethrows {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        SecretFile.homeOverride = home.path
        SecretSession.resetForTests()
        KeychainGate.loginKeychainProbe = { true }
        LegacyKeychain.readOne = { _ in .missing }
        let state = AppState()
        defer {
            RefreshResponse.receive = nil
            URLProtocol.unregisterClass(RefreshResponse.self)
            _ = state.clearSessionForBridge()
            SecretSession.resetForTests()
            SecretFile.homeOverride = nil
            try? FileManager.default.removeItem(at: home)
        }
        state.firstRun = true
        guard URLProtocol.registerClass(RefreshResponse.self) else { return XCTFail("无法拦截测试请求") }
        try await check(state)
    }

    @MainActor private func withRefresh(_ check: (AppState, Task<Bool, Never>, RefreshResponse) async -> Void) async {
        await withTestState { state in
            XCTAssertTrue(state.adoptWebSession(session("old")))
            state.firstRun = false
            let first = Task { await state.refresh() }
            let pending = await nextRefresh()
            await check(state, first, pending)
        }
    }

    @MainActor private func nextRefresh() async -> RefreshResponse {
        await withCheckedContinuation { continuation in
            RefreshResponse.receive = { request in
                RefreshResponse.receive = { extra in XCTFail("重复提交刷新令牌"); extra.reply(401) }
                continuation.resume(returning: request)
            }
        }
    }

    @MainActor func testLocalLoginReadsTokenAfterAnonymousHealthAndRotation() async throws {
        try await withTestState { _ in
            let file = SoloCore.coreInfoURL
            try FileManager.default.createDirectory(at: SoloCore.dataURL, withIntermediateDirectories: true)
            var headers: [String] = []
            RefreshResponse.receive = { request in
                let token = request.request.value(forHTTPHeaderField: "X-Pam-Local")
                if request.request.url?.path == "/v1/health" {
                    XCTAssertNil(token)
                    request.reply(200, ["core_id": "mac-solo", "role": "primary"])
                } else {
                    XCTAssertEqual(request.request.url?.path, "/v1/auth/login")
                    headers.append(token ?? "")
                    request.reply(200, self.session("local"))
                }
            }
            let health = await CoreHTTP.health(SoloCore.url)
            XCTAssertEqual(health?.serving, true)
            for token in ["first", "other"] {
                try Data(#"{"token":"\#(token)"}"#.utf8).write(to: file, options: .atomic)
                _ = try await CoreHTTP.login(SoloCore.url)
            }
            XCTAssertEqual(headers, ["first", "other"])
        }
    }

    @MainActor private func directHandshake(accept: Bool, selected: String?) async throws {
        let ws = NWProtocolWebSocket.Options()
        ws.setClientRequestHandler(.main) { _, _ in
            .init(status: accept ? .accept : .reject, subprotocol: selected)
        }
        let params = NWParameters.tcp
        params.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: .any)
        params.defaultProtocolStack.applicationProtocols.insert(ws, at: 0)
        let listener = try NWListener(using: params)
        defer { listener.cancel() }
        let (incoming, connections) = AsyncStream<NWConnection>.makeStream()
        listener.newConnectionHandler = { connections.yield($0) }
        let port: NWEndpoint.Port = try await withCheckedThrowingContinuation { ready in
            listener.stateUpdateHandler = { state in
                switch state {
                case .ready: ready.resume(returning: listener.port!)
                case .failed(let error): ready.resume(throwing: error)
                default: return
                }
                listener.stateUpdateHandler = nil
            }
            listener.start(queue: .main)
        }
        await withTestState { state in
            state.activeURL = "http://127.0.0.1:\(port.rawValue)"
            var events: [[String: Any]] = []
            let (stream, feed) = AsyncStream<String>.makeStream()
            let bridge = ShellTransportBridge(state: state) { event in
                guard event["id"] as? String == "direct" else { return }
                events.append(event)
                feed.yield(event["type"] as! String)
            }
            let reply = bridge.wsOpen(id: "direct", path: "/v1/ws", protocols: ["first", "second"])
            XCTAssertEqual(reply["ok"] as? Bool, true)
            guard let connection = await incoming.first(where: { _ in true }) else { return XCTFail("未收到连接") }
            defer { connection.cancel() }
            XCTAssertTrue(events.isEmpty, "服务端尚未开始握手，不能上报 open")
            if !accept {
                // Network 的拒绝响应只有 HTTP 400，没有 Content-Length，服务端须以 EOF 结束响应。
                connection.stateUpdateHandler = { [weak connection] state in
                    if case .ready = state { connection?.cancel() }
                }
            }
            connection.start(queue: .main)
            var iterator = stream.makeAsyncIterator()
            let first = await iterator.next()
            if accept {
                XCTAssertEqual(first, "transport.ws.open")
                XCTAssertEqual(events.first?["protocol"] as? String, selected ?? "")
                guard first == "transport.ws.open" else { return }
                let context = NWConnection.ContentContext(identifier: "text", metadata: [NWProtocolWebSocket.Metadata(opcode: .text)])
                connection.send(content: Data("ok".utf8), contentContext: context, completion: .idempotent)
                let second = await iterator.next()
                XCTAssertEqual(second, "transport.ws.message")
                XCTAssertEqual(events.last?["data_base64"] as? String, "b2s=")
                bridge.wsClose(id: "direct", code: 1000, reason: nil)
                XCTAssertEqual(events.last?["type"] as? String, "transport.ws.close")
            } else {
                XCTAssertEqual(first, "transport.ws.close")
                XCTAssertEqual(events.first?["code"] as? Int, 1006)
                XCTAssertEqual(events.count, 1)
            }
        }
    }

    @MainActor func testDirectWebSocketNegotiatedProtocol() async throws {
        try await directHandshake(accept: true, selected: "second")
        try await directHandshake(accept: true, selected: nil)
    }

    @MainActor func testDirectWebSocketRejectedBeforeOpen() async throws {
        try await directHandshake(accept: false, selected: nil)
    }

    @MainActor func testRefreshSharesOneRotationWithBridge() async {
        await withRefresh { state, first, pending in
            let bridge = ShellTransportBridge(state: state, emit: { _ in })
            Task { @MainActor in pending.reply(200, self.session("new")) }
            let result = await bridge.authRefresh()
            let ok = await first.value
            XCTAssertTrue(ok)
            XCTAssertEqual(result["ok"] as? Bool, true)
            XCTAssertEqual(state.accessToken, "access-new")
            Keychain.flush()
            XCTAssertEqual(SecretSession.current().refresh, "refresh-new")
            XCTAssertFalse(state.reverify)
        }
    }

    @MainActor func testLateRefreshCannotClearOrOverwriteNewSession() async {
        for status in [401, 200] {
            await withRefresh { state, first, pending in
                XCTAssertTrue(state.adoptWebSession(self.session("new")))
                pending.reply(status, self.session("stale"))
                _ = await first.value
                Keychain.flush()
                XCTAssertEqual(SecretSession.current().refresh, "refresh-new")
                XCTAssertEqual(state.accessToken, "access-new")
                XCTAssertFalse(state.reverify)
            }
        }
    }

    @MainActor func testCurrentRefreshRejectionStillRequiresRejoin() async {
        await withRefresh { state, first, pending in
            pending.reply(401)
            let ok = await first.value
            XCTAssertFalse(ok)
            Keychain.flush()
            XCTAssertNil(SecretSession.current().refresh)
            XCTAssertTrue(state.reverify)
        }
    }

    func testParallelSoloPlanExcludesOwnLANEvenWithStaleLastSuccess() {
        let variant = AppVariant(info: ["PamSoloPort": "18840"])
        let local = variant.soloURL
        let lan = "http://172.21.12.190:18840"
        let roster = [RosterEntry(core_id: "mac-solo", url: lan, priority: 0, kind: "lan"),
                      RosterEntry(core_id: "mac-solo", url: local, priority: 1, kind: "local")]
        let solo = AdoptedMachine(hostId: "mac-solo", corePub: "", relayURL: "", coreId: "mac-solo",
                                  adoptedAt: 1, lastOkURL: lan)
        for machine in [solo, nil] {
            let plan = OwnMachineEntry.connectionPlan(adopted: machine, roster: roster, bootstrap: [],
                                                      boundLocal: machine == nil, variant: variant)
            XCTAssertEqual(plan.map(\.url), ["http://127.0.0.1:18840"])
            XCTAssertEqual(plan.first?.kind, "local")
        }
    }

    func testBoundLocalRestoresFromStaleLANOnlyWithMatchingIdentity() {
        let binding = ShellBinding(boundLocal: true, coreURL: "http://lan.invalid:18840")
        XCTAssertEqual(binding.base, Store.localURL)
        XCTAssertEqual(binding.startup(hasToken: true, localData: true), .local)
        XCTAssertEqual(binding.startup(hasToken: true, localData: false), .unconfigured)
        XCTAssertEqual(binding.startup(hasToken: false, localData: true), .unconfigured)
    }

    @MainActor func testSoloFirstConnectionKeepsTokenAndRefreshesOnlyOnLoopback() async throws {
        try await withTestState { state in
            let local = Store.localURL, lan = "http://lan.invalid:\(SoloCore.port)"
            var fresh = session("fresh")
            fresh["base"] = local
            fresh["roster"] = [["core_id": "mac-solo", "kind": "lan", "priority": 0, "url": lan],
                               ["core_id": "mac-solo", "kind": "local", "priority": 1, "url": local]]
            XCTAssertTrue(state.adoptWebSession(fresh))
            OwnMachineEntry.adoptSolo(url: local)
            state.firstRun = false
            XCTAssertTrue(Store.boundLocal)
            XCTAssertEqual(state.activeURL, local)
            XCTAssertEqual(Store.roster.map(\.url), [lan, local])
            var posts: [String] = []
            RefreshResponse.receive = { request in
                let url = request.request.url!
                if url.path == "/v1/health" {
                    XCTAssertTrue(LocalAuth.isLocalCore(url.absoluteString))
                    request.reply(200, ["core_id": "mac-solo", "role": "primary", "host_id": "abcdefghijklmnop"])
                    return
                }
                posts.append(url.absoluteString)
                if url.absoluteString == local + "/v1/auth/refresh" {
                    var rotated = fresh
                    rotated["access_token"] = "access-rotated"
                    rotated["refresh_token"] = "refresh-rotated"
                    request.reply(200, rotated)
                } else { request.reply(401) }
            }
            guard let target = await state.pickTarget() else { return XCTFail("没有选到本机入口") }
            XCTAssertEqual(target.url, local)
            for entry in [target] + Store.roster.filter({ $0.url == lan }) {
                let login = try await state.loginForConnection(entry)
                XCTAssertNil(login)
            }
            XCTAssertTrue(posts.isEmpty)
            XCTAssertEqual(state.accessToken, "access-fresh")
            XCTAssertFalse(state.reverify)
            XCTAssertFalse(state.showsFirstOpen)
            XCTAssertEqual(state.nativeSession()?["base"] as? String, local)

            state.activeURL = lan
            let refreshed = await state.refresh()
            XCTAssertTrue(refreshed)
            XCTAssertEqual(posts, [local + "/v1/auth/refresh"])
            XCTAssertEqual(state.accessToken, "access-rotated")
            let status = state.transportStatusReply()
            let snapshot = status["state"] as? [String: Any]
            for key in ["http_base", "via"] {
                XCTAssertEqual(status[key] as? String, local)
                XCTAssertEqual(snapshot?[key] as? String, local)
            }
            let web = state.nativeSession()
            XCTAssertEqual(web?["base"] as? String, local)
            XCTAssertEqual((web?["roster"] as? [[String: Any]])?.compactMap { $0["url"] as? String }, [local])
            XCTAssertFalse(state.reverify)
            XCTAssertFalse(state.showsFirstOpen)
        }
    }

    @MainActor func testRemotePrefersLANAndRejectedRefreshRequiresRejoin() async {
        await withTestState { state in
            let lan = "http://lan.invalid:18840", base = "https://refresh.invalid"
            var remote = session("remote")
            remote["roster"] = [["core_id": "mac-solo", "url": base, "priority": 0, "kind": "public"],
                                ["core_id": "mac-solo", "url": lan, "priority": 1, "kind": "lan"]]
            let machine = AdoptedMachine(hostId: "abcdefghijklmnop", corePub: "", relayURL: "https://relay.invalid",
                                         coreId: "mac-solo", adoptedAt: 1, lastOkURL: base)
            XCTAssertTrue(state.adoptWebSession(remote))
            OwnMachineEntry.save(machine)
            state.firstRun = false
            XCTAssertFalse(Store.boundLocal)
            var rejected = Set<String>()
            RefreshResponse.receive = { request in
                let url = request.request.url!
                if url.path.hasSuffix("/v1/health") {
                    request.reply(200, ["role": "primary"])
                } else {
                    XCTAssertEqual(url.path, "/v1/auth/refresh")
                    rejected.insert(url.absoluteString)
                    request.reply(401)
                }
            }
            let target = await state.pickTarget()
            XCTAssertEqual(target?.url, lan)
            let refreshed = await state.refresh()
            XCTAssertFalse(refreshed)
            XCTAssertEqual(rejected, [base + "/v1/auth/refresh", lan + "/v1/auth/refresh"])
            XCTAssertTrue(state.reverify)
            XCTAssertTrue(state.showsFirstOpen)
        }
    }

    @MainActor func testOldRefreshFinishingDoesNotReleaseNewFlight() async {
        await withRefresh { state, first, pending in
            XCTAssertTrue(state.adoptWebSession(self.session("new")))
            let second = Task { await state.refresh() }
            let newer = await self.nextRefresh()
            pending.reply(401)
            _ = await first.value
            Task { @MainActor in newer.reply(200, self.session("rotated")) }
            let shared = await state.refresh()
            let ok = await second.value
            XCTAssertTrue(shared && ok)
            XCTAssertEqual(SecretSession.current().refresh, "refresh-rotated")
            XCTAssertFalse(state.reverify)
        }
    }

    @MainActor func testRouteSwitchRequiresIdleOriginalOpenConnection() {
        let entry = RosterEntry(core_id: "c", url: "https://route.invalid", priority: 0)
        let source = CoreClient(entry: entry, accessToken: "a")
        let replacement = CoreClient(entry: entry, accessToken: "b")
        defer { replacement.close() }
        XCTAssertTrue(AppState.canSwitchRoute(from: source, current: source, conn: .connected("c"), busy: false))
        XCTAssertFalse(AppState.canSwitchRoute(from: source, current: replacement, conn: .connected("c"), busy: false))
        XCTAssertFalse(AppState.canSwitchRoute(from: source, current: source, conn: .connected("c"), busy: true))
        XCTAssertFalse(AppState.canSwitchRoute(from: source, current: source, conn: .offline, busy: false))
        source.close()
        XCTAssertFalse(AppState.canSwitchRoute(from: source, current: source, conn: .connected("c"), busy: false))
    }

    @MainActor func testStatusShapeAndProtocol() async throws {
        let state = AppState()
        state.firstRun = true
        var events: [[String: Any]] = []
        let bridge = ShellTransportBridge(state: state, emit: { events.append($0) })
        XCTAssertEqual(ShellTransportBridge.protocolVersion, 1)
        let st = bridge.status()
        XCTAssertEqual(st["ok"] as? Bool, true)
        XCTAssertEqual(st["protocol"] as? Int, 1)
        let payload = st["state"] as? [String: Any]
        XCTAssertNotNil(payload)
        XCTAssertTrue(payload?["state"] != nil)
        XCTAssertTrue(payload?["via_relay"] != nil)
        XCTAssertTrue(payload?["uses_relay_http"] != nil)
        XCTAssertTrue(payload?["http_base"] != nil)
        XCTAssertNotNil(st["session"])
        XCTAssertEqual(FileOpen.shared.transport === bridge, true, "FileOpen 注入同一座传输桥")
        state.transportBridge = nil
        _ = events
    }

    @MainActor func testSessionSaveAndClearParity() async throws {
        let state = AppState()
        state.firstRun = true
        var events: [[String: Any]] = []
        let bridge = ShellTransportBridge(state: state, emit: { events.append($0) })
        let session: [String: Any] = [
            "access_token": "acc_test", "refresh_token": "ref_test", "expires_in": 3600,
            "owner_id": "owner-1", "core_pub": "", "host_id": "abcdefghijklmnop",
            "base": "https://core.example", "node_id": "mac-test",
            "roster": [["core_id": "abcdefghijklmnop", "url": "https://core.example", "priority": 0]],
            "saved_at": 1000,
        ]
        let saved = bridge.sessionSave(session, customEntry: nil)
        XCTAssertEqual(saved["ok"] as? Bool, true, "合法会话保存成功")
        XCTAssertNotNil(saved["generation"] as? Int)
        XCTAssertEqual(state.accessToken, "acc_test")
        let current = SecretSession.current()
        XCTAssertEqual(current.refresh, "ref_test", "刷新令牌由原生落盘")
        state.firstRun = false
        let publicSession = state.nativeSession()
        XCTAssertNil(publicSession?["refresh_token"], "NativeSession 不把 refresh_token 交给页面")
        XCTAssertEqual(publicSession?["transport_protocol"] as? Int, 1)

        let bad = bridge.sessionSave(["access_token": "x"], customEntry: nil)
        XCTAssertEqual(bad["ok"] as? Bool, false)

        let cleared = bridge.sessionClear()
        XCTAssertEqual(cleared["ok"] as? Bool, true)
        XCTAssertEqual(cleared["error"] as? String, nil)
        let map = cleared["cleared"] as? [String: Any]
        XCTAssertEqual(map?["transport"] as? Bool, true)
        XCTAssertEqual(map?["session"] as? Bool, true)
        XCTAssertEqual(map?["device_secret"] as? Bool, true)
        XCTAssertEqual(map?["tunnel"] as? Bool, true)
        XCTAssertEqual(map?["boot_cache"] as? Bool, true)
        XCTAssertNotNil(cleared["generation"] as? Int)
        XCTAssertNil(state.accessToken)
        XCTAssertNil(SecretSession.current().refresh, "退出登录清掉刷新令牌")
        XCTAssertNil(SecretSession.current().secret, "退出登录清掉设备凭据")
        XCTAssertTrue(state.firstRun, "清会话后回首启态")
        state.transportBridge = nil
        _ = events
    }

    func testHeaderSanitizationAndErrorMapping() {
        let clean = ShellTransportBridge.sanitizedHeaders([
            "Authorization": "Bearer leaked", "authorization": "Bearer leaked2",
            "X-Pam-Local": "secret", "Cookie": "pam_device=x",
            "X-Pam-Via": "spoof", "X-Pam-Bulk": "conn", "Host": "evil.example",
            "Content-Type": "application/json", "Range": "bytes=0-",
            "Bad": "a\r\nb",
            "BadCR": "a\rb",
            "BadLF": "a\nb",
            "BadNul": "a\u{0}b",
            "BadKey\r\n": "ok",
            "Unicode": "正常中文-😀",
        ])
        XCTAssertEqual(clean["Content-Type"], "application/json")
        XCTAssertEqual(clean["Range"], "bytes=0-")
        XCTAssertNil(clean["Authorization"])
        XCTAssertNil(clean["authorization"])
        XCTAssertNil(clean["X-Pam-Local"])
        XCTAssertNil(clean["X-Pam-Via"])
        XCTAssertNil(clean["X-Pam-Bulk"])
        XCTAssertNil(clean["Host"])
        XCTAssertNil(clean["Cookie"])
        XCTAssertNil(clean["Bad"])
        XCTAssertNil(clean["BadCR"])
        XCTAssertNil(clean["BadLF"])
        XCTAssertNil(clean["BadNul"])
        XCTAssertNil(clean["BadKey\r\n"])
        XCTAssertEqual(clean["Unicode"], "正常中文-😀")
        XCTAssertTrue(ControlCharGuard.hasCRorLFOrNul("a\r\nb"))
        XCTAssertTrue(ControlCharGuard.hasCRorLFOrNul("a\rb"))
        XCTAssertTrue(ControlCharGuard.hasCRorLFOrNul("a\nb"))
        XCTAssertTrue(ControlCharGuard.hasCRorLFOrNul("\r\n/v1/health"))
        XCTAssertFalse(ControlCharGuard.hasCRorLFOrNul("/v1/files/中文.txt"))
        XCTAssertEqual(ShellTransportBridge.sanitizedHeaders(nil).isEmpty, true)

        XCTAssertEqual(ShellTransportBridge.errorObject(CoreError.remote("timeout", "慢"))["code"] as? String, "timeout")
        XCTAssertEqual(ShellTransportBridge.errorObject(CoreError.bad(CoreClient.requestTimeoutReason))["code"] as? String, "timeout")
        XCTAssertEqual(ShellTransportBridge.errorObject(CoreError.bad(CoreClient.disconnectedReason))["code"] as? String, "disconnected")
        XCTAssertEqual(ShellTransportBridge.errorObject(CoreError.http(401, "no"))["code"] as? String, "unauthorized")
        XCTAssertEqual(ShellTransportBridge.errorObject(CoreHTTPError.status(401))["code"] as? String, "unauthorized")
        XCTAssertEqual(ShellTransportBridge.errorObject(CoreHTTPError.status(404))["code"] as? String, "http_404")
        let reply = ShellTransportBridge.errorReply("offline", "离线测试")
        XCTAssertEqual(reply["ok"] as? Bool, false)
        XCTAssertEqual((reply["error"] as? [String: Any])?["code"] as? String, "offline")
    }

    func testBridgeKeepsCodesButNeverReturnsDiagnosticText() {
        let detail = "HTTP 401 /Users/example/private.log"
        let cases: [(Error, String, String)] = [
            (CoreError.http(401, detail), "unauthorized", L("请重新登录 Familiar。")),
            (CoreError.http(503, detail), "http_503", L("Agent Computer 暂时无法完成请求，请稍后重试。")),
            (CoreError.remote("forbidden", detail), "forbidden", L("你没有执行这项操作的权限。")),
            (CoreError.remote("text_too_long", detail), "text_too_long", L("消息太长，请把内容存成文件，用附件发送。")),
            (CoreError.remote("backup_failed", detail), "backup_failed", L("自动备份失败，操作未开始。请先导出数据再重试。")),
            (CoreError.remote("rolled_back", detail), "rolled_back", L("操作未完成，数据已恢复到操作前的状态。")),
            (CoreError.remote("disk_full", detail), "disk_full", L("Agent Computer 的磁盘空间不足，请腾出空间后重试。")),
            (CoreError.remote("future_error", detail), "future_error", L("Agent Computer 暂时无法完成请求，请稍后重试。")),
            (CoreError.bad(detail), "offline", L("请求未完成，请重试。")),
            (CoreError.bad("cancelled"), "cancelled", L("请求已取消")),
            (CoreError.bad(CoreClient.requestTimeoutReason), "timeout", L("请求超时")),
            (CoreError.bad(CoreClient.disconnectedReason), "disconnected", L("连接已断开")),
            (ClaimLoginError.unauthorized, "unauthorized", L("加入链接已失效，请在已登录的设备上复制新链接。")),
            (ClaimLoginError.refused("future_error"), "future_error", L("Agent Computer 拒绝了这次加入请求。")),
        ]
        for (error, code, message) in cases {
            let obj = ShellTransportBridge.errorObject(error)
            XCTAssertEqual(obj["code"] as? String, code)
            XCTAssertEqual(obj["message"] as? String, message)
            XCTAssertNil(obj["raw"])
        }
        for failure in [CoreBootDiagnosis.Failure.timeout, .notReady, .portBusy, .serviceDown] {
            let text = CoreBootDiagnosis.message(failure, seconds: 45)
            XCTAssertEqual(CoreError.bad(text).localizedDescription, text)
            XCTAssertEqual(CoreError.bad(text + detail).localizedDescription, L("请求未完成，请重试。"))
        }
    }

    @MainActor func testConnectionErrorsKeepRoutingAndHideServerDetails() {
        let detail = "HTTP 401 private detail"
        let client = CoreClient(entry: RosterEntry(core_id: "c", url: "https://core.example", priority: 0), accessToken: "")
        var reason: DisconnectReason?
        client.onClose = { reason = $0 }
        client.handle(["type": "error", "error": ["code": "unauthorized", "message": detail]])
        XCTAssertEqual(reason?.text, L("请重新登录 Familiar。"))
        XCTAssertEqual(reason?.isUnauthorizedHello, true)
        XCTAssertEqual(reason?.refreshesRoster, true)
        XCTAssertEqual(reason?.isEntryFault, false)
        XCTAssertEqual(DisconnectReason.failure(detail).text, L("连接已断开"))
        XCTAssertEqual(DisconnectReason.failure(L("发送失败")).text, L("发送失败"))
        XCTAssertEqual(DisconnectReason.heartbeatTimeout.text, L("Agent Computer 长时间没有回应。"))
        XCTAssertTrue(DisconnectReason.heartbeatTimeout.isEntryFault)
    }

    @MainActor func testHTTPTargetResolution() async throws {
        let relay = RosterEntry(core_id: "c", url: "https://relay.example/h/abcdefghijklmnop", priority: 0, kind: "relay")
        let (u1, _) = try CoreClient.resolveHTTPTarget(path: "/v1/files/x", entry: relay)
        XCTAssertEqual(u1.absoluteString, "https://relay.example/v1/files/x")
        let (u2, _) = try CoreClient.resolveHTTPTarget(path: "/h/abcdefghijklmnop/v1/files/x", entry: relay)
        XCTAssertEqual(u2.absoluteString, "https://relay.example/v1/files/x")
        let direct = RosterEntry(core_id: "c", url: "https://core.example", priority: 0, kind: "public")
        let (u3, base3) = try CoreClient.resolveHTTPTarget(path: "/v1/facts", entry: direct)
        XCTAssertEqual(u3.absoluteString, "https://core.example/v1/facts")
        XCTAssertEqual(base3, "https://core.example")
        do {
            _ = try CoreClient.resolveHTTPTarget(path: "https://evil.example/v1/facts", entry: direct)
            XCTFail("未配置的 origin 必须拒绝")
        } catch let e as CoreHTTPError {
            XCTAssertEqual(e, .other("origin_not_allowed"))
        }
    }

    @MainActor func testEventBufferReplayAndDedup() async throws {
        let state = AppState()
        state.firstRun = true
        var events: [[String: Any]] = []
        let bridge = ShellTransportBridge(state: state, emit: { events.append($0) })
        bridge.pushEvent(["event": "a", "payload": [String: Any](), "seq": 1, "ts_ms": 10])
        bridge.pushEvent(["event": "b", "payload": [String: Any](), "seq": 2, "ts_ms": 20])
        bridge.pushEvent(["event": "b", "payload": [String: Any](), "seq": 2, "ts_ms": 20])
        let delivered = events.filter { ($0["type"] as? String) == "transport.event" }
        XCTAssertEqual(delivered.count, 2, "重复 seq 去重")
        XCTAssertEqual(delivered.last?["seq"] as? Int, 2)
        events.removeAll()
        let started = bridge.start(session: [:], lastSeq: 1, role: "control")
        XCTAssertEqual(started["ok"] as? Bool, true)
        let replay = events.filter { ($0["type"] as? String) == "transport.event" }
        XCTAssertEqual(replay.count, 1, "只补推 seq > last_seq")
        XCTAssertEqual(replay.first?["seq"] as? Int, 2)
        bridge.pushHello(["coreId": "c", "seq": 3, "last_seq": 2])
        bridge.pushState(["state": "connected"])
        XCTAssertTrue(events.contains { ($0["type"] as? String) == "transport.hello" && ($0["coreId"] as? String) == "c" })
        XCTAssertTrue(events.contains { ($0["type"] as? String) == "transport.state" && ($0["state"] as? String) == "connected" })
        let stopped = bridge.stop(reason: "user")
        XCTAssertEqual(stopped["ok"] as? Bool, true)
        state.transportBridge = nil
    }

    @MainActor func testReaderHelloDeclaresLazyWidgetHTMLBeforeReplay() async throws {
        struct ReaderHello: Decodable { let lazy_widget_html: Bool }
        for seq in [0, 42] {
            let hello = CoreClient.readerHello(nodeID: "mac-test", lastSeq: seq)
            XCTAssertEqual(hello["connection_role"] as? String, "reader")
            XCTAssertEqual(hello["last_seq"] as? Int, seq)
            // Core 用 is True 判定，JSON 数字 1 和字符串 "true" 都不能代替布尔值。
            let data = try JSONSerialization.data(withJSONObject: hello)
            let frame = try JSONDecoder().decode(ReaderHello.self, from: data)
            XCTAssertTrue(frame.lazy_widget_html)
        }
    }

    @MainActor func testHelloPassesThroughUnknownFieldsAndStripsCredentials() async throws {
        let state = AppState()
        state.firstRun = true
        var events: [[String: Any]] = []
        let bridge = ShellTransportBridge(state: state, emit: { events.append($0) })
        var nested: [String: Any] = ["flag": true, "items": [1, 2, 3]]
        let hello: [String: Any] = [
            "type": "hello_ok",
            "core_id": "core-abc",
            "seq": 12,
            "min_proto": 2,
            "reset": true,
            "reset_reason": "gap",
            "client_config": ["values": ["route.switch_down_max_ratio": 0.5], "rev": 7],
            "restarting": ["reason": "deploy", "eta_s": 45],
            "future_feature": ["deep": nested],
            "auth": ["access_token": "new-access", "refresh_token": "new-refresh"],
            "refresh_token": "rt-secret",
            "device_secret": "pds-secret",
            "access_token": "at-secret",
        ]
        state.forwardTransportHello(hello)
        nested["flag"] = false
        let hellos = events.filter { ($0["type"] as? String) == "transport.hello" }
        XCTAssertEqual(hellos.count, 1)
        let h = hellos[0]
        XCTAssertEqual(h["coreId"] as? String, "core-abc")
        XCTAssertEqual(h["core_id"] as? String, "core-abc")
        XCTAssertEqual(h["seq"] as? Int, 12)
        XCTAssertEqual(h["last_seq"] as? Int, Store.lastSeq)
        XCTAssertEqual(h["platform"] as? String, "macos")
        XCTAssertEqual(h["min_proto"] as? Int, 2)
        XCTAssertEqual(h["reset"] as? Bool, true)
        XCTAssertEqual(h["reset_reason"] as? String, "gap")
        XCTAssertEqual(h["resync"] as? Bool, true)
        let config = h["client_config"] as? [String: Any]
        XCTAssertEqual(config?["rev"] as? Int, 7)
        XCTAssertEqual((config?["values"] as? [String: Any])?["route.switch_down_max_ratio"] as? Double, 0.5)
        let restarting = h["restarting"] as? [String: Any]
        XCTAssertEqual(restarting?["reason"] as? String, "deploy", "dict 形态 restarting 原样保留")
        XCTAssertEqual(restarting?["eta_s"] as? Int, 45)
        let deep = (h["future_feature"] as? [String: Any])?["deep"] as? [String: Any]
        XCTAssertEqual(deep?["flag"] as? Bool, true, "未知嵌套字段完整深拷贝透传")
        XCTAssertEqual((deep?["items"] as? [Any])?.count, 3)
        XCTAssertNil(h["auth"], "hello_ok.auth 不交给页面")
        XCTAssertNil(h["refresh_token"], "refresh_token 不交给页面")
        XCTAssertNil(h["device_secret"], "device_secret 不交给页面")
        XCTAssertNil(h["access_token"], "access_token 不交给页面")
        XCTAssertEqual(h["type"] as? String, "transport.hello")

        // string 形态的 restarting 也原样保留
        events.removeAll()
        state.forwardTransportHello(["type": "hello_ok", "core_id": "core-abc", "seq": 13, "restarting": "soon"])
        let second = events.first { ($0["type"] as? String) == "transport.hello" }
        XCTAssertEqual(second?["restarting"] as? String, "soon")
        XCTAssertEqual(second?["coreId"] as? String, "core-abc")
        XCTAssertTrue(state.transportBridge === bridge)
        state.transportBridge = nil
    }

    @MainActor func testFuturePushTopLevelFramePassesThrough() async throws {
        let state = AppState()
        state.firstRun = true
        var events: [[String: Any]] = []
        let bridge = ShellTransportBridge(state: state, emit: { events.append($0) })
        let entry = RosterEntry(core_id: "core-1", url: "https://core.example", priority: 0)
        let cl = CoreClient(entry: entry, hello: .access("tok"))
        cl.onFrame = { frame in bridge.pushTemporaryFrame(frame) }
        let before = Store.lastSeq
        let frame: [String: Any] = [
            "type": "future.push",
            "payload": ["nested": ["k": "v"], "list": [1, 2]],
            "seq": 999999,
        ]
        cl.handle(frame)
        let pushed = events.filter { ($0["type"] as? String) == "transport.event" }
        XCTAssertEqual(pushed.count, 1)
        XCTAssertEqual(pushed.first?["event"] as? String, "future.push")
        XCTAssertEqual(pushed.first?["seq"] as? Int, 0, "顶层业务帧固定 seq=0")
        let original = pushed.first?["payload"] as? [String: Any]
        XCTAssertEqual(original?["type"] as? String, "future.push")
        XCTAssertEqual(original?["seq"] as? Int, 999999)
        let inner = original?["payload"] as? [String: Any]
        XCTAssertEqual((inner?["nested"] as? [String: Any])?["k"] as? String, "v")
        XCTAssertEqual(Store.lastSeq, before, "透明业务帧不推进持久事件游标")

        // 显式控制帧与空 type 不得被当成业务推送
        cl.handle(["type": "ping"])
        cl.handle(["type": "pong"])
        cl.handle(["type": ""])
        cl.handle(["type": "   "])
        cl.handle([:])
        XCTAssertEqual(events.filter { ($0["type"] as? String) == "transport.event" }.count, 1)
        cl.close()
        state.transportBridge = nil
    }

    @MainActor func testHelloSnapshotClearedOnLeavingConnectedState() async throws {
        let state = AppState()
        state.firstRun = true
        var events: [[String: Any]] = []
        let bridge = ShellTransportBridge(state: state, emit: { events.append($0) })
        bridge.pushHello(["coreId": "c", "seq": 3, "last_seq": 2, "role": "primary"])
        bridge.pushState(["state": "connected", "seq": 3])
        events.removeAll()
        _ = bridge.start(session: [:], lastSeq: 0, role: nil)
        XCTAssertTrue(events.contains { ($0["type"] as? String) == "transport.hello" }, "connected 时重放握手快照")
        events.removeAll()
        bridge.pushState(["state": "reconnecting", "seq": 4])
        XCTAssertTrue(events.contains { ($0["type"] as? String) == "transport.state" })
        events.removeAll()
        _ = bridge.start(session: [:], lastSeq: 0, role: nil)
        XCTAssertFalse(events.contains { ($0["type"] as? String) == "transport.hello" }, "离开已连接态后握手快照已清空")
        state.transportBridge = nil
    }
}
