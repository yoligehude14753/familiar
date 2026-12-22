// 原生长连接（proto/CONTRACT.md「WebSocket 帧」）：有 core_pub 走 /v1/noise 加密并钉公钥，没有（老 Core）走明文 /v1/ws。
// 照 macos CoreClient.swift 搬来，去掉了 iPhone 用不上的 HTTP 隧道和本地核；设备命令交给 NodeHost（ios-node 填模块）。
// 进后台由 App 主动 close，回前台重新连（iOS 不常驻后台）。
import CryptoKit
import Foundation

@MainActor
final class CoreLink {
    let entry: RosterEntry
    let device: DeviceIdentity
    private let accessToken: String
    private let lastSeq: () -> Int
    private let saveSeq: (Int) -> Void
    private var task: URLSessionWebSocketTask?
    private var pending: [String: CheckedContinuation<[String: Any], Error>] = [:]
    private var nextID = 0
    private var lastRx = Date()
    private var probeNow = false
    private var pingAt: Date?
    private var pinger: Task<Void, Never>?
    private var closed = false
    var isOpen: Bool { !closed }
    private(set) var coreID: String

    var onReady: ((String) -> Void)?
    var onEvent: ((String, [String: Any]) -> Void)?
    var onClose: ((String) -> Void)?
    var onPong: ((TimeInterval?) -> Void)?

    private let pin: Data?
    private var noiseTx: NoiseXX.CipherState?
    private var noiseRx: NoiseXX.CipherState?
    private var noiseBuf = Data()

    static let pinMismatchReason = "Familiar 公钥对不上"
    static let removedReason = "device_removed"
    static let notPrimaryReason = "not_primary"

    init(entry: RosterEntry, accessToken: String, device: DeviceIdentity, pin: Data? = nil,
         lastSeq: @escaping () -> Int = { 0 }, saveSeq: @escaping (Int) -> Void = { _ in }) {
        self.entry = entry
        self.accessToken = accessToken
        self.device = device
        self.pin = pin
        self.lastSeq = lastSeq
        self.saveSeq = saveSeq
        coreID = entry.core_id
    }

    /// build / route / tz 没有就不带，老 Core 忽略
    static func hello(token: String, device: DeviceIdentity, lastSeq: Int, build: String?, route: String?, tz: String) -> [String: Any] {
        var h: [String: Any] = ["type": "hello", "access_token": token, "node_id": device.nodeID, "platform": device.platform, "last_seq": lastSeq,
                                "connection_role": "control"]  // 原生层只收设备命令、不读聊天正文（同 macOS CoreClient）
        if let b = build, !b.isEmpty { h["build"] = b }
        if let r = route, ["lan", "tailscale", "public", "relay", "local"].contains(r) { h["route"] = r }
        if !tz.isEmpty { h["tz"] = tz }
        return h
    }

    private var helloFrame: [String: Any] {
        Self.hello(token: accessToken, device: device, lastSeq: lastSeq(),
                   build: Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String,
                   route: entry.resolvedKind, tz: TimeZone.current.identifier)
    }

    static func socketURL(_ base: String, noise: Bool) -> URL? {
        var s = base
        while s.hasSuffix("/") { s.removeLast() }
        if s.hasPrefix("https://") { s = "wss://" + s.dropFirst(8) } else if s.hasPrefix("http://") { s = "ws://" + s.dropFirst(7) }
        return URL(string: s + (noise ? "/v1/noise" : "/v1/ws"))
    }

    func connect() {
        guard let url = Self.socketURL(entry.url, noise: pin != nil) else { finish("地址无效"); return }
        let t = URLSession.shared.webSocketTask(with: url)
        t.maximumMessageSize = 16 << 20
        task = t
        t.resume()
        if let pin { Task { await self.noiseHandshake(t, pin) }; return }
        send(helloFrame)
        receiveLoop()
    }

