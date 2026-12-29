// 统一 Native Transport Bridge（macOS / WKWebView）：React 的 CoreTransport 适配层通过 window.webkit.messageHandlers.pam
// 发 transport.* / session.* / node.projects.*，这里把 RPC、事件、状态、HTTP 流、二进制帧、WS 隧道和鉴权全部落到原生
// CoreClient / Noise / Tunnel / 会话上（proto/shell_transport.json，协议版本 1）。
// 规则（w5_partition_blueprint §0.3）：
//  - 原生是唯一刷新者：网页不拿 refresh_token；令牌轮换由 AppState.apply 落盘后经 transport.session 推回页面；
//  - HTTP / 文件统一经 CoreClient.http：Bearer 从原生当前会话补齐，X-Pam-Local 只给本机回环核，令牌不进 URL；
//  - 中继 / Noise / 选路 / 二次连接全在原生；网页只拿 via / via_relay / uses_relay_http / http_base；
//  - session.clear 先停掉连接 / 隧道 / 在途请求，删刷新令牌 + 设备凭据 + 绑定，并清网页 boot cache，最后回带 cleared 的确认；
//  - ownmachine.ssh.* 由 OwnMachineSSHBridge 处理；ownmachine.open 只作兼容占位（deprecated）。
import Foundation
import WebKit

private final class PendingHTTP {
    let id: String, method: String, path: String
    let headers: [String: String]
    let auth: String
    let bodyMode: String
    let timeout: TimeInterval
    var body = Data()
    var task: Task<Void, Never>?
    var cancelled = false
    init(id: String, method: String, path: String, headers: [String: String], auth: String, bodyMode: String, timeout: TimeInterval) {
        self.id = id; self.method = method; self.path = path; self.headers = headers
        self.auth = auth; self.bodyMode = bodyMode; self.timeout = timeout
    }
}

@MainActor
private final class PendingWS: NSObject, URLSessionWebSocketDelegate {
    let id: String
    let path: String
    var protocols: [String] = []
    var handle: Tunnel.Handle?
    var direct: URLSessionWebSocketTask?
    // 握手完成前由 delegate 区分失败（nil）和未协商子协议（空串）。打开后由 FramePump 接管。
    var handshake: ((String?) -> Void)?
    var parts: [Data] = []
    var kind: UInt8 = 0
    var closed = false
    var retried = false
    init(id: String, path: String) { self.id = id; self.path = path }

    nonisolated func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didOpenWithProtocol selected: String?) {
        Task { @MainActor in self.resolveHandshake(selected ?? "") }
    }

    nonisolated func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        Task { @MainActor in self.resolveHandshake(nil) }
    }

    private func resolveHandshake(_ selected: String?) {
        let callback = handshake
        handshake = nil
        callback?(selected)
    }
}

private final class AuthJoinAttempt {
    let id: String?
    var cancelled = false
    var finished = false
    var resume: (([String: Any]) -> Void)?
    var task: Task<Void, Never>?
    init(id: String?) { self.id = id }
}

private enum ShellHTTPFailure: Error {
    case auth(String)
    case offline
    case http(CoreHTTPError)
}

@MainActor
final class ShellTransportBridge {
    nonisolated static let protocolVersion = 1

    let state: AppState
    private let emit: ([String: Any]) -> Void
    private var generation = 0
    private var bufferedEvents: [[String: Any]] = []
    private var httpStreams: [String: PendingHTTP] = [:]
    private var pendingWS: [String: PendingWS] = [:]
    private var authJoins: [AuthJoinAttempt] = []
    private var lastHello: [String: Any]?
    /// 候选登录（换主机 / 选择新 Core）先暂存完整会话：只有页面用 session.save 确认后才切换当前绑定，
    /// 试连失败不覆盖当前设备凭据。
    private var pendingAuth: [String: Any]?
    nonisolated(unsafe) private var sessionObserver: NSObjectProtocol?

