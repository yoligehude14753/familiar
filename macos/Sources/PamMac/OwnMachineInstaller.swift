// 「用自己的机器当 Core」期一：Mac 代用户 ssh 到远端 Linux 装 Core 的协调层（SSHConnection.swift + 中继配对 + claim 首次登录串起来）。
// 流程：试连 ssh（先密钥；没填密码而密钥不通报 needPassword）→ 生成 32 字节 claim → 中继 POST /join 拿接入码 → 上传 install_core.sh 到 /tmp/pam_install.sh →
//       执行 `bash /tmp/pam_install.sh --join <code> --secrets-stdin --background`（stdin 两行：sudo 密码，root 或没填密码留空 / claim；proto/CONTRACT.md「一键安装」）
//       把安装交给服务器后台跑 → 每几秒 `--poll <已看过的行数>` 取新输出，解析 STEP: / DETECT_RESULT:；ssh 断了安装照跑，这边重试连接接着看（推 reconnecting）→
//       GET /wait?code= 等 Core 注册（host_id、core_pub）→ 最后一步带 online {host_id, core_pub, relay_url, claim} 和 detectResult 给页面。
//       claim 首次登录、注册新入口由页面做（web lib/ownMachine.ts claimLogin），原生不碰。
//       装完 ssh 连接留着给「启动引擎」用：页面 ownmachine.finish 或 30 分钟后释放。
// 安全：密码和 claim 只走 stdin，不进命令行（ps / 远端 shell 历史看不到）；接入码按 J-xxxxxxxx、引擎地址按 http(s) 校验后再拼进命令。
// 重试：同一台、inFlightTTL 内沿用上一次的接入码和 claim（只在内存），脚本认出同一次安装直接接上（BG:attached）；否则换新码，脚本停掉旧的、按续装记录接着装。
// 调用方：OwnMachineModel（非 UI 协调层）→ OwnMachineSSHBridge（React 的 ownmachine.ssh.* 桥）实现 OwnMachineHost 收进度：{step 0…5, state, detectResult?, error?, code?}。
// 进度：脚本输出（stdout、stderr 两路逐行）全交给 InstallProgressParser，用它的 step 事件，这里不自己映射 STEP id；
//       第 0 步 ssh 连上后推 done，第 5 步等 start done（脚本在 start 步里等 health）和 DETECT_RESULT 都到、中继配对好才推 done。
import Foundation
import Security

/// 推给页面的一次进度（setOwnMachineProgress 的参数）
struct OwnMachineProgress: Equatable {
    var step: Int                    // 0…5
    var total: Int = OwnMachineInstaller.steps.count
    var label: String
    var state: String = "running"    // running / done / error
    var detectResult: String? = nil  // DETECT_RESULT 的 JSON 原文（已校验是对象）
    var error: String? = nil         // 给用户看的中文说明
    var code: String? = nil          // hostUnreachable / authFailed / hostFingerprintMismatch / permissionDenied / commandFailed / …
    var online: OwnMachinePairing? = nil  // 中继配对好了：页面拿它做 claim 登录
    var reconnecting = false         // 和服务器的连接断了、正在重连；安装还在服务器上跑
}

/// 后台安装 `--poll` 的状态（最后一行）
enum BgStatus: Equatable {
    case running
    case exit(Int)
    case dead   // 进程没了也没写退出码
    case none   // 服务器上没有后台安装
}

/// 装完、配对好之后交给 App 的东西
struct OwnMachinePairing: Equatable {
    let hostId: String
    let corePub: String
    let relayURL: String
    let claim: String
    var entryURL: String { relayURL + "/h/" + hostId }
}

/// 远端执行 / 上传（默认走 SSHConnection.swift；测试换成假的）
protocol OwnMachineRemote: Sendable {
    func exec(_ conn: SSHConnection, command: String, stdinLines: [String],
              onOutput: @escaping @Sendable (String) -> Void, onError: @escaping @Sendable (String) -> Void) async throws -> Int
    func upload(_ conn: SSHConnection, data: Data, remotePath: String) async throws
}

struct SystemOwnMachineRemote: OwnMachineRemote {
    func exec(_ conn: SSHConnection, command: String, stdinLines: [String],
              onOutput: @escaping @Sendable (String) -> Void, onError: @escaping @Sendable (String) -> Void) async throws -> Int {
        try await sshExec(conn, command: command, stdinLines: stdinLines, onOutput: onOutput, onError: onError)
    }
    func upload(_ conn: SSHConnection, data: Data, remotePath: String) async throws {
        try await sshUpload(conn, data: data, remotePath: remotePath)
    }
}

/// 中继配对端点（relay/worker.js：/join /wait）
protocol OwnMachineRelay: Sendable {
    var baseURL: String { get }
    func join() async throws -> String
    /// 一次长轮询（中继最多挂 25 s）
    func wait(code: String) async throws -> RelayWait
}

enum RelayWait: Equatable {
    case pending
    case ready(hostId: String, corePub: String)
    case expired
    case notFound
}

/// 发 HTTP 的那一下，测试换成假的
typealias OwnMachineHTTP = @Sendable (URLRequest) async throws -> (Data, Int)

