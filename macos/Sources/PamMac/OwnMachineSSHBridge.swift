// OwnMachine 的 React 桥：原生只保留 SSH / 安装 / 引擎服务（OwnMachineInstaller.swift）和非 UI 协调层（OwnMachineModel.swift），
// 所有界面（表单 / 6 步安装进度 / 引擎 / 就绪）由 React 的 OwnMachine.tsx + OwnMachineSsh.tsx 画。
// 消息：ownmachine.ssh.*（proto/shell_transport.json / web lib/ownMachineSsh.ts）。
// 进度推送：emit(["type": "ownmachine.ssh.event", phase, step, total, label, state, code?, error?, detect?, online?, reconnecting?])
//          → window.pamNative.onOwnMachine(event)。
import Darwin
import Foundation

/// 「服务器」一格的解析（原 FirstRunView 的纯逻辑，含 ~/.ssh/config 别名与 IPv6 字面量）。
/// 桥收到 host/port/user 分开的参数时也先归一化：host 支持 `ssh user@host -p 2222`、`user@host:2222`、`host`、`[v6]:2222`。
struct OwnMachineTarget: Equatable {
    let host: String
    let port: Int?
    let user: String?

    static var defaultUser: String { "root" }

    static func parsePort(_ text: String) -> Int? {
        guard let p = Int(text), (1...65535).contains(p) else { return nil }
        return p
    }