    init(state: AppState, emit: @escaping ([String: Any]) -> Void) {
        self.state = state
        self.emit = emit
        state.transportBridge = self
        FileOpen.shared.transport = self
        state.client?.attachTransport(self)
        sessionObserver = NotificationCenter.default.addObserver(
            forName: Notification.Name("pam.sessionRotated"), object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                guard let self, let s = self.state.nativeSession() else { return }
                self.pushSession(s, reason: "refresh")
            }
        }
    }

    deinit {
        if let o = sessionObserver { NotificationCenter.default.removeObserver(o) }
    }

    // MARK: - 页面分发

    func handle(_ body: [String: Any], frame: WKFrameInfo, web: WKWebView?) async -> (Any?, String?) {
        _ = frame
        let type = body["type"] as? String ?? ""
        switch type {
        case "transport.start":
            guard let s = body["session"] as? [String: Any] else { return (Self.errorReply("bad_request", L("缺少登录信息，请重新登录。")), nil) }
            let lastSeq = (body["last_seq"] as? NSNumber)?.intValue
            return (start(session: s, lastSeq: lastSeq, role: body["role"] as? String), nil)
        case "transport.stop":
            return (stop(reason: body["reason"] as? String ?? "user"), nil)
        case "transport.status":
            return (status(), nil)
        case "transport.rpc":
            let id = body["id"] as? String ?? UUID().uuidString
            let method = body["method"] as? String ?? ""
            let params = body["params"] as? [String: Any] ?? [:]
            let timeout: TimeInterval? = (body["timeout_ms"] as? NSNumber).map { $0.doubleValue / 1000 }
            return (await rpcReply(id: id, method: method, params: params, timeout: timeout), nil)
        case "transport.cancel":
            if let id = body["id"] as? String { cancel(id: id) }
            return (["ok": true], nil)
        case "transport.http.open":
            let id = body["id"] as? String ?? UUID().uuidString
            let method = body["method"] as? String ?? "GET"
            let path = body["path"] as? String ?? ""
            let headers: [String: String]? = (body["headers"] as? [String: String])
                ?? (body["headers"] as? [String: Any])?.reduce(into: [String: String]()) { $0[$1.key] = String(describing: $1.value) }
            let auth = body["auth"] as? String
            let bodyMode = body["body_mode"] as? String
            let total = (body["total_bytes"] as? NSNumber)?.intValue
            let timeout: TimeInterval? = (body["timeout_ms"] as? NSNumber).map { $0.doubleValue / 1000 }
            return (httpOpen(id: id, method: method, path: path, headers: headers, auth: auth, bodyMode: bodyMode,
                             totalBytes: total, timeout: timeout), nil)
        case "transport.http.chunk":
            guard let id = body["id"] as? String, let b64 = body["data_base64"] as? String, let d = Data(base64Encoded: b64) else {
                return (Self.errorReply("bad_request", L("无法读取上传内容，请重新上传。")), nil)
            }
            let seq = (body["seq"] as? NSNumber)?.intValue ?? 0
            return (httpChunk(id: id, seq: seq, data: d), nil)
        case "transport.http.end":
            guard let id = body["id"] as? String else { return (Self.errorReply("bad_request", L("上传信息不完整，请重新上传。")), nil) }
            return (httpEnd(id: id), nil)
        case "transport.http.ack":
            if let id = body["id"] as? String { httpAck(id: id, bytes: (body["bytes"] as? NSNumber)?.intValue ?? 0) }
            return (["ok": true], nil)
        case "transport.http.cancel":
            if let id = body["id"] as? String { httpCancel(id: id) }
            return (["ok": true], nil)
        case "transport.binary":
            guard let b64 = body["data_base64"] as? String, let d = Data(base64Encoded: b64) else {
                return (Self.errorReply("bad_request", L("无法读取要发送的内容。")), nil)
            }
            return (sendBinary(d), nil)
        case "transport.ws.open":
            let id = body["id"] as? String ?? UUID().uuidString
            let path = body["path"] as? String ?? ""
            let protocols = (body["protocols"] as? [String])
                ?? (body["protocols"] as? [Any])?.compactMap { $0 as? String } ?? []
            return (wsOpen(id: id, path: path, protocols: protocols), nil)
        case "transport.ws.send":
            guard let id = body["id"] as? String, let b64 = body["data_base64"] as? String, let d = Data(base64Encoded: b64) else {
                return (Self.errorReply("bad_request", L("无法读取要发送的内容。")), nil)
            }
            return (wsSend(id: id, data: d, text: body["text"] as? Bool ?? false), nil)
        case "transport.ws.close":
            if let id = body["id"] as? String {
                wsClose(id: id, code: (body["code"] as? NSNumber)?.intValue, reason: body["reason"] as? String)
            }
            return (["ok": true], nil)
        case "transport.auth.login":
            guard let base = body["base"] as? String else { return (Self.errorReply("bad_request", L("请输入 Agent Computer 的地址。")), nil) }
            return (await authLogin(base: base, nodeID: body["node_id"] as? String, displayName: body["display_name"] as? String,
                                    deviceFamily: body["device_family"] as? String, bound: body["bound"] as? String), nil)
        case "transport.auth.device":
            let secret = body["secret"] as? String ?? ""
            return (await authDevice(secret: secret, base: body["base"] as? String, nodeID: body["node_id"] as? String,
                                     displayName: body["display_name"] as? String, bound: body["bound"] as? String), nil)
        case "transport.auth.refresh":
            return (await authRefresh(), nil)
        case "transport.auth.join":
            guard let link = body["link"] as? String else { return (Self.errorReply("bad_request", L("请粘贴加入链接。")), nil) }
            return (await authJoin(link: link, nodeID: body["node_id"] as? String, displayName: body["display_name"] as? String,
                                   platform: body["platform"] as? String, id: body["id"] as? String), nil)
        case "transport.auth.cancel":
            authCancel(id: body["id"] as? String)
            return (["ok": true], nil)
        case "session.save":
            guard let s = body["session"] as? [String: Any] else { return (Self.errorReply("bad_request", L("缺少登录信息，请重新登录。")), nil) }
            return (sessionSave(s, customEntry: body["custom_entry"]), nil)
        case "session.clear":
            let scope = body["scope"] as? String ?? "local"
            guard scope == "local" else { return (Self.errorReply("bad_request", L("只能退出这台 Mac 上的登录。")), nil) }
            let clearBoot = (body["clear_boot_cache"] as? Bool) ?? true
            let page = await clearWebStorage(web, clearBootCache: clearBoot)
            let reply = sessionClear(bootCacheCleared: page.boot)
            if (reply["ok"] as? Bool) == false { return (reply, nil) }
            guard page.ok else { return (["ok": false, "error": "clear_failed", "retryable": true], nil) }
            return (reply, nil)
        case "node.projects.get":
            return (["ok": true, "projects": AgentProjectDirectoryMappings.shared.listProjects()], nil)
        case "node.projects.add":
            return (AgentProjectDirectoryMappings.shared.addProject(path: body["path"] as? String), nil)
        case "node.projects.remove":
            guard let id = body["project_id"] as? String else { return (Self.errorReply("bad_request", L("请选择项目。")), nil) }
            let ok = AgentProjectDirectoryMappings.shared.removeProject(projectID: id)
            return (ok ? (["ok": true] as [String: Any]) : Self.errorReply("not_found", L("找不到这个项目。")), nil)
        default:
            return (nil, L("未知消息"))
        }
    }

    // MARK: - 生命周期

    func start(session: [String: Any], lastSeq: Int?, role: String?) -> [String: Any] {
        _ = session; _ = role
        generation += 1
        state.ensureTransportStarted()
        if let hello = lastHello { emit(message("transport.hello", hello)) }
        let last = lastSeq ?? 0
        for e in bufferedEvents {
            let seq = (e["seq"] as? NSNumber)?.intValue ?? 0
            if seq > last { emit(e) }
        }
        let st = state.transportStateSnapshot()
        emit(message("transport.state", st))
        return ["ok": true, "generation": generation, "status": status()]
    }

    func stop(reason: String) -> [String: Any] {
        _ = reason
        generation += 1
        closeAllPending()
        bufferedEvents.removeAll()
        lastHello = nil
        state.pauseTransport()
        let st = state.transportStateSnapshot()
        emit(message("transport.state", st))
        return ["ok": true, "generation": generation]
    }

    func status() -> [String: Any] {
        var out = state.transportStatusReply()
        out["protocol"] = Self.protocolVersion
        out["generation"] = generation
        out["ok"] = true
        return out
    }

    // MARK: - RPC

    /// 契约方法（同步签名）：页面正常走 handle() 的 await rpcReply；直接调用时返回是否已接受 / 离线错误。
    func rpc(id: String, method: String, params: [String: Any], timeout: TimeInterval?) -> [String: Any] {
        _ = timeout
        guard let cl = state.client, cl.isOpen else {
            return Self.errorReply("disconnected", CoreClient.disconnectedReason)
        }
        guard !method.isEmpty else { return Self.errorReply("bad_request", L("没有指定要执行的操作。")) }
        return ["ok": true, "accepted": true, "id": id]
    }

    private func rpcReply(id: String, method: String, params: [String: Any], timeout: TimeInterval?) async -> [String: Any] {
        guard !method.isEmpty else { return Self.errorReply("bad_request", L("没有指定要执行的操作。")) }
        for attempt in 0..<2 {
            guard let cl = state.client, cl.isOpen else {
                return Self.errorReply("disconnected", CoreClient.disconnectedReason)
            }
            do {
                let r = try await cl.request(method, params, timeout: timeout ?? CoreClient.requestTimeout, id: "web:" + id)
                return ["ok": true, "result": r]
            } catch {
                if attempt == 0, Self.isUnauthorized(error) {
                    if let code = await refreshUnauthorizedCode() {
                        return Self.errorReply(code, Self.authMessage(code))
                    }
                    continue
                }
                return ["ok": false, "error": Self.errorObject(error)]
            }
        }
        return Self.errorReply("unauthorized", L("请重新登录 Familiar。"))
    }

    func cancel(id: String) {
        state.client?.cancel("web:" + id)
        if let p = httpStreams.removeValue(forKey: id) { p.cancelled = true; p.task?.cancel() }
        if let p = pendingWS[id] { finishWS(p, code: 1000, reason: L("请求已取消")) }
    }

    /// MacAgentWorker / 原生内部走同一条已鉴权会话（不再是另一套连接）。
    var isOpen: Bool { state.client?.isOpen ?? false }

    func request(_ method: String, _ params: [String: Any], timeout: TimeInterval = CoreClient.requestTimeout) async throws -> [String: Any] {
        guard let cl = state.client, cl.isOpen else { throw CoreError.bad(CoreClient.disconnectedReason) }
        return try await cl.request(method, params, timeout: timeout)
    }

    // MARK: - HTTP 流

    func httpOpen(id: String, method: String, path: String, headers: [String: String]?, auth: String?,
                  bodyMode: String?, totalBytes: Int?, timeout: TimeInterval?) -> [String: Any] {
        _ = totalBytes
        let m = method.uppercased()
        guard !id.isEmpty, ["GET", "POST", "PUT", "DELETE", "HEAD"].contains(m), !path.isEmpty,
              !ControlCharGuard.hasCRorLFOrNul(path) else {
            return Self.errorReply("bad_request", L("请求无效，请重试。"))
        }
        if let old = httpStreams.removeValue(forKey: id) { old.cancelled = true; old.task?.cancel() }
        let mode = bodyMode == "chunks" ? "chunks" : "none"
        let p = PendingHTTP(id: id, method: m, path: path, headers: Self.sanitizedHeaders(headers),
                            auth: auth == "none" ? "none" : "session", bodyMode: mode, timeout: timeout ?? 30)
        httpStreams[id] = p
        if mode != "chunks" { startHTTP(p) }
        return ["ok": true]
    }

    func httpChunk(id: String, seq: Int, data: Data) -> [String: Any] {
        _ = seq
        guard let p = httpStreams[id], p.bodyMode == "chunks", !p.cancelled else {
            return Self.errorReply("not_found", L("上传已结束，请重新上传。"))
        }
        p.body.append(data)
        return ["ok": true]
    }

    func httpEnd(id: String) -> [String: Any] {
        guard let p = httpStreams[id], !p.cancelled else { return Self.errorReply("not_found", L("上传已结束，请重新上传。")) }
        if p.bodyMode == "chunks", p.task == nil { startHTTP(p) }
        return ["ok": true]
    }

    func httpAck(id: String, bytes: Int) {
        _ = id; _ = bytes
    }

    func httpCancel(id: String) {
        guard let p = httpStreams.removeValue(forKey: id) else { return }
        p.cancelled = true
        p.task?.cancel()
    }

    private func startHTTP(_ p: PendingHTTP) {
        p.task = Task { @MainActor [weak self, weak p] in
            guard let self, let p else { return }
            await self.runHTTP(p)
        }
    }

    private func runHTTP(_ p: PendingHTTP) async {
        defer { if httpStreams[p.id] === p { httpStreams.removeValue(forKey: p.id) }; p.task = nil }
        guard !p.cancelled else { return }
        let body: Data? = p.bodyMode == "chunks" ? (p.body.isEmpty ? nil : p.body) : nil
        let req = CoreHTTPRequest(method: p.method, path: p.path, headers: p.headers, body: body,
                                  auth: p.auth, timeout: p.timeout)
        do {
            let resp = try await performHTTP(req)
            guard !p.cancelled else { return }
            let chunk = 256 * 1024
            var seq = 0
            var off = 0
            while off < resp.body.count {
                let end = min(off + chunk, resp.body.count)
                let d = resp.body.subdata(in: off..<end)
                emit(["type": "transport.http.data", "id": p.id, "seq": seq, "data_base64": d.base64EncodedString()])
                seq += 1
                off = end
            }
            emit(["type": "transport.http.end", "id": p.id, "bytes": resp.body.count, "status": resp.status, "headers": resp.headers])
        } catch let f as ShellHTTPFailure {
            guard !p.cancelled else { return }
            switch f {
            case .auth(let code):
                emit(["type": "transport.http.error", "id": p.id, "code": code, "message": Self.authMessage(code)])
            case .offline:
                emit(["type": "transport.http.error", "id": p.id, "code": "offline", "message": CoreClient.disconnectedReason])
            case .http(let e):
                let obj = Self.errorObject(e)
                emit(["type": "transport.http.error", "id": p.id, "code": obj["code"] as? String ?? "network",
                      "message": obj["message"] as? String ?? L("网络请求失败")])
            }
        } catch {
            guard !p.cancelled else { return }
            let e = Self.errorObject(error)
            emit(["type": "transport.http.error", "id": p.id, "code": e["code"] as? String ?? "network",
                  "message": e["message"] as? String ?? L("网络请求失败")])
        }
    }

    /// 原生 HTTP 统一出口：鉴权 401 先调原生 refresh 一次（同步 CoreClient 令牌），再重试一次；
    /// 只有刷新失败才把 unauthorized / needs_join / device_removed 暴露给页面。
    private func performHTTP(_ req: CoreHTTPRequest) async throws -> CoreHTTPResponse {
        guard let cl = state.client, cl.isOpen else { throw ShellHTTPFailure.offline }
        let resp: CoreHTTPResponse
        do {
            resp = try await cl.http(req)
        } catch let e as CoreHTTPError {
            throw ShellHTTPFailure.http(e)
        } catch is CancellationError {
            throw ShellHTTPFailure.http(.cancelled)
        } catch {
            throw ShellHTTPFailure.http(.network)
        }
        guard req.auth == "session", resp.status == 401 else { return resp }
        if let file = resp.fileURL { try? FileManager.default.removeItem(at: file) }
        if let code = await refreshUnauthorizedCode() { throw ShellHTTPFailure.auth(code) }
        guard let cl2 = state.client, cl2.isOpen else { throw ShellHTTPFailure.offline }
        do {
            let retried = try await cl2.http(req)
            if retried.status == 401 {
                if let file = retried.fileURL { try? FileManager.default.removeItem(at: file) }
                throw ShellHTTPFailure.auth("unauthorized")
            }
            return retried
        } catch let f as ShellHTTPFailure {
            throw f
        } catch let e as CoreHTTPError {
            throw ShellHTTPFailure.http(e)
        } catch {
            throw ShellHTTPFailure.http(.network)
        }
    }

    private func refreshUnauthorizedCode() async -> String? {
        if await state.refresh() { return nil }
        if state.removed { return "device_removed" }
        if state.reverify || state.loginIssue == "save_failed" { return "needs_join" }
        if state.wrongCore { return "wrong_core" }
        if state.loginIssue == "lan_only" { return "lan_only" }
        if state.loginIssue == "too_many" { return "too_many" }
        return "unauthorized"
    }

    nonisolated private static func authMessage(_ code: String) -> String {
        switch code {
        case "device_removed": return CoreError.deviceRemoved.localizedDescription
        case "wrong_core": return L("连接的 Agent Computer 与预期不符，请核对后重试。")
        case "lan_only": return CoreError.lanOnly.localizedDescription
        case "too_many": return CoreError.tooMany.localizedDescription
        case "needs_join": return L("这台 Mac 需要重新加入")
        case "offline": return CoreClient.disconnectedReason
        default: return L("请重新登录 Familiar。")
        }
    }

    nonisolated private static func isUnauthorized(_ error: Error) -> Bool {
        if let e = error as? CoreError {
            switch e {
            case .remote(let code, _):
                return ["unauthorized", "token_invalid", "token_expired", "token_revoked"].contains(code.lowercased())
            case .http(let code, _):
                return code == 401
            default:
                return false
            }
        }
        if let e = error as? CoreHTTPError, case .status(let code) = e { return code == 401 }
        return false
    }

    func sendBinary(_ data: Data) -> [String: Any] {
        let ok = state.client?.sendBinary(data) ?? false
        return ["ok": ok]
    }

    // MARK: - WebSocket 隧道（中继只转 Noise，云电脑 / 查看页 WS 走这里）

    func wsOpen(id: String, path: String, protocols: [String]) -> [String: Any] {
        guard !id.isEmpty, path.hasPrefix("/v1/"), !ControlCharGuard.hasCRorLFOrNul(path) else {
            return Self.errorReply("bad_request", L("地址不对"))
        }
        let route = path.split(separator: "?", maxSplits: 1).first.map(String.init) ?? path
        guard ["/v1/ws", "/v1/browser/websockify", "/v1/browser/screencast"].contains(route) else {
            return Self.errorReply("refused", L("此地址不支持这种连接方式。"))
        }
        if let old = pendingWS.removeValue(forKey: id) { old.closed = true; cancelWS(old) }
        guard URL(string: "http://pam.tunnel.invalid" + path) != nil else { return Self.errorReply("bad_request", L("地址不对")) }
        let p = PendingWS(id: id, path: path)
        p.protocols = protocols
        pendingWS[id] = p
        if let tunnel = Tunnel.current {
            startTunnelWS(p, tunnel: tunnel)
            return ["ok": true]
        }
        // 明文 LAN / 旧 Core 没有 Noise 隧道：直接连当前 Core 的 WebSocket，鉴权走 Authorization 头
        let rawBase = state.activeURL ?? state.client?.entry.url ?? state.pendingCoreBase ?? Store.defaultCoreURL
        var base = rawBase.trimmingCharacters(in: .whitespacesAndNewlines)
        while base.hasSuffix("/") { base.removeLast() }
        if base.hasPrefix("https://") { base = "wss://" + base.dropFirst(8) }
        else if base.hasPrefix("http://") { base = "ws://" + base.dropFirst(7) }
        guard (base.hasPrefix("ws://") || base.hasPrefix("wss://")), let url = URL(string: base + path) else {
            pendingWS.removeValue(forKey: id)
            return Self.errorReply("bad_request", L("地址不对"))
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        if let tok = state.client?.currentAccessToken ?? state.accessToken {
            req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
        }
        LocalAuth.apply(&req, base: rawBase)
        if !protocols.isEmpty {
            req.setValue(protocols.prefix(4).joined(separator: ","), forHTTPHeaderField: "Sec-WebSocket-Protocol")
        }
        let task = SslipHost.webSocketTask(req, base: rawBase)
        p.direct = task
        p.handshake = { [weak self, weak p] selected in
            guard let self, let p, self.pendingWS[id] === p, !p.closed, let task = p.direct else { return }
            guard let selected else {
                self.finishWS(p, code: 1006, reason: L("网络请求失败"))
                return
            }
            self.emit(["type": "transport.ws.open", "id": id, "protocol": selected])
            self.receiveDirectWS(p, task)
        }
        task.delegate = p
        task.resume()
        return ["ok": true]
    }

    private func receiveDirectWS(_ p: PendingWS, _ task: URLSessionWebSocketTask) {
        Task { @MainActor [weak self, weak p] in
            for await frame in FramePump.frames(task) {
                guard let self, let p, self.pendingWS[p.id] === p, !p.closed else { return }
                switch frame {
                case .success(let msg):
                    switch msg {
                    case .string(let s):
                        let d = Data(s.utf8)
                        self.emit(["type": "transport.ws.message", "id": p.id, "data_base64": d.base64EncodedString(), "text": true])
                    case .data(let d):
                        self.emit(["type": "transport.ws.message", "id": p.id, "data_base64": d.base64EncodedString(), "text": false])
                    @unknown default: break
                    }
                case .failure:
                    let code = task.closeCode.rawValue
                    self.finishWS(p, code: code == 0 ? 1006 : code, reason: "")
                    return
                }
            }
        }
    }

    private func startTunnelWS(_ p: PendingWS, tunnel: Tunnel) {
        guard let url = URL(string: "http://pam.tunnel.invalid" + p.path) else {
            wsError(p, code: "bad_request", message: L("地址不对"))
            return
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        if let tok = state.client?.currentAccessToken ?? state.accessToken {
            req.setValue("Bearer \(tok)", forHTTPHeaderField: "Authorization")
        }
        let base = state.activeURL ?? state.client?.entry.url ?? state.pendingCoreBase ?? Store.defaultCoreURL
        LocalAuth.apply(&req, base: base)
        let handle = tunnel.openHandle(req, body: nil, ws: true, protocols: p.protocols, sink: .init(
            head: { [weak self, weak p] status, headers in
                Task { @MainActor in
                    guard let self, let p, self.pendingWS[p.id] === p else { return }
                    if status == 101 {
                        let proto = headers.first(where: { $0.key.lowercased() == "sec-websocket-protocol" })?.value ?? ""
                        self.emit(["type": "transport.ws.open", "id": p.id, "protocol": proto])
                    } else if status == 401, !p.retried, !p.closed {
                        p.retried = true
                        p.handle?.cancel()
                        p.handle = nil
                        Task { @MainActor [weak self, weak p] in
                            guard let self, let p, !p.closed, self.pendingWS[p.id] === p else { return }
                            if let code = await self.refreshUnauthorizedCode() {
                                NSLog("WS upgrade HTTP 401: %@", code)
                                self.finishWS(p, code: 4401, reason: Self.authMessage(code))
                                return
                            }
                            guard let tunnel = Tunnel.current else {
                                NSLog("WS upgrade HTTP 401: tunnel closed after refresh")
                                self.finishWS(p, code: 4401, reason: CoreClient.disconnectedReason)
                                return
                            }
                            self.startTunnelWS(p, tunnel: tunnel)
                        }
                    } else {
                        let code = status == 401 ? 4401 : status == 403 ? 4403 : 1006
                        NSLog("WS upgrade HTTP %d", status)
                        self.finishWS(p, code: code, reason: CoreError.http(status, "").localizedDescription)
                    }
                }
            },
            data: { [weak self, weak p] d in
                Task { @MainActor in
                    guard let self, let p, self.pendingWS[p.id] === p else { return }
                    self.wsData(p, d)
                }
            },
            end: { [weak self, weak p] in
                Task { @MainActor in
                    guard let self, let p, self.pendingWS[p.id] === p else { return }
                    self.finishWS(p, code: 1000, reason: "")
                }
            },
            error: { [weak self, weak p] why in
                Task { @MainActor in
                    guard let self, let p, self.pendingWS[p.id] === p else { return }
                    NSLog("WS tunnel failed: %@", why)
                    self.wsError(p, code: "network", message: L("网络请求失败"))
                }
            }))
        p.handle = handle
    }

    func wsSend(id: String, data: Data, text: Bool) -> [String: Any] {
        guard let p = pendingWS[id], !p.closed else {
            return Self.errorReply("not_found", L("连接已断开"))
        }
        if let handle = p.handle {
            let kind: UInt8 = text ? 0x01 : 0x02
            let maxChunk = max(1, NoiseXX.chunk - 6)
            if data.isEmpty {
                handle.sendBody(Data([kind | 0x80]))
            } else {
                var i = 0
                while i < data.count {
                    let end = min(i + maxChunk, data.count)
                    var frame = Data([kind | (end >= data.count ? 0x80 : 0)])
                    frame.append(data.subdata(in: i..<end))
                    handle.sendBody(frame)
                    i = end
                }
            }
            return ["ok": true]
        }
        if let direct = p.direct {
            let msg: URLSessionWebSocketTask.Message = text
                ? .string(String(decoding: data, as: UTF8.self))
                : .data(data)
            direct.send(msg) { [weak self, weak p] err in
                guard let err else { return }
                Task { @MainActor in
                    guard let self, let p, self.pendingWS[p.id] === p else { return }
                    NSLog("WS send failed: %@", String(describing: err))
                    self.wsError(p, code: "network", message: L("发送失败"))
                }
            }
            return ["ok": true]
        }
        return Self.errorReply("not_found", L("连接已断开"))
    }

    func wsClose(id: String, code: Int?, reason: String?) {
        guard let p = pendingWS[id] else { return }
        p.handle?.close()
        let closeCode = code ?? 1000
        if let reason, !reason.isEmpty { NSLog("WS closed by page (%d): %@", closeCode, reason) }
        finishWS(p, code: closeCode, reason: closeCode == 1000 ? "" : L("连接已关闭"))
    }

    private func wsData(_ p: PendingWS, _ d: Data) {
        guard let flag = d.first else { return }
        if p.parts.isEmpty { p.kind = flag & 0x0f }
        p.parts.append(d.dropFirst())
        guard flag & 0x80 != 0 else { return }
        var all = Data()
        for part in p.parts { all.append(part) }
        p.parts.removeAll()
        emit(["type": "transport.ws.message", "id": p.id, "data_base64": all.base64EncodedString(), "text": p.kind == 0x01])
    }

    private func finishWS(_ p: PendingWS, code: Int, reason: String) {
        guard !p.closed else { return }
        p.closed = true
        if pendingWS[p.id] === p { pendingWS.removeValue(forKey: p.id) }
        cancelWS(p)
        p.parts.removeAll()
        emit(["type": "transport.ws.close", "id": p.id, "code": code, "reason": reason])
    }

    private func wsError(_ p: PendingWS, code: String, message: String) {
        guard !p.closed else { return }
        p.closed = true
        if pendingWS[p.id] === p { pendingWS.removeValue(forKey: p.id) }
        cancelWS(p)
        p.parts.removeAll()
        emit(["type": "transport.ws.error", "id": p.id, "code": code, "message": message])
    }

    private func cancelWS(_ p: PendingWS) {
        p.handle?.cancel()
        p.handle = nil
        p.direct?.cancel(with: .goingAway, reason: nil)
        p.direct = nil
    }

    // MARK: - 原生鉴权（首次 / 设备凭据 / 刷新 / 加入链接；之后原生独占刷新）

    func authLogin(base: String, nodeID: String?, displayName: String?, deviceFamily: String?, bound: String?) async -> [String: Any] {
        guard ShellBinding.usable(base) else { return Self.errorReply("bad_request", L("请检查 Agent Computer 的地址。")) }
        var body: [String: Any] = [
            "node_id": nodeID ?? Store.nodeID, "platform": "macos",
            "display_name": displayName ?? Store.displayName, "device_family": deviceFamily ?? "computer",
        ]
        if let b = bound, !b.isEmpty { body["bound"] = b }
        do {
            let o = try await CoreHTTP.post(base, "/v1/auth/login", body)
            return finishAuth(try CoreHTTP.parseAuth(o), base: base, nodeID: nodeID, reason: "login")
        } catch {
            return Self.errorReply(Self.errorObject(error))
        }
    }

    func authDevice(secret: String, base: String?, nodeID: String?, displayName: String?, bound: String?) async -> [String: Any] {
        var secretValue = secret
        if secretValue.isEmpty { secretValue = (await Keychain.deviceSecret()) ?? "" }
        guard !secretValue.isEmpty else { return Self.errorReply("unauthorized", L("这台 Mac 需要重新加入")) }
        let b = base ?? state.activeURL ?? state.pendingCoreBase ?? Store.defaultCoreURL
        guard ShellBinding.usable(b) else { return Self.errorReply("bad_request", L("请检查 Agent Computer 的地址。")) }
        var body: [String: Any] = ["secret": secretValue, "node_id": nodeID ?? Store.nodeID, "platform": "macos",
                                   "display_name": displayName ?? Store.displayName, "device_family": "computer"]
        if let bd = bound, !bd.isEmpty { body["bound"] = bd }
        do {
            let o = try await CoreHTTP.post(b, "/v1/auth/device", body)
            return finishAuth(try CoreHTTP.parseAuth(o), base: b, nodeID: nodeID, reason: "device")
        } catch {
            return Self.errorReply(Self.errorObject(error))
        }
    }

    func authRefresh() async -> [String: Any] {
        let ok = await state.refresh()
        if ok {
            let s = state.nativeSession().map { publicSession($0) }
            if let s { pushSession(s, reason: "refresh") }
            let value: Any = s.map { $0 as Any } ?? NSNull()
            return ["ok": true, "session": value]
        }
        var code = "offline"
        if state.removed { code = "device_removed" }
        else if state.wrongCore { code = "wrong_core" }
        else if state.loginIssue == "lan_only" { code = "lan_only" }
        else if state.loginIssue == "too_many" { code = "too_many" }
        else if state.reverify || state.loginIssue == "save_failed" { code = "needs_join" }
        return Self.errorReply(code, Self.authMessage(code))
    }

    func authJoin(link: String, nodeID: String?, displayName: String?, platform: String?, id: String? = nil) async -> [String: Any] {
        let attempt = AuthJoinAttempt(id: id)
        authJoins.append(attempt)
        defer { authJoins.removeAll { $0 === attempt } }
        return await withCheckedContinuation { (cont: CheckedContinuation<[String: Any], Never>) in
            if attempt.cancelled {
                cont.resume(returning: Self.errorReply("cancelled", L("已取消加入")))
                return
            }
            attempt.resume = { cont.resume(returning: $0) }
            attempt.task = Task { @MainActor in
                let result = await self.performAuthJoin(link: link, nodeID: nodeID, displayName: displayName,
                                                        platform: platform, attempt: attempt)
                self.finishAuthJoin(attempt, result)
            }
        }
    }

    private func finishAuthJoin(_ attempt: AuthJoinAttempt, _ result: [String: Any]) {
        guard !attempt.finished else { return }
        attempt.finished = true
        let resume = attempt.resume
        attempt.resume = nil
        resume?(result)
    }

    private func performAuthJoin(link: String, nodeID: String?, displayName: String?, platform: String?,
                                 attempt: AuthJoinAttempt) async -> [String: Any] {
        _ = platform
        guard !attempt.cancelled else { return Self.errorReply("cancelled", L("已取消加入")) }
        guard let j = FirstOpen.parseJoin(link) else { return Self.errorReply("bad_url", L("加入链接无效，请检查后重试。")) }
        let probes = await FirstOpen.probeRoster(j.roster) { await CoreHTTP.healthy($0) }
        guard !attempt.cancelled else { return Self.errorReply("cancelled", L("已取消加入")) }
        let ranked = FirstOpen.rankedLines(probes)
        guard !ranked.isEmpty else { return Self.errorReply("network", L("无法连接到 Agent Computer，请检查网络后重试。")) }
        var raw: [String: Any]?
        var worked = 0
        var lastError: Error = CoreError.bad(L("无法连接到 Agent Computer，请检查网络后重试。"))
        for (step, idx) in ranked.enumerated() {
            guard !attempt.cancelled, !Task.isCancelled else { return Self.errorReply("cancelled", L("已取消加入")) }
            do {
                raw = try await ClaimLogin.join(base: j.roster[idx].url, corePub: j.corePub, token: j.token,
                                                nodeId: nodeID ?? Store.nodeID, displayName: displayName ?? Store.displayName)
                guard !attempt.cancelled else { return Self.errorReply("cancelled", L("已取消加入")) }
                worked = idx
                break
            } catch let e as ClaimLoginError {
                if attempt.cancelled { return Self.errorReply("cancelled", L("已取消加入")) }
                lastError = e
                if step >= 1 || !FirstOpen.retryableHandshake(e.code, terminal: e.isTerminal) { return Self.errorReply(Self.errorObject(e)) }
            } catch {
                if attempt.cancelled || error is CancellationError { return Self.errorReply("cancelled", L("已取消加入")) }
                lastError = error
                break
            }
        }
        guard !attempt.cancelled else { return Self.errorReply("cancelled", L("已取消加入")) }
        guard let auth = raw else { return Self.errorReply(Self.errorObject(lastError)) }
        var session = FirstOpen.joinSession(auth: auth, join: j, worked: worked)
        session["base"] = j.roster[worked].url
        if (session["node_id"] as? String ?? "").isEmpty { session["node_id"] = nodeID ?? Store.nodeID }
        if (session["host_id"] as? String ?? "").isEmpty { session["host_id"] = j.hostId }
        if (session["core_pub"] as? String ?? "").isEmpty { session["core_pub"] = j.corePub }
        session["saved_at"] = Int(Date().timeIntervalSince1970 * 1000)
        guard !attempt.cancelled else { return Self.errorReply("cancelled", L("已取消加入")) }
        return acceptAuthSession(session, reason: "join")
    }

    func authCancel(id: String?) {
        let matched: [AuthJoinAttempt]
        if let id {
            let exact = authJoins.filter { $0.id == id }
            matched = exact.isEmpty ? authJoins.filter { $0.id == nil } : exact
        } else {
            matched = authJoins
        }
        for attempt in matched { cancelAuthJoin(attempt) }
        pendingAuth = nil
    }

    private func cancelAuthJoin(_ attempt: AuthJoinAttempt) {
        guard !attempt.cancelled else { return }
        attempt.cancelled = true
        attempt.task?.cancel()
        guard !attempt.finished else { return }
        attempt.finished = true
        let resume = attempt.resume
        attempt.resume = nil
        resume?(Self.errorReply("cancelled", L("已取消加入")))
    }

    private func authSessionDict(_ a: AuthResult, base: String, nodeID: String?) -> [String: Any] {
        var s: [String: Any] = [
            "access_token": a.access, "refresh_token": a.refresh, "expires_in": a.expiresIn,
            "owner_id": a.ownerID, "base": base, "node_id": nodeID ?? Store.nodeID,
            "saved_at": Int(Date().timeIntervalSince1970 * 1000),
            "roster": a.roster.map { e -> [String: Any] in
                var o: [String: Any] = ["core_id": e.core_id, "url": e.url, "priority": e.priority]
                if let k = e.kind { o["kind"] = k }
                return o
            },
        ]
        if !a.corePub.isEmpty { s["core_pub"] = a.corePub }
        if !a.hostID.isEmpty { s["host_id"] = a.hostID }
        if !a.deviceSecret.isEmpty { s["device_secret"] = a.deviceSecret }
        return s
    }

    private func finishAuth(_ a: AuthResult, base: String, nodeID: String?, reason: String) -> [String: Any] {
        acceptAuthSession(authSessionDict(a, base: base, nodeID: nodeID), reason: reason)
    }

    /// 同主机 / 未绑定直接落盘并接管；试连另一台 Familiar（候选登录）先暂存完整凭据，等 session.save + custom_entry 确认后再切换。
    private func acceptAuthSession(_ full: [String: Any], reason: String) -> [String: Any] {
        let host = (full["host_id"] as? String ?? "").lowercased()
        let bound = Store.boundHost.lowercased()
        let pub = publicSession(full)
        if bound.isEmpty || host.isEmpty || host == bound {
            guard state.saveNativeSession(full, customEntry: nil) else {
                return Self.errorReply("session_save_failed", L("没能在这台设备上保存连接设置，请检查存储空间和写入权限。"))
            }
            pendingAuth = nil
            bufferedEvents.removeAll()
            lastHello = nil
            generation += 1
            state.ensureTransportStarted()
            let current = state.nativeSession().map { publicSession($0) } ?? pub
            pushSession(current, reason: reason)
            return ["ok": true, "session": current, "generation": generation]
        }
        pendingAuth = full
        return ["ok": true, "session": pub, "generation": generation]
    }

    // MARK: - 会话保存 / 清除（logout parity）

    func sessionSave(_ session: [String: Any], customEntry: Any?) -> [String: Any] {
        var merged = session
        let ce: [String: Any]? = (customEntry as? [String: Any]) ?? (merged["custom_entry"] as? [String: Any])
        if let ce { merged["custom_entry"] = ce }
        let rt = merged["refresh_token"] as? String ?? ""
        if rt.isEmpty, let pending = pendingAuth, Self.pendingMatches(pending, merged) {
            var full = pending
            for key in ["base", "host_id", "core_pub", "node_id", "access_token", "expires_in", "owner_id", "roster", "saved_at"] {
                if let v = merged[key] { full[key] = v }
            }
            if let ce { full["custom_entry"] = ce }
            guard state.saveNativeSession(full, customEntry: ce) else {
                return Self.errorReply("session_save_failed", L("没能在这台设备上保存连接设置，请检查存储空间和写入权限。"))
            }
            pendingAuth = nil
            generation += 1
            lastHello = nil
            bufferedEvents.removeAll()
            let pub = state.nativeSession().map { publicSession($0) } ?? publicSession(full)
            pushSession(pub, reason: "login")
            return ["ok": true, "generation": generation]
        }
        let prevHost = Store.boundHost.lowercased()
        let prevPub = Store.corePub
        let prevBase = state.activeURL ?? state.pendingCoreBase ?? ""
        guard state.saveNativeSession(merged, customEntry: ce) else {
            return Self.errorReply("session_save_failed", L("没能在这台设备上保存连接设置，请检查存储空间和写入权限。"))
        }
        if let pending = pendingAuth, Self.pendingMatches(pending, merged) { pendingAuth = nil }
        generation += 1
        let newHost = Store.boundHost.lowercased()
        let newPub = Store.corePub
        let newBase = state.activeURL ?? state.pendingCoreBase ?? ""
        if newHost != prevHost || newPub != prevPub || newBase != prevBase {
            lastHello = nil
            bufferedEvents.removeAll()
        }
        if let ns = state.nativeSession() { pushSession(publicSession(ns), reason: "login") }
        return ["ok": true, "generation": generation]
    }

    private static func pendingMatches(_ pending: [String: Any], _ session: [String: Any]) -> Bool {
        let ph = (pending["host_id"] as? String ?? "").lowercased()
        let sh = (session["host_id"] as? String ?? "").lowercased()
        if !ph.isEmpty, !sh.isEmpty, ph != sh { return false }
        let pp = pending["core_pub"] as? String ?? ""
        let sp = session["core_pub"] as? String ?? ""
        if !pp.isEmpty, !sp.isEmpty, pp != sp { return false }
        if !ph.isEmpty || !pp.isEmpty { return true }
        let pb = (pending["base"] as? String ?? "").trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let sb = (session["base"] as? String ?? "").trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        return !pb.isEmpty && pb == sb
    }

    func sessionClear() -> [String: Any] { sessionClear(bootCacheCleared: true) }

    func sessionClear(bootCacheCleared: Bool) -> [String: Any] {
        generation += 1
        closeAllPending()
        bufferedEvents.removeAll()
        lastHello = nil
        pendingAuth = nil
        let ok = state.clearSessionForBridge()
        if ok {
            return [
                "ok": true,
                "cleared": ["transport": true, "session": true, "device_secret": true, "tunnel": true, "boot_cache": bootCacheCleared],
                "generation": generation,
            ]
        }
        return ["ok": false, "error": "clear_failed", "retryable": true]
    }

    /// session.clear 的页面清理：清掉账号固定的 localStorage / sessionStorage 键与 owner 草稿前缀，保留访客凭据；
    /// 同时清掉非 localStorage / sessionStorage 的 WebKit 数据（缓存 / cookie / IndexedDB / Service Worker 等）。
    /// 返回 (页面清理是否成功, boot_cache 是否确认清掉)；web 为 nil 时 boot_cache 为 false，不虚报 true。
    private func clearWebStorage(_ web: WKWebView?, clearBootCache: Bool) async -> (ok: Bool, boot: Bool) {
        guard let web else { return (ok: true, boot: false) }
        let clearBootJS = clearBootCache ? "true" : "false"
        let js = """
        (function(){
          try {
            var bootKey = 'pam.boot.v1';
            var participant = 'pam.participant.v1';
            var clearBoot = \(clearBootJS);
            var fixed = ['pam.boot.v1','pam.session','pam.device_secret','pam.main_session',
              'pam.first_send','pam.memory.from','pam.memory.search_q','pam.search_back','pam.settings.page',
              'pam.open_agent_panel','pam.newside.prefill','pam.newgroup','pam.router.session'];
            var prefixes = ['pam.draft.','pam.memory.draft.','pam.carry.'];
            function drop(storage, key) { if (!key || key === participant) return; try { storage.removeItem(key); } catch (e) {} }
            function purge(storage) {
              for (var i = 0; i < fixed.length; i++) {
                var k = fixed[i];
                if (k === bootKey && !clearBoot) continue;
                drop(storage, k);
              }
              var keys = [];
              for (var j = 0; j < storage.length; j++) {
                var kk = storage.key(j);
                if (kk && prefixes.some(function(p) { return kk.indexOf(p) === 0; })) keys.push(kk);
              }
              for (var n = 0; n < keys.length; n++) drop(storage, keys[n]);
            }
            try { purge(localStorage); } catch (e) {}
            try { purge(sessionStorage); } catch (e) {}
            if (!clearBoot) return true;
            return localStorage.getItem(bootKey) === null;
          } catch (e) { return false; }
        })()
        """
        do {
            let keep: Set<String> = [WKWebsiteDataTypeLocalStorage, "WKWebsiteDataTypeSessionStorage"]
            let types = WKWebsiteDataStore.allWebsiteDataTypes().subtracting(keep)
            if !types.isEmpty {
                await web.configuration.websiteDataStore.removeData(ofTypes: types, modifiedSince: .distantPast)
            }
            let r = try await web.evaluateJavaScript(js)
            let ok = (r as? Bool) ?? false
            return (ok: ok, boot: clearBootCache && ok)
        } catch { return (ok: false, boot: false) }
    }

    // MARK: - 文件 / 附件下载（FileOpen 用；不再有独立 URLSession 鉴权）

    /// 下载到临时文件并返回文件 URL（不把大文件整份读进内存）；FileOpen 再 move 进缓存。
    /// 401 走原生 refresh 一次并重试；刷新失败对外只暴露 auth（reason: auth）。
    func httpFetch(path: String, key: String, headers: [String: String]?, progress: @escaping (Double) -> Void) async throws -> URL {
        _ = key
        let req = CoreHTTPRequest(method: "GET", path: path, headers: Self.sanitizedHeaders(headers), body: nil,
                                  auth: "session", timeout: 300, progress: progress)
        do {
            let resp = try await performHTTP(req)
            guard resp.status == 200 else {
                if let file = resp.fileURL { try? FileManager.default.removeItem(at: file) }
                throw CoreHTTPError.status(resp.status)
            }
            guard let file = resp.fileURL else { throw CoreHTTPError.network }
            if resp.expectedBytes > 0 {
                let attrs: [FileAttributeKey: Any] = (try? FileManager.default.attributesOfItem(atPath: file.path)) ?? [:]
                let size = (attrs[.size] as? NSNumber)?.int64Value ?? -1
                if size != resp.expectedBytes {
                    try? FileManager.default.removeItem(at: file)
                    throw CoreHTTPError.size
                }
            }
            return file
        } catch let f as ShellHTTPFailure {
            switch f {
            case .auth: throw CoreHTTPError.status(401)
            case .offline: throw CoreHTTPError.offline
            case .http(let e): throw e
            }
        }
    }

    // MARK: - 推送

    func pushEvent(_ frame: [String: Any]) {
        let seq = (frame["seq"] as? NSNumber)?.intValue ?? 0
        if seq > 0, bufferedEvents.contains(where: { ($0["seq"] as? NSNumber)?.intValue == seq }) { return }
        var msg = frame
        msg["type"] = "transport.event"
        if seq > 0 {
            bufferedEvents.append(msg)
            if bufferedEvents.count > 512 { bufferedEvents.removeFirst(bufferedEvents.count - 512) }
        }
        emit(msg)
    }

    func pushState(_ state: [String: Any]) {
        let phase = state["state"] as? String ?? ""
        if phase != "connected" && phase != "local" { lastHello = nil }
        emit(message("transport.state", state))
    }

    /// 离开已连接态（断线 / 重连 / 切核 / 登出）时原子清掉旧的 hello：
    /// transport.start 不得重放上一轮的 hello 让网页误以为已连接。
    func clearHello() {
        lastHello = nil
    }

    func pushHello(_ hello: [String: Any]) {
        if hello["resync"] as? Bool == true { bufferedEvents.removeAll() }
        lastHello = hello
        emit(message("transport.hello", hello))
    }

    /// Core 顶层业务推送帧（stream.frame / stream.snapshot / voice.transcript / voice.error 及未来新增 type）→ transport.event；
    /// 没有 seq、不进补推缓冲（断线靠重订阅快照 / 历史校正），固定 seq=0，不推进持久事件游标。
    func pushTemporaryFrame(_ frame: [String: Any]) {
        guard let type = frame["type"] as? String,
              !type.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        emit(["type": "transport.event", "event": type, "payload": frame, "seq": 0,
              "ts_ms": Int(Date().timeIntervalSince1970 * 1000)])
    }

    /// Core 报 reset / 换纪元时清掉旧 Core 的事件缓冲（AppState.forwardTransportHello 调用）。
    func resetEventReplay() {
        bufferedEvents.removeAll()
    }

    func pushSession(_ session: [String: Any]?) {
        pushSession(session, reason: nil)
    }

    private func pushSession(_ session: [String: Any]?, reason: String?) {
        var msg: [String: Any] = ["type": "transport.session"]
        msg["session"] = session.map { $0 as Any } ?? NSNull()
        if let reason { msg["reason"] = reason }
        emit(msg)
    }

    // MARK: - 工具

    private func message(_ type: String, _ fields: [String: Any]) -> [String: Any] {
        var out = fields
        out["type"] = type
        return out
    }

    /// NativeSession 交给网页前去掉 refresh_token / device_secret（原生独占刷新与设备凭据）。
    private func publicSession(_ s: [String: Any]) -> [String: Any] {
        var out = s
        out.removeValue(forKey: "refresh_token")
        out.removeValue(forKey: "device_secret")
        out["transport_protocol"] = Self.protocolVersion
        if out["base"] == nil, let base = state.activeURL ?? state.pendingCoreBase { out["base"] = base }
        return out
    }

    private func closeAllPending() {
        for (_, p) in httpStreams { p.cancelled = true; p.task?.cancel() }
        httpStreams.removeAll()
        for (_, p) in pendingWS { p.closed = true; cancelWS(p) }
        pendingWS.removeAll()
        for a in authJoins { cancelAuthJoin(a) }
    }

    nonisolated static func sanitizedHeaders(_ headers: [String: String]?) -> [String: String] {
        CoreClient.sanitizedHeaders(headers)
    }

    nonisolated static func errorObject(_ error: Error) -> [String: Any] {
        if let e = error as? CoreHTTPError {
            switch e {
            case .status(let s):
                let code = s == 401 ? "unauthorized" : s == 403 ? "forbidden" : e.code
                return ["code": code, "message": e.message]
            default:
                return ["code": e.code, "message": e.message]
            }
        }
        if let e = error as? ClaimLoginError {
            let message: String
            switch e {
            case .unauthorized: message = L("加入链接已失效，请在已登录的设备上复制新链接。")
            case .nodeTaken: message = CoreError.nodeTaken.localizedDescription
            case .deviceRemoved, .wrongCore, .refused("too_many"), .refused("lan_only"): message = authMessage(e.code)
            case .clientTooOld: message = L("请先更新这台 Mac 上的 Familiar 再登录")
            case .timeout: message = L("登录超时，请稍后重试")
            case .network(let error):
                NSLog("Join failed: %@", String(describing: error))
                message = L("无法连接到 Agent Computer，请检查网络后重试。")
            case .badResponse: message = L("无法确认登录结果，请检查 Agent Computer 上的 Familiar 版本")
            case .refused: message = L("Agent Computer 拒绝了这次加入请求。")
            }
            return ["code": e.code, "message": message]
        }
        if let e = error as? CoreError {
            switch e {
            case .remote(let code, _):
                return ["code": code, "message": e.localizedDescription]
            case .bad(let detail):
                let code: String
                switch detail {
                case CoreClient.requestTimeoutReason: code = "timeout"
                case CoreClient.disconnectedReason: code = "disconnected"
                case "cancelled": code = "cancelled"
                default: code = "offline"
                }
                return ["code": code, "message": e.localizedDescription]
            case .http(let code, _):
                NSLog("Bridge request failed: HTTP %d", code)
                let c: String = code == 401 ? "unauthorized" : code == 403 ? "forbidden" : code == 429 ? "too_many" : "http_\(code)"
                return ["code": c, "message": e.localizedDescription]
            case .deviceRemoved: return ["code": "device_removed", "message": e.localizedDescription]
            case .lanOnly: return ["code": "lan_only", "message": e.localizedDescription]
            case .tooMany: return ["code": "too_many", "message": e.localizedDescription]
            case .wrongCore(_): return ["code": "wrong_core", "message": e.localizedDescription]
            case .notPrimary(_): return ["code": "not_primary", "message": e.localizedDescription]
            case .nodeTaken: return ["code": "node_taken", "message": e.localizedDescription]
            case .deviceLimit: return ["code": "device_limit", "message": e.localizedDescription]
            }
        }
        if error is URLError { return ["code": "network", "message": L("网络请求失败")] }
        return ["code": "error", "message": L("请求未完成，请重试。")]
    }

    nonisolated static func errorReply(_ code: String, _ message: String? = nil, data: [String: Any]? = nil) -> [String: Any] {
        var e: [String: Any] = ["code": code]
        if let message { e["message"] = message }
        if let data { e["data"] = data }
        return ["ok": false, "error": e]
    }

    nonisolated static func errorReply(_ e: [String: Any]) -> [String: Any] {
        ["ok": false, "error": e]
    }
}