struct HTTPOwnMachineRelay: OwnMachineRelay {
    /// /join 的登记口令（familiar.env 的 PAM_RELAY_JOIN_TOKEN，仓库里没有默认值；来源见 Endpoints.swift）
    static var platformToken: String { Endpoints.joinToken }
    /// 中继地址：familiar.env 的 PAM_RELAY_URL，没写 = 官方默认（Endpoints.swift）
    static var defaultBase: String { Endpoints.relay }

    var baseURL: String = Self.defaultBase
    var http: OwnMachineHTTP = { req in
        let (d, r) = try await URLSession.shared.data(for: req)
        return (d, (r as? HTTPURLResponse)?.statusCode ?? 0)
    }

    func join() async throws -> String {
        guard let u = URL(string: baseURL + "/join") else { throw InstallFailure.relay(L("Familiar 通道的地址不对")) }
        var req = URLRequest(url: u, timeoutInterval: 15)
        req.httpMethod = "POST"
        req.setValue(Self.platformToken, forHTTPHeaderField: "X-Platform-Token")
        let (d, status) = try await http(req)
        guard status == 200, let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
              let code = o["code"] as? String, OwnMachineInstaller.validCode(code) else {
            throw InstallFailure.relay(status == 429 ? L("申请加入码太频繁，过一分钟再试") : L("申请加入码失败（%d）", status))
        }
        return code
    }

    func wait(code: String) async throws -> RelayWait {
        var c = URLComponents(string: baseURL + "/wait")
        c?.queryItems = [URLQueryItem(name: "code", value: code)]
        guard let u = c?.url else { throw InstallFailure.relay(L("Familiar 通道的地址不对")) }
        let (d, status) = try await http(URLRequest(url: u, timeoutInterval: 40))
        let o = (try? JSONSerialization.jsonObject(with: d) as? [String: Any]) ?? [:]
        switch o["status"] as? String {
        case "ready":
            guard let h = o["host_id"] as? String, !h.isEmpty else { throw InstallFailure.relay(L("Familiar 通道没认出这台机器，重新开始安装")) }
            return .ready(hostId: h, corePub: o["core_pub"] as? String ?? "")
        case "expired": return .expired
        case "not_found": return .notFound
        case "pending": return .pending
        default: throw InstallFailure.relay(L("等待机器上线失败（%d）", status))
        }
    }
}


enum InstallFailure: Error, Equatable {
    case busy
    case badInput(String)
    case relay(String)
    case script(String)
    case timeout
    case engine(String)
}

/// App 那一侧：把进度推给页面
protocol OwnMachineHost: AnyObject, Sendable {
    func ownMachine(_ p: OwnMachineProgress) async
}