    static func parse(_ text: String) -> OwnMachineTarget? {
        guard !ControlCharGuard.hasCRorLFOrNul(text) else { return nil }
        var words = text.split(whereSeparator: \.isWhitespace).map(String.init)
        if words.first == "ssh" { words.removeFirst() }
        var port: Int?, dest: String?
        var i = 0
        while i < words.count {
            let w = words[i]
            if w == "-p" {
                guard i + 1 < words.count, let p = parsePort(words[i + 1]) else { return nil }
                port = p; i += 2
            } else if w.hasPrefix("-p") {
                guard let p = parsePort(String(w.dropFirst(2))) else { return nil }
                port = p; i += 1
            } else {
                guard !w.hasPrefix("-"), dest == nil else { return nil }
                dest = w; i += 1
            }
        }
        guard var host = dest else { return nil }
        var user: String?
        if let at = host.lastIndex(of: "@") {
            let u = String(host[..<at])
            guard u.range(of: #"^[A-Za-z0-9_.][A-Za-z0-9_.+$-]*$"#, options: .regularExpression) != nil else { return nil }
            user = u
            host = String(host[host.index(after: at)...])
        }
        var tail: String?
        if host.hasPrefix("["), let close = host.firstIndex(of: "]") {
            let rest = host[host.index(after: close)...]
            guard rest.isEmpty || rest.hasPrefix(":") else { return nil }
            if !rest.isEmpty { tail = String(rest.dropFirst()) }
            host = String(host[host.index(after: host.startIndex)..<close])
        } else if host.filter({ $0 == ":" }).count == 1, let colon = host.firstIndex(of: ":") {
            tail = String(host[host.index(after: colon)...])
            host = String(host[..<colon])
        }
        if let tail {
            guard let p = parsePort(tail) else { return nil }
            if port == nil { port = p }
        }
        guard host.range(of: #"^[A-Za-z0-9_:][A-Za-z0-9_.:%-]*$"#, options: .regularExpression) != nil else { return nil }
        return OwnMachineTarget(host: host, port: port, user: user)
    }

    static func sshConfigHosts(_ config: String) -> [String] {
        config.split(whereSeparator: \.isNewline).flatMap { line -> [String] in
            let words = line.replacingOccurrences(of: "=", with: " ").split(whereSeparator: \.isWhitespace).map(String.init)
            guard words.first?.lowercased() == "host" else { return [] }
            return words.dropFirst().filter { $0 != "*" && !$0.hasPrefix("!") }
        }
    }

    static func isConfigured(_ host: String, in patterns: [String]) -> Bool {
        patterns.contains { fnmatch($0, host, FNM_CASEFOLD) == 0 }
    }

    static func userSSHHosts() -> [String] {
        sshConfigHosts((try? String(contentsOfFile: NSHomeDirectory() + "/.ssh/config", encoding: .utf8)) ?? "")
    }
}

@MainActor
final class OwnMachineSSHBridge {
    private let emit: ([String: Any]) -> Void
    private let model: OwnMachineModel

    init(emit: @escaping ([String: Any]) -> Void, deps: OwnMachineDeps = .live,
         makeInstaller: ((OwnMachineHost) -> OwnMachineInstaller)? = nil) {
        self.emit = emit
        self.model = OwnMachineModel(deps: deps, makeInstaller: makeInstaller)
        self.model.onEvent = { [weak self] _ in self?.emitSnapshot() }
    }

    // MARK: 公开方法（契约签名）

    func status() -> [String: Any] {
        var out = snapshot()
        out["ok"] = true
        return out
    }

    func start(host: String, port: Int?, user: String?, password: String) async -> [String: Any] {
        if model.phase == .installing && model.installInProgress { return error("busy", L("已经在进行了，等这次完成再试")) }
        guard !ControlCharGuard.hasCRorLFOrNul(host) else { return error("badInput", L("服务器地址或端口不对")) }
        if let rawUser = user { guard !ControlCharGuard.hasCRorLFOrNul(rawUser) else { return error("badInput", L("用户名不对")) } }
        guard !ControlCharGuard.hasCRorLFOrNul(password) else { return error("badInput", L("密码里不能有换行")) }
        let raw = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty, let parsed = OwnMachineTarget.parse(raw) else { return error("badInput", L("服务器地址或端口不对")) }
        let targetPort: Int? = port ?? parsed.port
        if let p = targetPort, !(1...65535).contains(p) { return error("badInput", L("服务器地址或端口不对")) }
        let configured = OwnMachineTarget.isConfigured(parsed.host, in: OwnMachineTarget.userSSHHosts())
        let targetUser: String? = user ?? parsed.user ?? (configured ? nil : OwnMachineTarget.defaultUser)
        model.start(host: parsed.host, port: targetPort, user: targetUser, password: password)
        return ["ok": true, "phase": phaseName(model.phase), "status": status()]
    }

    func cancel(scope: String) async -> [String: Any] {
        if scope == "engine" { model.cancelEngineInstall() } else { model.cancelInstall() }
        return ["ok": true, "status": status()]
    }

    func retry() async -> [String: Any] {
        guard model.canRetry else { return error("no_retry", L("现在没有可以重试的安装")) }
        model.retry()
        return ["ok": true, "status": status()]
    }

    func trustNewHostKey() async -> [String: Any] {
        guard model.error?.code == "hostFingerprintMismatch" else {
            return error("not_needed", L("服务器身份没有变化"))
        }
        model.trustNewHostKey()
        return ["ok": true, "status": status()]
    }

    func enginePlan() async -> [String: Any] {
        let plan = await model.requestEnginePlan()
        let planValue: Any = plan.map { planPayload($0) as Any } ?? NSNull()
        var out: [String: Any] = ["ok": plan != nil, "status": status()]
        out["plan"] = planValue
        if plan == nil {
            out["error"] = ["code": "engineStartFailed", "message": L("没能获取模型安装计划，请重试")]
        }
        return out
    }

    func installEngine() async -> [String: Any] {
        if case .running = model.engineInstall { return error("busy", L("已经在进行了，等这次完成再试")) }
        guard let plan = model.enginePlan, plan.ok else { return error("no_plan", L("这台机器现在不能安装推理引擎")) }
        model.installEngine()
        return ["ok": true, "status": status()]
    }

    func cancelEngineInstall() async -> [String: Any] {
        model.cancelEngineInstall()
        return ["ok": true, "status": status()]
    }

    func startEngine(key: String) async -> [String: Any] {
        guard model.engineStates[key] != nil else { return error("unknown_engine", L("检测结果里没有这个引擎")) }
        model.startEngine(key: key)
        return ["ok": true, "status": status()]
    }

    func skipEngine(key: String) async -> [String: Any] {
        guard model.engineStates[key] != nil else { return error("unknown_engine", L("检测结果里没有这个引擎")) }
        model.skipEngine(key: key)
        return ["ok": true, "status": status()]
    }

    func testModel(key: String, model: String) async -> [String: Any] {
        let r = await self.model.testModel(key: key, model: model)
        let checks: [[String: Any]] = r.checks.map { c in
            var o: [String: Any] = ["name": c.name, "ok": c.ok, "required": c.required]
            if c.skipped { o["state"] = "skipped" }
            if let ms = c.ms { o["ms"] = ms }
            if let d = c.detail { o["detail"] = d }
            return o
        }
        var result: [String: Any] = ["ok": r.ok, "checks": checks]
        if let e = r.summaryError { result["error"] = e }
        var out = snapshot()
        out["ok"] = true
        out["result"] = result
        out["passed"] = r.ok
        out["checks"] = checks
        if let e = r.error { out["error"] = e }
        return out
    }

    private func linkModel(_ body: [String: Any]) async -> [String: Any] {
        if body["skip"] as? Bool == true {
            guard model.phase == .engines else { return error("model_link_failed", L("当前版本不支持这个操作")) }
            model.continueWithoutModel()
        } else if body["base_url"] != nil {
            guard case .choose(let candidates) = model.modelLink,
                  let url = body["base_url"] as? String,
                  let candidate = candidates.first(where: { $0.baseURL == url && $0.model == (body["model"] as? String ?? "") })
            else { return error("model_link_failed", L("请重新查找推理引擎")) }
            model.adoptEngine(candidate)
        } else if model.phase == .engines {
            model.linkModel()
            guard model.modelLink.isLinking else { return error("model_link_failed", L("请先启动推理引擎")) }
        } else if model.phase == .ready, model.modelReady == nil {
            await model.refreshModels()
        } else if model.phase == .ready, model.modelReady == false {
            model.autoSetupModel()
        } else {
            return error("model_link_failed", L("还没连上这台机器"))
        }
        return ["ok": true, "status": status()]
    }

    func finish() async -> [String: Any] {
        model.finish()
        return ["ok": true, "status": status()]
    }

    func forgetPending() async -> [String: Any] {
        model.forgetPending()
        if model.phase == .installing, model.error != nil, !model.installInProgress { model.backToForm() }
        return ["ok": true, "status": status()]
    }

    /// WebView 分发入口（ownmachine.ssh.*）。
    func handle(_ body: [String: Any]) async -> [String: Any] {
        let type = body["type"] as? String ?? ""
        switch type {
        case "ownmachine.ssh.status":
            return status()
        case "ownmachine.ssh.start":
            guard let host = body["host"] as? String else { return error("badInput", L("服务器地址或端口不对")) }
            let port = (body["port"] as? NSNumber)?.intValue
            let rawUser = body["user"] as? String
            let user: String? = (rawUser?.isEmpty ?? true) ? nil : rawUser
            let password = body["password"] as? String ?? ""
            return await start(host: host, port: port, user: user, password: password)
        case "ownmachine.ssh.cancel":
            return await cancel(scope: body["scope"] as? String ?? "install")
        case "ownmachine.ssh.retry":
            return await retry()
        case "ownmachine.ssh.trust_host_key":
            return await trustNewHostKey()
        case "ownmachine.ssh.engine_plan":
            return await enginePlan()
        case "ownmachine.ssh.engine_install":
            return await installEngine()
        case "ownmachine.ssh.engine_cancel":
            return await cancelEngineInstall()
        case "ownmachine.ssh.engine_start":
            guard let key = body["key"] as? String else { return error("badInput", L("请选择推理引擎")) }
            return await startEngine(key: key)
        case "ownmachine.ssh.engine_skip":
            guard let key = body["key"] as? String else { return error("badInput", L("请选择推理引擎")) }
            return await skipEngine(key: key)
        case "ownmachine.ssh.model_link":
            return await linkModel(body)
        case "ownmachine.ssh.model_test":
            guard let key = body["key"] as? String, let modelName = body["model"] as? String else {
                return error("badInput", L("缺少引擎地址或模型名"))
            }
            return await testModel(key: key, model: modelName)
        case "ownmachine.ssh.finish":
            return await finish()
        case "ownmachine.ssh.forget_pending":
            return await forgetPending()
        default:
            return error("unsupported", L("当前版本不支持这个操作"))
        }
    }

    // MARK: 快照与推送

    private func error(_ code: String, _ message: String) -> [String: Any] {
        ["ok": false, "error": ["code": code, "message": message], "status": status()]
    }

    private func emitSnapshot() {
        emit(eventPayload())
    }

    /// native → page 契约（proto/shell_transport.json）：{type:"ownmachine", event:"ownmachine.ssh.event", payload}
    /// payload 用蓝图/契约的 snake_case 状态形状；WebView 会把 payload 摊平后交给 onOwnMachine。
    private func eventPayload() -> [String: Any] {
        var payload = snapshot()
        for key in ["code", "error", "detect", "detect_result", "online", "pending", "engine_plan", "browser"] {
            if payload[key] is NSNull { payload.removeValue(forKey: key) }
        }
        return ["type": "ownmachine", "event": "ownmachine.ssh.event", "payload": payload]
    }

    private func snapshot() -> [String: Any] {
        let total = OwnMachineInstaller.steps.count
        let step = min(max(model.step, 0), total - 1)
        let (state, stateError) = stepState(model.stepState)
        let code = model.error?.code
        let message = model.error?.message ?? stateError
        var out: [String: Any] = [
            "phase": phaseName(model.phase),
            "step": step,
            "total": total,
            "label": OwnMachineInstaller.steps[step],
            "state": state,
            "step_state": state,
            "reconnecting": model.reconnecting,
            "share_available": model.shareAvailable,
            "can_auto_setup": model.canAutoSetup,
            "engine_states": engineStatesPayload(model.engineStates),
            "model_link": modelLinkPayload(model.modelLink),
            "engine_install": engineInstallPayload(model.engineInstall),
            "model_ready": model.modelReady.map { $0 as Any } ?? NSNull(),
            "engine_plan": model.enginePlan.map { planPayload($0) as Any } ?? NSNull(),
            "detect": detectPayload(model.detect).map { $0 as Any } ?? NSNull(),
            "detect_result": detectJSONString(model.detect).map { $0 as Any } ?? NSNull(),
            "browser": browserPayload(model.browser).map { $0 as Any } ?? NSNull(),
            "pending": pendingPayload(model.pending).map { $0 as Any } ?? NSNull(),
            "online": pairingPayload(model.online).map { $0 as Any } ?? NSNull(),
            "code": code.map { $0 as Any } ?? NSNull(),
        ]
        if let code, let message {
            out["error"] = ["code": code, "message": message]
        } else if let stateError {
            out["error"] = ["code": "commandFailed", "message": stateError]
        } else {
            out["error"] = NSNull()
        }
        var progress: [String: Any] = [
            "label": out["label"] as? String ?? "",
            "state": state,
            "reconnecting": model.reconnecting,
        ]
        if let code { progress["code"] = code }
        if let message { progress["error"] = message }
        if let d = detectPayload(model.detect) { progress["detect"] = d }
        if let p = pairingPayload(model.online) { progress["online"] = p }
        out["progress"] = progress
        return out
    }

    private func phaseName(_ p: OwnMachinePhase) -> String {
        switch p {
        case .form: return "form"
        case .installing: return "installing"
        case .engines: return "engines"
        case .ready: return "ready"
        }
    }

    private func stepState(_ s: StepState) -> (String, String?) {
        switch s {
        case .running: return ("running", nil)
        case .done: return ("done", nil)
        case .error(let m): return ("error", m)
        }
    }

    private func engineStatesPayload(_ states: [String: EngineRunState]) -> [String: Any] {
        var out: [String: Any] = [:]
        for (k, v) in states {
            switch v {
            case .running: out[k] = "running"
            case .stopped: out[k] = "stopped"
            case .starting(let auto): out[k] = auto ? "starting_auto" : "starting"
            case .skipped: out[k] = "skipped"
            case .failed(let m): out[k] = "failed:\(m)"
            }
        }
        return out
    }

    private func modelLinkPayload(_ s: ModelLinkState) -> [String: Any] {
        switch s {
        case .idle: return ["state": "idle"]
        case .linking(let name):
            return ["state": "linking", "name": name, "text": enginesLinkingText(name)]
        case .choose(let candidates):
            return ["state": "choose", "candidates": candidates.map { c -> [String: Any] in
                ["name": c.name, "host": c.host, "base_url": c.baseURL, "model": c.model]
            }]
        case .failed(let why): return ["state": "failed", "reason": why]
        }
    }

    private func engineInstallPayload(_ s: EngineInstallState) -> [String: Any] {
        switch s {
        case .idle: return ["state": "idle"]
        case .running(let last): return ["state": "running", "last": last]
        case .done(let models): return ["state": "done", "models": models]
        case .failed(let msg): return ["state": "failed", "error": msg]
        }
    }

    private func planPayload(_ p: EnginePlan) -> [String: Any] {
        [
            "ok": p.ok, "model": p.model, "label": p.label, "download_gb": p.downloadGB,
            "minutes": p.minutes, "gpu": p.gpu, "vram_gb": p.vramGB, "reason": p.reason,
            "text": p.text, "class": p.failClass, "next": "", "platform": p.platform,
            "button_title": p.buttonTitle, "unavailable_text": p.reason,
        ]
    }

    private func detectPayload(_ d: DetectResult?) -> Any? {
        guard let d, let data = try? JSONEncoder().encode(d),
              let obj = try? JSONSerialization.jsonObject(with: data) else { return nil }
        return obj
    }

    private func detectJSONString(_ d: DetectResult?) -> String? {
        guard let d, let data = try? JSONEncoder().encode(d),
              let s = String(data: data, encoding: .utf8) else { return nil }
        return s
    }

    private func browserPayload(_ b: BrowserCheck?) -> [String: Any]? {
        guard let b else { return nil }
        return ["status": b.status.rawValue, "reason": b.reason]
    }

    private func pendingPayload(_ p: OwnMachinePending?) -> [String: Any]? {
        guard let p else { return nil }
        var o: [String: Any] = ["host": p.host, "step": p.step, "server_text": p.serverText]
        if let port = p.port { o["port"] = port }
        if let user = p.user { o["user"] = user }
        return o
    }

    private func pairingPayload(_ p: OwnMachinePairing?) -> [String: Any]? {
        guard let p else { return nil }
        // 一次性 claim 只在原生 OwnMachineModel.install 里兑换，绝不交给页面。
        return ["host_id": p.hostId, "core_pub": p.corePub, "relay_url": p.relayURL, "entry_url": p.entryURL]
    }
}