    private func noiseHandshake(_ t: URLSessionWebSocketTask, _ pin: Data) async {
        let hs = NoiseXX.Handshake(initiator: true, s: Curve25519.KeyAgreement.PrivateKey())
        do {
            try await t.send(.data(try hs.write()))
            guard case .data(let m2) = try await t.receive() else { throw NoiseError.state }
            _ = try hs.read(m2)
            guard hs.rs == pin else { t.cancel(with: .normalClosure, reason: nil); finish(Self.pinMismatchReason); return }
            try await t.send(.data(try hs.write(try JSONSerialization.data(withJSONObject: helloFrame))))
            (noiseTx, noiseRx) = hs.split()
            receiveLoop()
        } catch { finish("Noise 握手失败：\(error)") }
    }

    func close() { finish("连接已关闭") }

    func request(_ method: String, _ params: [String: Any]) async throws -> [String: Any] {
        guard !closed else { throw CoreError.bad("连接已关闭") }
        nextID += 1
        let id = "i\(nextID)"
        return try await withCheckedThrowingContinuation { c in
            pending[id] = c
            send(["type": "req", "id": id, "method": method, "params": params])
        }
    }

    private func send(_ obj: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: obj) else { return }
        let done: @Sendable (Error?) -> Void = { [weak self] err in
            if let err { Task { @MainActor in self?.finish("发送失败：\(err.localizedDescription)") } }
        }
        if pin != nil {
            guard let tx = noiseTx else { return }
            for block in Self.blocks(data) {
                guard let ct = try? tx.encrypt(Data(), block) else { finish("加密失败"); return }
                task?.send(.data(ct), completionHandler: done)
            }
            return
        }
        task?.send(.string(String(decoding: data, as: UTF8.self)), completionHandler: done)
    }

    /// Noise 分块：每块首字节 bit0 = 末块
    static func blocks(_ data: Data) -> [Data] {
        var out: [Data] = []
        var i = 0
        repeat {
            let end = min(i + NoiseXX.chunk, data.count)
            var b = Data([end >= data.count ? 1 : 0])
            b.append(data.subdata(in: i..<end))
            out.append(b)
            i = end
        } while i < data.count
        return out
    }

    private func noiseOpen(_ ct: Data) -> String? {
        guard let rx = noiseRx, let pt = try? rx.decrypt(Data(), ct), let flag = pt.first else { finish("解密失败"); return nil }
        if flag & 4 != 0 { return nil }  // HTTP 流帧：iPhone 不开隧道
        noiseBuf.append(pt.dropFirst())
        if noiseBuf.count > NoiseXX.maxFrame { finish("帧太大"); return nil }
        guard flag & 1 == 1 else { return nil }
        defer { noiseBuf = Data() }
        return flag & 2 == 0 ? String(data: noiseBuf, encoding: .utf8) : nil
    }

    private func receiveLoop() {
        task?.receive { [weak self] result in
            Task { @MainActor in
                guard let self, !self.closed else { return }
                switch result {
                case .failure(let e):
                    let code = self.task?.closeCode.rawValue
                    self.finish(code == 4503 ? Self.notPrimaryReason : code == 4401 ? "unauthorized" : e.localizedDescription)
                case .success(let msg):
                    self.lastRx = Date()
                    var text: String?
                    switch msg {
                    case .string(let s): text = self.pin == nil ? s : nil
                    case .data(let d): text = self.pin == nil ? String(data: d, encoding: .utf8) : self.noiseOpen(d)
                    @unknown default: break
                    }
                    if let text, let obj = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any] {
                        self.handle(obj)
                    }
                    if !self.closed { self.receiveLoop() }
                }
            }
        }
    }

    private func handle(_ f: [String: Any]) {
        switch f["type"] as? String {
        case "hello_ok":
            if let role = f["role"] as? String, !["primary", "local", "hybrid"].contains(role) { finish(Self.notPrimaryReason); return }
            if let seq = f["seq"] as? Int, seq < lastSeq() { saveSeq(seq) }
            if let cid = f["core_id"] as? String, !cid.isEmpty { coreID = cid }
            startPinger()
            Task { await self.registerNode() }
            onReady?(coreID)
        case "pong":
            lastRx = Date()
            onPong?(pingAt.map { Date().timeIntervalSince($0) })
            pingAt = nil
        case "res":
            guard let id = f["id"] as? String, let c = pending.removeValue(forKey: id) else { return }
            if f["ok"] as? Bool == true {
                c.resume(returning: f["result"] as? [String: Any] ?? [:])
            } else {
                let e = f["error"] as? [String: Any] ?? [:]
                c.resume(throwing: CoreError.remote(e["code"] as? String ?? "error", e["message"] as? String ?? ""))
            }
        case "event":
            if let seq = f["seq"] as? Int, seq > lastSeq() { saveSeq(seq) }
            let name = f["event"] as? String ?? ""
            onEvent?(name, f)
        case "invoke":
            guard let id = f["id"] as? String, let cmd = f["command"] as? String else { return }
            let params = f["params"] as? [String: Any] ?? [:]
            let box = ParamsBox(params)
            Task { await self.runInvoke(id: id, command: cmd, params: box.value) }
        case "error":
            let e = f["error"] as? [String: Any] ?? f
            switch e["code"] as? String {
            case "device_removed": finish(Self.removedReason)
            case "not_primary": finish(Self.notPrimaryReason)
            case let c: finish("hello 被拒：\(c ?? "") \(e["message"] as? String ?? "")")
            }
        default:
            break
        }
    }

    private struct ParamsBox: @unchecked Sendable { let value: [String: Any]; init(_ v: [String: Any]) { value = v } }

    static func invokeResult(id: String, result: Result<[String: Any], Error>) -> [String: Any] {
        switch result {
        case .success(let r): return ["invoke_id": id, "ok": true, "result": r]
        case .failure(let e as NodeError): return ["invoke_id": id, "ok": false, "error": ["code": e.code, "message": e.message]]
        case .failure(let e): return ["invoke_id": id, "ok": false, "error": ["code": "failed", "message": e.localizedDescription]]
        }
    }

    private func runInvoke(id: String, command: String, params: [String: Any]) async {
        let r: Result<[String: Any], Error>
        do { r = .success(try await NodeHost.shared.invoke(command, params: params)) } catch { r = .failure(error) }
        guard !closed else { return }
        _ = try? await request("client.invoke.result", Self.invokeResult(id: id, result: r))
    }

    func registerNode() async {
        do {
            _ = try await request("node.register", [
                "node_id": device.nodeID, "display_name": device.displayName, "platform": device.platform,
                "commands": NodeHost.shared.commands, "permissions": NodeHost.shared.permissions,
            ])
            NodeHost.shared.attached(self)
        } catch {
            NSLog("node.register 失败：\(error.localizedDescription)")
        }
    }

    func probe() { probeNow = true }

    private func startPinger() {
        pinger?.cancel()
        lastRx = Date()
        var live = PingLiveness(now: Date().timeIntervalSinceReferenceDate)
        pinger = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: UInt64(PingLiveness.tick * 1_000_000_000))
                guard let self, !Task.isCancelled else { return }
                let probe = self.probeNow
                self.probeNow = false
                switch live.step(now: Date().timeIntervalSinceReferenceDate, lastRx: self.lastRx.timeIntervalSinceReferenceDate, probe: probe, uploading: false) {
                case .none: break
                case .ping: self.pingAt = Date(); self.send(["type": "ping"])
                case .dead(let why): self.finish(why); return
                }
            }
        }
    }

    private func finish(_ why: String) {
        guard !closed else { return }
        closed = true
        pinger?.cancel()
        task?.cancel(with: .goingAway, reason: nil)
        let ps = pending
        pending = [:]
        for c in ps.values { c.resume(throwing: CoreError.bad(why)) }
        NodeHost.shared.detached()
        onClose?(why)
    }
}