actor OwnMachineInstaller {
    static let remotePath = "/tmp/pam_install.sh"
    /// 页面上固定的 6 步（web lib/ownMachine.ts INSTALL_STEPS），下标 0…5 = step
    static let steps = [L("连接服务器"), L("检查系统"), L("下载 Familiar"), L("安装并启动"), L("连上 Familiar 通道"), L("检测模型引擎")]
    /// 装完 ssh 连接留多久（给「启动引擎」）
    static let keepConnNs: UInt64 = 30 * 60 * 1_000_000_000

    private let remote: OwnMachineRemote
    private let relay: OwnMachineRelay
    private let script: @Sendable () async throws -> Data
    private let engineScript: @Sendable () async throws -> Data   // install_engine.sh
    private let claimGen: @Sendable () throws -> String
    private let waitDeadline: TimeInterval
    private let retryDelayNs: UInt64
    private let enginePollNs: UInt64
    private let engineDeadline: TimeInterval
    private let pollNs: UInt64
    private let reconnectDeadline: TimeInterval
    private weak var host: OwnMachineHost?

    /// 正在服务器上跑的那一次安装（只在内存）：重试时同一台沿用接入码和 claim
    struct InFlight: Equatable { let target: String; let code: String; let claim: String; let at: Date }
    private(set) var inFlight: InFlight?
    /// 比中继接入码的有效期（30 分钟）短一点
    static let inFlightTTL: TimeInterval = 25 * 60
    /// 正在跑的 install_engine.sh（取消用）
    private var engineTask: Task<Int, Error>?
    private var engineCancelled = false

    private var running = false
    private var step = 0
    private var coreStarted = false  // 脚本 start 步 done（它在这一步里等过 18820 的 health）
    private var scriptError: String?  // STEP:fail 带的说明
    private(set) var detectResult: String?
    private(set) var last: OwnMachineProgress?
    /// 这次装好的机器（finish 前一直带在第 5 步的进度里，页面重载后 ownmachine.status 还能拿到 claim）
    private var paired: OwnMachinePairing?
    /// 装完留着的连接（启动引擎用）；finish / 超时 / 下次安装时清掉
    private var conn: SSHConnection?
    private var releaseTask: Task<Void, Never>?

    init(host: OwnMachineHost?,
         remote: OwnMachineRemote = SystemOwnMachineRemote(),
         relay: OwnMachineRelay = HTTPOwnMachineRelay(),
         script: @escaping @Sendable () async throws -> Data = OwnMachineInstaller.bundledScript,
         engineScript: @escaping @Sendable () async throws -> Data = OwnMachineInstaller.bundledEngineScript,
         claimGen: @escaping @Sendable () throws -> String = OwnMachineInstaller.makeClaim,
         waitDeadline: TimeInterval = 600,
         retryDelayNs: UInt64 = 2_000_000_000,
         enginePollNs: UInt64 = 3_000_000_000,
         engineDeadline: TimeInterval = 170,
         pollNs: UInt64 = 3_000_000_000,
         reconnectDeadline: TimeInterval = 600) {
        self.host = host
        self.remote = remote
        self.relay = relay
        self.script = script
        self.engineScript = engineScript
        self.claimGen = claimGen
        self.waitDeadline = waitDeadline
        self.retryDelayNs = retryDelayNs
        self.enginePollNs = enginePollNs
        self.engineDeadline = engineDeadline
        self.pollNs = pollNs
        self.reconnectDeadline = reconnectDeadline
    }

    var isRunning: Bool { running }
    var hasConnection: Bool { conn != nil }

    // MARK: 公开入口

    /// 页面 ownmachine.start：跑完整个流程。出错时在当前步推 error + code 并抛出；同时只允许一次安装。
    /// port / user 是 nil = 用户没写（交给 ssh 的配置和默认值）；password 为空 = 只用这台 Mac 的密钥登录
    @discardableResult
    func start(host h: String, port: Int?, user: String?, password: String) async throws -> OwnMachinePairing {
        guard !running else { await fail(InstallFailure.busy); throw InstallFailure.busy }
        running = true; step = 0; coreStarted = false; scriptError = nil; detectResult = nil; last = nil; paired = nil
        release()
        defer { running = false }
        do {
            return try await run(h, port, user, password)
        } catch {
            // 只有连不上时留着这次的接入码：安装多半还在服务器上跑，重试直接接上
            if !Self.connectionLost(error) { inFlight = nil }
            await fail(error)
            throw error
        }
    }

    /// 启动引擎：按 DetectEngine.key 在检测结果里找 start_cmd，ssh 后台跑，再在那台机器上探 <base_url>/models 到 200。
    /// 返回探到的模型 id（可能为空）。不改 detectResult，状态由调用方（OwnMachineModel）自己维护；多个引擎可以同时起。
    func startEngine(key: String) async throws -> [String] {
        guard !running else { throw InstallFailure.busy }
        do {
            return try await bootEngine(key)
        } catch {
            await fail(error)
            throw error
        }
    }

    // MARK: 装引擎（有 GPU 没引擎，proto/CONTRACT.md「装推理引擎」）

    static let engineRemotePath = "/tmp/pam_install_engine.sh"
    /// install_engine.sh 默认端口；引擎只监听那台机器的 127.0.0.1
    static let enginePort = 18099
    static var engineBaseURL: String { "http://127.0.0.1:\(enginePort)/v1" }

    /// `install_engine.sh --plan`：能不能装、装哪个模型、预计下载量和时间；不改那台机器
    func enginePlan() async throws -> EnginePlan {
        guard !running else { throw InstallFailure.busy }
        guard let c = conn else { throw InstallFailure.engine(L("和服务器的连接已经断开，重新添加这台服务器再试")) }
        try await remote.upload(c, data: try await engineScript(), remotePath: Self.engineRemotePath)
        let out = Locked2<[String]>([])
        _ = try await remote.exec(c, command: "bash \(Self.engineRemotePath) --plan", stdinLines: [],
                                  onOutput: { s in out.mutate { $0.append(s) } }, onError: { _ in })
        guard let p = EnginePlan.parse(out.value) else { throw InstallFailure.engine(L("装引擎脚本没给出计划（输出看不懂）")) }
        return p
    }

    /// `install_engine.sh --yes`：真装（用户点了按钮才调）。输出逐行交给 onLine；成功后探 /v1/models 返回模型 id
    func installEngine(onLine: @escaping @Sendable (String) -> Void) async throws -> [String] {
        guard !running else { throw InstallFailure.busy }
        guard let c = conn else { throw InstallFailure.engine(L("和服务器的连接已经断开，重新添加这台服务器再试")) }
        scheduleRelease()  // 下载要十几分钟，连接从现在起再留一轮
        try await remote.upload(c, data: try await engineScript(), remotePath: Self.engineRemotePath)
        let failMsg = Locked2<String?>(nil)
        let tail = TailBuffer()
        engineCancelled = false
        let t = Task { [remote] in
            try await remote.exec(c, command: Self.engineInstallCommand, stdinLines: [],
                                  onOutput: { s in
                                      if let m = Self.stepFailure(s) { failMsg.mutate { $0 = m } }
                                      onLine(s)
                                  },
                                  onError: { s in tail.add(s); onLine(s) })
        }
        engineTask = t
        defer { engineTask = nil }
        do { _ = try await t.value }
        catch {
            if engineCancelled { throw InstallFailure.engine(Self.engineCancelledText) }
            if case SSHError.commandFailed(let n) = error { throw InstallFailure.engine(failMsg.value ?? tail.last ?? L("装引擎脚本失败（退出码 %d）", n)) }
            throw error
        }
        if engineCancelled { throw InstallFailure.engine(Self.engineCancelledText) }
        let out = Locked2<[String]>([])
        _ = try? await remote.exec(c, command: Self.modelsProbeCommand(Self.engineBaseURL), stdinLines: [],
                                   onOutput: { s in out.mutate { $0.append(s) } }, onError: { _ in })
        guard let models = Self.parseProbe(out.value) else { throw InstallFailure.engine(L("脚本说装好了，但 %@/models 还没响应，稍等再重新检测", Self.engineBaseURL)) }
        return models
    }

    /// 取消装引擎：停掉这边的 ssh，再到那台机器上按记下的进程组停掉脚本和它起的下载（同 Core engines.cancel 的说法）
    func cancelEngineInstall() async {
        guard let t = engineTask else { return }
        engineCancelled = true
        t.cancel()
        if let c = conn { _ = try? await remote.exec(c, command: Self.engineCancelCommand, stdinLines: [], onOutput: { _ in }, onError: { _ in }) }
    }

    static var engineCancelledText: String { L("已取消安装。已经下好的部分留着，点重试会接着下") }
    static let enginePidPath = "/tmp/pam_install_engine.pid"
    /// sshd 给每条命令起新会话，这个 shell 就是进程组长；记下 pid 再 exec 成脚本，取消时按组停（脚本起的下载一起停）
    static var engineInstallCommand: String { "echo $$ > \(enginePidPath); exec bash \(engineRemotePath) --yes" }
    static var engineCancelCommand: String {
        #"p=$(cat "# + enginePidPath + #" 2>/dev/null); if [ -n "$p" ]; then kill -TERM -- "-$p" 2>/dev/null || kill -TERM "$p" 2>/dev/null; sleep 5; kill -KILL -- "-$p" 2>/dev/null; rm -f "# + enginePidPath + #"; fi; true"#
    }

    /// `STEP:fail:<id>:<说明>` → 说明；不是失败行或没说明返回 nil
    static func stepFailure(_ line: String) -> String? {
        guard line.hasPrefix("STEP:fail:") else { return nil }
        let rest = line.dropFirst("STEP:fail:".count)
        guard let i = rest.firstIndex(of: ":") else { return nil }
        let m = rest[rest.index(after: i)...].trimmingCharacters(in: .whitespaces)
        return m.isEmpty ? nil : m
    }

    /// App 包里的 install_engine.sh（build_app.sh 拷进 Resources）；开发时可用 PAM_INSTALL_ENGINE_SCRIPT 指到仓库里的脚本
    @Sendable static func bundledEngineScript() async throws -> Data {
        if let u = Bundle.main.url(forResource: "install_engine", withExtension: "sh"), let d = try? Data(contentsOf: u) { return d }
        if let p = ProcessInfo.processInfo.environment["PAM_INSTALL_ENGINE_SCRIPT"], let d = FileManager.default.contents(atPath: p) { return d }
        throw InstallFailure.engine(L("找不到装引擎脚本（install_engine.sh 没打进 App）"))
    }

    /// 用户走完流程：ssh 连接不再要了，留着的 claim 也清掉
    func finish() {
        release()
        paired = nil
        if last?.online != nil { last?.online = nil }
    }

    // MARK: 安装

    private func run(_ h: String, _ port: Int?, _ user: String?, _ password: String) async throws -> OwnMachinePairing {
        guard !ControlCharGuard.hasCRorLFOrNul(h) else { throw InstallFailure.badInput(L("服务器地址或端口不对")) }
        if let rawUser = user { guard !ControlCharGuard.hasCRorLFOrNul(rawUser) else { throw InstallFailure.badInput(L("用户名不对")) } }
        let hostName = h.trimmingCharacters(in: .whitespaces), userName = user?.trimmingCharacters(in: .whitespaces)
        guard !hostName.isEmpty, !hostName.hasPrefix("-"), port.map({ (1...65535).contains($0) }) ?? true else { throw InstallFailure.badInput(L("服务器地址或端口不对")) }
        if let u = userName { guard !u.isEmpty, !u.hasPrefix("-") else { throw InstallFailure.badInput(L("用户名不对")) } }
        guard !ControlCharGuard.hasCRorLFOrNul(password) else { throw InstallFailure.badInput(L("密码里不能有换行")) }
        let c = SSHConnection(host: hostName, port: port, user: userName, password: password)

        // 0. 连接服务器：试连（密钥不通又没填密码 / 密码错 / 不通 / 指纹变了在这里就报）、claim、接入码、上传脚本，都好了推 done
        await push(0)
        _ = try await remote.exec(c, command: "true", stdinLines: [], onOutput: { _ in }, onError: { _ in })
        let target = "\(userName ?? "")@\(hostName):\(port.map(String.init) ?? "")"
        let reuse = inFlight.flatMap { $0.target == target && Date().timeIntervalSince($0.at) < Self.inFlightTTL ? $0 : nil }
        let claim: String, code: String
        if let r = reuse { claim = r.claim; code = r.code } else { claim = try claimGen(); code = try await relay.join() }
        guard Self.validCode(code) else { throw InstallFailure.relay(L("加入码格式不对")) }
        try await remote.upload(c, data: try await script(), remotePath: Self.remotePath)
        inFlight = InFlight(target: target, code: code, claim: claim, at: reuse?.at ?? Date())
        await push(0, state: "done")

        // 1–4：交给服务器后台跑，轮询新输出逐行交给 InstallProgressParser；最后几行普通输出留着报错用
        let tail = TailBuffer()
        let secrets = Self.secretLines(user: userName, password: password, claim: claim)
        let started: [String]
        do {
            started = try await reconnecting { [remote] in
                let out = Locked2<[String]>([])
                do {
                    _ = try await remote.exec(c, command: Self.installCommand(code: code), stdinLines: secrets,
                                              onOutput: { s in out.mutate { $0.append(s) } }, onError: { tail.add($0) })
                } catch SSHError.commandFailed(let n) where n != 255 {
                    let why = out.value.last(where: { $0.hasPrefix("BG:fail:") }).map { String($0.dropFirst("BG:fail:".count)) }
                    throw ScriptFailed(exit: n, detail: why ?? tail.last)
                }
                return out.value
            }
        }
        guard started.contains(where: { $0.hasPrefix("BG:started") || $0 == "BG:attached" }) else {
            throw InstallFailure.script(L("没能在服务器上把安装放到后台跑，点重试"))
        }
        let parser = InstallProgressParser()
        var seen = 0
        let pollStart = Date()
        poll: while true {
            if Date().timeIntervalSince(pollStart) > Self.pollDeadline {
                throw InstallFailure.script(L("服务器上的安装停了（进程没了，也没留下结果，可能是服务器重启过）。点重试会接着装，已经装好的部分不会重装"))
            }
            let out = try await reconnecting { [remote] in
                let o = Locked2<[String]>([])
                _ = try await remote.exec(c, command: Self.pollCommand(seen: seen), stdinLines: [],
                                          onOutput: { s in o.mutate { $0.append(s) } }, onError: { _ in })
                return o.value
            }
            let (lines, status, next) = Self.parsePoll(out)
            for l in lines {
                tail.add(l)
                for e in parser.feed(line: l) { await handle(e) }
            }
            seen = next ?? (seen + lines.count)  // 新脚本给起点，不自己数行
            switch status {
            case .exit(0): break poll
            case .exit(let n): throw ScriptFailed(exit: n, detail: scriptError ?? tail.last)
            case .running: try await Task.sleep(nanoseconds: pollNs)
            case .dead, .none: throw InstallFailure.script(L("服务器上的安装停了（进程没了，也没留下结果，可能是服务器重启过）。点重试会接着装，已经装好的部分不会重装"))
            }
        }

        // 4（续）：在那台机器上确认 Core 起来了（127.0.0.1:18820），再等它在中继注册
        if step < 4 { await push(4) }
        if !coreStarted { try await waitCoreHealthy(c) }
        let (hostId, corePub) = try await waitReady(code)
        // 中继回的 host_id 必须由 core_pub 推出来（RelayPairing.swift），否则可能是别人的机器
        guard RelayPairing.verifyHostId(hostId, corePub: corePub) else { throw HostIdMismatch() }
        let pairing = OwnMachinePairing(hostId: hostId, corePub: corePub, relayURL: relay.baseURL, claim: claim)
        paired = pairing

        // 5. 检测模型引擎：health 和 DETECT_RESULT 都到了才算完成，带 detectResult 和 online 推 done
        guard let d = detectResult else { throw InstallFailure.script(L("安装脚本没给出模型引擎检测结果")) }
        inFlight = nil
        conn = c
        scheduleRelease()
        await push(5, state: "done", detect: d, online: pairing)
        return pairing
    }

    /// parser 事件 → 进度：只往前走（合并步骤会重复推 running）；fail 的说明留着，脚本退出后报错用
    private func handle(_ e: InstallEvent) async {
        switch e {
        case .step(let i, let st):
            guard (1...4).contains(i) else { return }
            switch st {
            case .running: if i > step { await push(i) }
            case .done:
                if i == 4 { coreStarted = true }
                if i >= step { await push(i, state: "done") }
            case .error(let m):
                step = max(step, i)
                if !m.isEmpty { scriptError = m }
            }
        case .detect(let d):
            detectResult = String(data: d, encoding: .utf8)
        case .log:
            break
        }
    }

    /// 在服务器上跑一段；连接断了（connectionLost）就隔 pollNs 再试，推 reconnecting，reconnectDeadline 内连不回来报 hostUnreachable。
    /// 密码错、指纹变了照常抛（每次 exec 都是新的 ssh 进程，重试就是重连）
    private func reconnecting<T>(_ body: () async throws -> T) async throws -> T {
        var lostAt: Date?
        while true {
            do {
                let r = try await body()
                if lostAt != nil { await push(step) }
                return r
            } catch let e where Self.connectionLost(e) {
                let t = lostAt ?? Date()
                if Date().timeIntervalSince(t) >= reconnectDeadline { throw SSHError.hostUnreachable }
                if lostAt == nil { await push(step, reconnecting: true) }
                lostAt = t
                try await Task.sleep(nanoseconds: pollNs)
            }
        }
    }

    /// ssh 本身断了 / 连不上（ssh 自己的错误退出码是 255）
    static func connectionLost(_ e: Error) -> Bool {
        switch e {
        case SSHError.hostUnreachable, SSHError.commandFailed(255): return true
        default: return false
        }
    }

    private func waitReady(_ code: String) async throws -> (String, String) {
        let end = Date().addingTimeInterval(waitDeadline)
        while Date() < end {
            try Task.checkCancellation()
            let r: RelayWait
            do { r = try await relay.wait(code: code) }
            catch is CancellationError { throw CancellationError() }
            catch { try await Task.sleep(nanoseconds: retryDelayNs); continue }  // 网络抖一下：接着等
            switch r {
            case .ready(let h, let p): return (h, p)
            case .pending: continue
            case .expired: throw InstallFailure.relay(L("加入码过期了，重新开始安装"))
            case .notFound: throw InstallFailure.relay(L("这个加入码查不到了，重新开始安装"))
            }
        }
        throw InstallFailure.timeout
    }

    /// 脚本自己有 health 步，这里再从外面确认一次：最多 healthTries 次，每次间隔 enginePollNs
    private func waitCoreHealthy(_ c: SSHConnection) async throws {
        var port = Self.corePort
        for i in 0..<Self.healthTries {
            let out = Locked2<[String]>([]), err = Locked2<[String]>([])
            _ = try? await remote.exec(c, command: Self.coreHealthCommand, stdinLines: [],
                                       onOutput: { s in out.mutate { $0.append(s) } }, onError: { s in err.mutate { $0.append(s) } })
            if Self.parseProbe(out.value) != nil { return }
            port = Self.probedPort(err.value) ?? port
            if i < Self.healthTries - 1 { try await Task.sleep(nanoseconds: enginePollNs) }
        }
        throw InstallFailure.script(L("装完了，但服务器上的 Familiar 没起来（127.0.0.1:%d 不通）：到服务器上看 ~/.pam-own 里的日志", port))
    }

    // MARK: 启动引擎

    private func bootEngine(_ key: String) async throws -> [String] {
        guard let c = conn else { throw InstallFailure.engine(L("和服务器的连接已经断开，重新添加这台服务器再启动")) }
        guard let d = detectResult, let obj = try? JSONSerialization.jsonObject(with: Data(d.utf8)) as? [String: Any],
              let engines = obj["engines"] as? [[String: Any]],
              let e = engines.first(where: { Self.engineKey($0) == key }) else {
            throw InstallFailure.engine(L("检测结果里没有这个引擎"))
        }
        guard let cmd = e["start_cmd"] as? String, !cmd.trimmingCharacters(in: .whitespaces).isEmpty else {
            throw InstallFailure.engine(L("这个引擎没有启动命令，请到服务器上手动启动"))
        }
        let baseURL = e["base_url"] as? String ?? ""
        guard let url = URL(string: baseURL), ["http", "https"].contains(url.scheme ?? ""), url.host != nil else {
            throw InstallFailure.engine(L("这个引擎没有可检查的地址，启动后没法确认它起来了"))
        }

        _ = try await remote.exec(c, command: Self.engineStartCommand(cmd), stdinLines: [], onOutput: { _ in }, onError: { _ in })

        let end = Date().addingTimeInterval(engineDeadline)
        while Date() < end {
            try Task.checkCancellation()
            let out = Locked2<[String]>([])
            _ = try? await remote.exec(c, command: Self.modelsProbeCommand(baseURL), stdinLines: [],
                                       onOutput: { s in out.mutate { $0.append(s) } }, onError: { _ in })
            if let models = Self.parseProbe(out.value) { return models }
            try await Task.sleep(nanoseconds: enginePollNs)
        }
        throw InstallFailure.engine(L("引擎启动后一直没响应，到服务器上看看它的日志"))
    }

    /// 同 DetectEngine.key：有地址用地址，没有用启动命令，再没有用 kind
    static func engineKey(_ e: [String: Any]) -> String {
        let b = e["base_url"] as? String ?? ""
        return b.isEmpty ? (e["start_cmd"] as? String ?? e["kind"] as? String ?? "") : b
    }

    // MARK: 进度

    private func push(_ n: Int, state: String = "running", detect: String? = nil, online: OwnMachinePairing? = nil, reconnecting: Bool = false) async {
        step = n
        let p = OwnMachineProgress(step: n, label: Self.steps[n], state: state, detectResult: detect, online: online, reconnecting: reconnecting)
        last = p
        await host?.ownMachine(p)
    }

    /// 出错：停在当前步推 error + code（不带 detectResult：页面已有的检测结果不被覆盖）
    private func fail(_ e: Error) async {
        let p = OwnMachineProgress(step: step, label: Self.steps[step], state: "error", error: Self.message(e), code: Self.code(e))
        last = p
        await host?.ownMachine(p)
    }

    private func scheduleRelease() {
        releaseTask?.cancel()
        let ns = Self.keepConnNs
        releaseTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: ns)
            guard !Task.isCancelled else { return }
            await self?.release()
        }
    }

    private func release() {
        releaseTask?.cancel(); releaseTask = nil
        conn = nil
    }

    // MARK: 工具

    struct ScriptFailed: Error, Equatable { let exit: Int; let detail: String? }
    struct HostIdMismatch: Error, Equatable {}

    static func validCode(_ s: String) -> Bool { s.range(of: "^J-[0-9a-f]{8}$", options: .regularExpression) != nil }

    /// 读不到配置时的网关端口（install_core.sh 的 auto 从这里起找第一个空闲的）
    static let corePort = 18820
    static let healthTries = 10
    /// 在那台机器上探 Core：端口从 ~/.pam-own/config.toml 的 [gateway] port 读（同 install_core.sh config_port），读不到用 corePort；
    /// 端口写到 stderr「port=N」（报错时说真实端口），输出格式同 modelsProbeCommand（最后一行状态码）
    static var coreHealthCommand: String {
        #"p=$(awk '/^\[gateway\]/{g=1;next} /^\[/{g=0} g&&/^port *=/{gsub(/[^0-9]/,"");print;exit}' ~/.pam-own/config.toml 2>/dev/null); p=${p:-"# + String(corePort) + #"}; echo "port=$p" >&2; curl -s --max-time 5 -w '\n%{http_code}' "http://127.0.0.1:$p/v1/health" || true"#
    }
    static func probedPort(_ err: [String]) -> Int? {
        err.lazy.compactMap { $0.hasPrefix("port=") ? Int($0.dropFirst(5)) : nil }.first
    }

    /// 接入码已校验；claim 和密码不在这里，经 --secrets-stdin 从 stdin 读
    /// --background：交给服务器后台跑，马上返回 BG:started / BG:attached
    static func installCommand(code: String) -> String { "bash \(remotePath) --join \(code) --secrets-stdin --background" }

    /// 后台安装把自己拷到 ~/.pam-own/install-run/（/tmp 被清掉也不影响）；看进度就跑那一份的 --poll（同 Android pollCommand）
    /// 先用 --poll2（状态行带下次起点）；接上的是不认它的旧脚本（参数错退出）时退回 --poll
    static func pollCommand(seen: Int) -> String {
        let n = String(max(seen, 0))
        return #"f=~/.pam-own/install-run/install_core.sh; if [ -f "$f" ]; then bash "$f" --poll2 "# + n + #" 2>/dev/null || bash "$f" --poll "# + n + #"; else echo BG:none; fi"#
    }

    /// 后台安装最多等这么久（和脚本里最长一步对齐）：判活出错时也不会一直转圈（同 Android POLL_DEADLINE_MS）
    static let pollDeadline: TimeInterval = 60 * 60

    /// --poll2 / --poll 输出 → 新行 + 状态 + 下次起点（旧格式没有，调用方按行数加）；
    /// 没有状态行（输出被截断）当还在跑、这次的行不算（下次从同一处重取）
    static func parsePoll(_ out: [String]) -> ([String], BgStatus, Int?) {
        guard let i = out.lastIndex(where: { $0.hasPrefix("BG:") }) else { return ([], .running, nil) }
        let st = out[i].trimmingCharacters(in: .whitespaces)
        switch st {
        case "BG:dead": return (Array(out[..<i]), .dead, nil)
        case "BG:none": return (Array(out[..<i]), .none, nil)
        default: break
        }
        let parts = st.split(separator: ":", omittingEmptySubsequences: false).map(String.init)
        if parts.count >= 2, parts[1] == "running", parts.count <= 3 {
            return (Array(out[..<i]), .running, parts.count == 3 ? Int(parts[2]) : nil)
        }
        if parts.count >= 3, parts[1] == "exit", parts.count <= 4, let code = Int(parts[2]) {
            return (Array(out[..<i]), .exit(code), parts.count == 4 ? Int(parts[3]) : nil)
        }
        return ([], .running, nil)
    }

    /// stdin 两行：sudo 密码、claim。sudo 一行是空行 = 脚本只试免密 sudo：确定是 root（不用 sudo）或没填密码时给空行；
    /// user 没写（nil，ssh 按自己的配置登录）拿不准是不是 root，按非 root 给密码——脚本自己看 id -u，是 root 就不用它
    static func secretLines(user: String?, password: String, claim: String) -> [String] {
        [user == "root" ? "" : password, claim]
    }

    static func shellQuote(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }

    /// start_cmd 后台跑（引擎多半是常驻进程），日志进 /tmp/pam_engine.log
    static func engineStartCommand(_ cmd: String) -> String {
        "nohup sh -c \(shellQuote(cmd)) >>/tmp/pam_engine.log 2>&1 </dev/null &"
    }

    /// 在那台机器上探 <base_url>/models：最后一行是 HTTP 状态码，前面是响应体
    static func modelsProbeCommand(_ baseURL: String) -> String {
        let u = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/models"
        return "curl -s --max-time 5 -w '\\n%{http_code}' \(shellQuote(u)) || true"
    }

    /// 探测输出：200 → 模型 id 列表（OpenAI 格式 data[].id，解不开就空）；其他 → nil
    static func parseProbe(_ lines: [String]) -> [String]? {
        let ls = lines.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        guard ls.last == "200" else { return nil }
        let body = ls.dropLast().joined(separator: "\n")
        let o = (try? JSONSerialization.jsonObject(with: Data(body.utf8))) as? [String: Any]
        return (o?["data"] as? [[String: Any]])?.compactMap { $0["id"] as? String } ?? []
    }

    /// 32 字节随机数，base64url 无填充（43 字符）
    @Sendable static func makeClaim() throws -> String {
        var b = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, b.count, &b) == errSecSuccess else { throw InstallFailure.badInput(L("生成随机数失败")) }
        return Data(b).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }

    /// App 包里的 install_core.sh（build_app.sh 从 core/scripts 拷进 Resources）；没有就从站点的 /install 下载（站点地址见 Endpoints.swift）
    @Sendable static func bundledScript() async throws -> Data {
        if let u = Bundle.main.url(forResource: "install_core", withExtension: "sh"), let d = try? Data(contentsOf: u) { return d }
        let s = Endpoints.siteURL("/install")
        guard let u = URL(string: s), u.scheme == "https" else { throw InstallFailure.script(L("找不到安装脚本")) }
        let (d, r) = try await URLSession.shared.data(from: u)
        guard (r as? HTTPURLResponse)?.statusCode == 200, d.starts(with: Data("#!".utf8)) else { throw InstallFailure.script(L("下载安装脚本失败")) }
        return d
    }

    /// 错误码（OwnMachineError.code）：hostUnreachable / authFailed / needPassword / hostFingerprintMismatch（ssh 指纹变了）/ hostIdMismatch（中继报的身份对不上）/ permissionDenied / commandFailed /
    /// engineStartFailed / pairingExpired；另有表单校验 badInput、重复点 busy
    static func code(_ e: Error) -> String {
        switch e {
        case SSHError.hostUnreachable: return "hostUnreachable"
        case SSHError.authFailed: return "authFailed"
        case SSHError.needPassword: return "needPassword"
        case SSHError.hostFingerprintMismatch: return "hostFingerprintMismatch"
        case is HostIdMismatch: return "hostIdMismatch"
        case SSHError.permissionDenied: return "permissionDenied"
        case SSHError.commandFailed, is ScriptFailed, InstallFailure.script: return "commandFailed"
        case InstallFailure.relay, InstallFailure.timeout: return "relayFailed"  // 照实显示 message（接入码过期 / 找不到 / 太频繁 / 一直没上线），不统一说成过期
        case InstallFailure.engine: return "engineStartFailed"
        case InstallFailure.busy: return "busy"
        case InstallFailure.badInput: return "badInput"
        default: return "commandFailed"
        }
    }

    /// 错误翻成给用户看的中文
    static func message(_ e: Error) -> String {
        switch e {
        case SSHError.hostUnreachable: return L("连不上服务器：检查地址、端口，以及这台 Mac 能不能访问它")
        case SSHError.authFailed: return L("用户名或密码不对")
        case SSHError.needPassword: return L("这台 Mac 没有能登录它的密钥，请填密码")
        case SSHError.hostFingerprintMismatch: return L("服务器的身份指纹和上次不一样：可能重装过系统，也可能有人在中间冒充。确认是你自己的机器再继续")
        case SSHError.permissionDenied: return L("sudo 没通过：密码不对，或这个用户没有 sudo 权限")
        case SSHError.commandFailed(let c): return L("服务器上的命令失败了（退出码 %d）", c)
        case let f as ScriptFailed:
            return f.detail.map { L("安装脚本失败（退出码 %d）：%@", f.exit, $0) } ?? L("安装脚本失败（退出码 %d）", f.exit)
        case is HostIdMismatch: return L("连上来的机器和刚装的那台对不上，可能不是你的机器。重新开始安装")
        case InstallFailure.busy: return L("已经在进行了，等这次完成再试")
        case InstallFailure.badInput(let m), InstallFailure.relay(let m), InstallFailure.script(let m), InstallFailure.engine(let m): return m
        case InstallFailure.timeout: return L("机器装好了，但一直没连上 Familiar 通道：看看服务器能不能访问外网")
        case is CancellationError: return L("已取消")
        default: return L("安装失败：%@", e.localizedDescription)
        }
    }
}

/// 留最后几行 stderr（报错带上），多线程回调安全
final class TailBuffer: @unchecked Sendable {
    private let lock = NSLock()
    private var lines: [String] = []
    func add(_ s: String) {
        let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, !t.hasPrefix("STEP:"), !t.hasPrefix("DETECT_RESULT:") else { return }  // 进度行不算报错
        lock.lock(); lines.append(String(t.prefix(300))); if lines.count > 5 { lines.removeFirst() }; lock.unlock()
    }
    var last: String? { lock.lock(); defer { lock.unlock() }; return lines.last }
}

/// 回调里攒输出用的小锁
final class Locked2<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var v: T
    init(_ v: T) { self.v = v }
    func mutate(_ f: (inout T) -> Void) { lock.lock(); f(&v); lock.unlock() }
    var value: T { lock.lock(); defer { lock.unlock() }; return v }
}
