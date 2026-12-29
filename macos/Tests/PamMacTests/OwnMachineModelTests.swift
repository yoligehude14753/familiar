// OwnMachineModel 单元测试：真 OwnMachineInstaller + 真 InstallProgressParser，远端 / 中继 / claim 登录 / RPC / 自检用假的。
// 验证 phase 切换、step / stepState、错误 code（needPassword 回表单）、auto_start、startEngine / skipEngine、
// 有在跑的引擎时自动等 Core 接上模型（models.autosetup 促一下 + 轮询 models.list.usable）、就绪页「让 Familiar 帮我配」（autosetup {lan} / adopt）、
// 手动填地址的 testModel（models.test → models.set）、云电脑自检超时、finish。
// 跑法：bash macos/scripts/test_own_machine.sh（和 OwnMachineInstallerTests 一起）
import XCTest
@testable import PamMac

/// 假依赖：记下调用，按需失败
final class FakeDeps: @unchecked Sendable {
    var claimError: Error?
    var saveError: Error?
    var rpcCalls: [(String, [String: Any])] = []
    var rpcErrors: [String: Error] = [:]
    var testReply: [String: Any] = ["ok": true, "checks": [["id": "reply", "ok": true, "ms": 120], ["id": "tools", "ok": true, "ms": 300],
                                                           ["id": "json_schema", "ok": false, "required": false, "error": "不支持"]]]
    var setReply: [String: Any] = ["saved": true]
    var selfcheck: [String: Any]? = ["status": "ok", "reason": "Xvfb、x11vnc、websockify 都在"]
    var selfcheckDelayNs: UInt64 = 0
    var claimArgs: (String, String, String, String)?
    var saved: OwnMachinePairing?
    var reachable: [String] = []
    var finished = 0
    var routes: [String] = []
    var listReply: [String: Any]? = ["usable": true, "sources": []]
    var autoReply: [String: Any]? = ["status": "ok", "candidates": [], "reason": ""]  // nil = 旧 Core：没有 models.autosetup，调了报错
    var adoptReply: [String: Any] = ["saved": true, "id": "eng-1"]
    /// 手动那条路的调用（不含轮询的 models.list / models.autosetup）
    var manualCalls: [String] { rpcCalls.map(\.0).filter { $0 == "models.test" || $0 == "models.set" } }
    func calls(_ method: String) -> [[String: Any]] { rpcCalls.filter { $0.0 == method }.map(\.1) }

    struct Boom: Error, LocalizedError { let m: String; var errorDescription: String? { m } }

    var deps: OwnMachineDeps {
        OwnMachineDeps(
            claimLogin: { h, p, r, c in
                self.claimArgs = (h, p, r, c)
                if let e = self.claimError { throw e }
                return AuthResult(access: "acc", refresh: "ref", expiresIn: 3600, roster: [], ownerID: "o", corePub: p)
            },
            saveEntry: { p, _ in if let e = self.saveError { throw e }; self.saved = p },
            markReachable: { self.reachable.append($0) },
            rpc: { _, _, m, params in
                self.rpcCalls.append((m, params))
                if let error = self.rpcErrors[m] { throw error }
                switch m {
                case "models.test": return self.testReply
                case "models.list":
                    guard let reply = self.listReply else { throw URLError(.notConnectedToInternet) }
                    return reply
                case "models.autosetup":
                    guard let r = self.autoReply else { throw CoreError.remote("unknown_method", "没有方法 models.autosetup") }
                    return r
                case "models.adopt": return self.adoptReply
                default: return self.setReply
                }
            },
            browserSelfcheck: { _, _ in
                if self.selfcheckDelayNs > 0 { try? await Task.sleep(nanoseconds: self.selfcheckDelayNs) }
                // 同 BrowserSelfCheck.parse：出错 / 状态不认识 → unverified
                guard let r = self.selfcheck, let st = BrowserStatus(rawValue: r["status"] as? String ?? "") else {
                    return BrowserCheck(status: .unverified, reason: "请求失败")
                }
                return BrowserCheck(status: st, reason: r["reason"] as? String ?? "")
            },
            finishFirstRun: { self.finished += 1 },
            openRoute: { self.routes.append($0) })
    }
}

let detectAuto = #"{"engines":[{"kind":"strata","base_url":"http://127.0.0.1:18099/v1","models":["qwen3-8b"],"state":"running"},{"kind":"vllm","base_url":"http://127.0.0.1:8000/v1","models":[],"state":"stopped","start_cmd":"vllm serve q","auto_start":true,"auto_start_reason":"显存够"},{"kind":"ollama","base_url":"http://127.0.0.1:11434/v1","models":[],"state":"stopped","start_cmd":"ollama serve"}],"has_nvidia":true,"gpu_info":"H100","os":"Ubuntu 22.04","cpu_cores":64,"mem_gb":256,"disk_free_gb":500,"resources":{"gpus":[{"index":0,"name":"H100","mem_total_mb":81920,"mem_free_mb":60000}],"mem_available_gb":200.5}}"#

/// 只有一个停着、auto_start 的引擎
let detectStoppedOnly = #"{"engines":[{"kind":"vllm","base_url":"http://127.0.0.1:8000/v1","models":[],"state":"stopped","start_cmd":"vllm serve q","auto_start":true,"auto_start_reason":"显存够"}],"has_nvidia":true,"gpu_info":"H100","os":"Ubuntu 22.04","cpu_cores":64,"mem_gb":256,"disk_free_gb":500}"#
/// 引擎在跑但没权重（guide no_weights）
let detectNoWeights = #"{"engines":[{"kind":"vllm","base_url":"http://127.0.0.1:8000/v1","models":[],"state":"running"}],"has_nvidia":true,"gpu_info":"H100","os":"Ubuntu 22.04","cpu_cores":64,"mem_gb":256,"disk_free_gb":500,"guide":{"case":"no_weights","text":"t"}}"#
/// Core 还没接上模型（models.list.usable=false；新 Core 带 autosetup 一项）
let listNotUsable: [String: Any] = ["usable": false, "sources": [], "autosetup": ["state": "idle"]]

/// linkDeadline：等 Core 接上模型最多多久（要停在引擎页看「正在接上」的用例给长一点）
@MainActor
func makeModel(_ fake: FakeDeps, _ remote: MockRemote, _ relay: MockRelay = MockRelay(), selfcheckTimeoutNs: UInt64 = 2_000_000_000,
               linkDeadline: TimeInterval = 30) -> OwnMachineModel {
    OwnMachineModel(deps: fake.deps, makeInstaller: { h in
        OwnMachineInstaller(host: h, remote: remote, relay: relay, script: fakeScript, engineScript: fakeScript, claimGen: { testClaim },
                            waitDeadline: 5, retryDelayNs: 1_000_000, enginePollNs: 1_000_000, engineDeadline: 0.2)
    }, selfcheckTimeoutNs: selfcheckTimeoutNs, linkPollNs: 2_000_000, linkDeadline: linkDeadline)
}

/// 等条件成立（最多 2 s）
@MainActor
func until(_ f: () -> Bool) async {
    for _ in 0..<400 where !f() { try? await Task.sleep(nanoseconds: 5_000_000) }
}

class OwnMachineModelTests: XCTestCase {

    /// 完整流程：form → installing → engines；step 走到 5 done；检测结果解码；claim 登录参数对、入口保存；auto_start 的引擎自动起。
    /// Core 还没报模型可用时停在引擎页，显示正在接上哪个
    @MainActor func testInstallToEngines() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = listNotUsable
        await remote.set(outputs: scriptOutput(detect: detectAuto))
        await remote.set(probes: [[#"{"data":[{"id":"Qwen/Qwen3-8B"}]}"#, "200"]])
        let m = makeModel(fake, remote)
        XCTAssertEqual(m.phase, .form)
        m.start(host: "10.0.0.5", port: 22, user: "ubuntu", password: "pw")
        XCTAssertEqual(m.phase, .installing)
        await until { m.phase == .engines }
        XCTAssertEqual(m.phase, .engines)
        XCTAssertEqual(m.step, 5)
        XCTAssertEqual(m.stepState, .done)
        XCTAssertNil(m.error)
        XCTAssertEqual(m.detect?.engines.count, 3)
        XCTAssertEqual(m.detect?.resources?.gpus.first?.mem_free_mb, 60000)
        XCTAssertEqual(fake.claimArgs?.0, "aal55j3xb57m755l")
        XCTAssertEqual(fake.claimArgs?.1, "cHVi")
        XCTAssertEqual(fake.claimArgs?.2, "https://relay.example")
        XCTAssertEqual(fake.claimArgs?.3, testClaim)
        XCTAssertEqual(fake.saved?.entryURL, "https://relay.example/h/aal55j3xb57m755l")
        XCTAssertEqual(fake.reachable, ["https://relay.example/h/aal55j3xb57m755l"], "连上后记下地址")
        XCTAssertEqual(m.modelLink, .linking("推理引擎 · qwen3-8b"), "有在跑的引擎：不等用户点，直接等 Core 接上")

        XCTAssertEqual(m.engineStates["http://127.0.0.1:18099/v1"], .running)
        XCTAssertEqual(m.engineStates["http://127.0.0.1:11434/v1"], .stopped, "没 auto_start 的不动")
        let vllm = "http://127.0.0.1:8000/v1"
        if m.engineStates[vllm] != .running { XCTAssertEqual(m.engineStates[vllm], .starting(auto: true)) }
        await until { m.engineStates[vllm] == .running }
        XCTAssertEqual(m.engineStates[vllm], .running)
        XCTAssertEqual(m.detect?.engines.first { $0.key == vllm }?.models, ["Qwen/Qwen3-8B"], "探到的模型补进检测结果")
        XCTAssertTrue(await remote.calls.contains { $0.command.contains("vllm serve q") })
    }

    /// 安装出错：留在 installing，error.code 来自安装器，stepState = error；retry 用上次的表单重来
    @MainActor func testInstallErrorAndRetry() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        await remote.fail(on: "true", SSHError.authFailed)
        let m = makeModel(fake, remote)
        m.start(host: "h", port: nil, user: "root", password: "bad")
        await until { m.error != nil }
        XCTAssertEqual(m.phase, .installing)
        XCTAssertEqual(m.error?.code, "authFailed")
        XCTAssertEqual(m.step, 0)
        if case .error = m.stepState {} else { XCTFail("stepState 应为 error：\(m.stepState)") }

        await remote.fail(on: "never-matches", SSHError.authFailed)
        m.retry()
        XCTAssertNil(m.error)
        await until { m.phase == .engines }
        XCTAssertEqual(m.phase, .engines)
        XCTAssertEqual(await remote.calls.filter { $0.command == "true" }.count, 2, "重试又连了一次")
    }

    /// claim 登录 / 保存入口失败：code=claimFailed，不进引擎页
    @MainActor func testClaimFailed() async throws {
        for which in ["claim", "save"] {
            let fake = FakeDeps(), remote = MockRemote()
            if which == "claim" { fake.claimError = FakeDeps.Boom(m: "Noise 握手失败") } else { fake.saveError = FakeDeps.Boom(m: "磁盘满") }
            let m = makeModel(fake, remote)
            m.start(host: "h", port: 22, user: "u", password: "p")
            await until { m.error != nil }
            XCTAssertEqual(m.error?.code, "claimFailed", which)
            XCTAssertEqual(m.phase, .installing, which)
            XCTAssertEqual(m.error?.message, which == "claim" ? "首次登录失败，请重新开始安装" : "无法保存登录信息")
        }
    }

    /// 中继码过期：code=relayFailed（按真实原因显示，T-124）
    @MainActor func testPairingExpired() async throws {
        let m = makeModel(FakeDeps(), MockRemote(), MockRelay([.success(.expired)]))
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.error != nil }
        XCTAssertEqual(m.error?.code, "relayFailed")
        XCTAssertEqual(m.step, 4)
    }

    /// 手动启动 / 跳过：启动失败是 failed(说明)，整页 error 不动；跳过是 skipped；starting 时跳过无效
    @MainActor func testStartAndSkipEngine() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = listNotUsable  // 停在引擎页
        await remote.set(outputs: scriptOutput(detect: detectAuto))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .engines }
        let ollama = "http://127.0.0.1:11434/v1"
        m.startEngine(key: ollama)
        XCTAssertEqual(m.engineStates[ollama], .starting(auto: false))
        m.skipEngine(key: ollama)
        XCTAssertEqual(m.engineStates[ollama], .starting(auto: false), "启动中不能跳过")
        await until { if case .failed = m.engineStates[ollama] { return true }; return false }
        if case .failed(let why) = m.engineStates[ollama] { XCTAssertTrue(why.contains("没响应"), why) } else { XCTFail("应 failed") }
        XCTAssertNil(m.error, "单个引擎失败不算整页错误")
        m.skipEngine(key: ollama)
        XCTAssertEqual(m.engineStates[ollama], .skipped)
        m.skipEngine(key: "nope")
        XCTAssertNil(m.engineStates["nope"])
    }

    /// 没填密码、这台 Mac 的密钥又登录不了：回到表单（error.code=needPassword，表单显示说明、焦点在密码框），填了密码再提交照常走
    @MainActor func testNeedPasswordBackToForm() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        await remote.fail(on: "true", SSHError.needPassword)
        let m = makeModel(fake, remote)
        m.start(host: "203.0.113.10", port: nil, user: "root", password: "")
        XCTAssertEqual(m.phase, .installing)
        await until { m.error != nil }
        XCTAssertEqual(m.phase, .form)
        XCTAssertEqual(m.error?.code, "needPassword")
        XCTAssertTrue(m.error?.message.contains("请填密码") ?? false, m.error?.message ?? "")

        await remote.fail(on: "never-matches", SSHError.needPassword)
        m.start(host: "203.0.113.10", port: nil, user: "root", password: "pw")
        XCTAssertNil(m.error)
        XCTAssertEqual(m.phase, .installing)
        await until { m.phase == .engines }
        XCTAssertEqual(m.phase, .engines)
    }

    /// 有在跑的引擎：装完不用点任何东西。促一下 Core（models.autosetup {}），models.list.usable 了就进就绪页并跑自检；
    /// 客户端不再对检测到的引擎跑 models.test / models.set
    @MainActor func testAutoLinkToReady() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        await remote.set(outputs: scriptOutput(detect: detectAuto))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .ready }
        XCTAssertEqual(m.phase, .ready)
        XCTAssertEqual(m.modelReady, true)
        XCTAssertEqual(m.modelLink, .idle)
        XCTAssertEqual(fake.manualCalls, [], "不走客户端 models.test → models.set")
        XCTAssertEqual(fake.calls("models.autosetup").count, 1, "只促一次")
        XCTAssertTrue(fake.calls("models.autosetup").first?.isEmpty ?? false, "不带 lan")
        XCTAssertFalse(fake.calls("models.list").isEmpty)
        await until { m.browser != nil }
        XCTAssertEqual(m.browser, BrowserCheck(status: .ok, reason: "Xvfb、x11vnc、websockify 都在"))
    }

    /// Core 还在自检：停在引擎页显示「正在接上」，之后 usable 了自动进就绪页
    @MainActor func testAutoLinkWaitsForUsable() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = listNotUsable
        await remote.set(outputs: scriptOutput(detect: detectAuto))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { fake.calls("models.list").count >= 3 }
        XCTAssertEqual(m.phase, .engines)
        XCTAssertEqual(m.modelLink, .linking("推理引擎 · qwen3-8b"))
        m.linkModel()
        XCTAssertEqual(fake.calls("models.autosetup").count, 1, "正在接上时再调不重复促")
        fake.listReply = ["usable": true, "sources": [], "autosetup": ["state": "idle", "last": ["status": "ok"]]]
        await until { m.phase == .ready }
        XCTAssertEqual(m.phase, .ready)
        XCTAssertTrue(m.canAutoSetup, "models.list 带 autosetup 一项 = 这台 Core 有这个能力")
    }

    /// 旧 Core：没有 models.autosetup（调了报错），但安装脚本装的时候已经登记好引擎，models.list.usable 是 true → 同样自动进就绪页
    @MainActor func testAutoLinkOldCore() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        fake.autoReply = nil
        await remote.set(outputs: scriptOutput(detect: detectAuto))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .ready }
        XCTAssertEqual(m.phase, .ready)
        XCTAssertEqual(m.modelLink, .idle)
        XCTAssertFalse(m.canAutoSetup)
    }

    /// 没接上：Core 的 autosetup 说 failed → 停在引擎页给它的原因；等过时限也停下。之后「再试一次」能接上；手动填地址那条路照旧
    @MainActor func testAutoLinkFails() async throws {
        do {
            let fake = FakeDeps(), remote = MockRemote()
            fake.listReply = listNotUsable
            fake.autoReply = ["status": "failed", "candidates": [], "reason": "Strata 的工具调用没通过"]
            await remote.set(outputs: scriptOutput(detect: detectAuto))
            let m = makeModel(fake, remote)
            m.start(host: "h", port: 22, user: "u", password: "p")
            await until { if case .failed = m.modelLink { return true }; return false }
            XCTAssertEqual(m.modelLink, .failed("Strata 的工具调用没通过"))
            XCTAssertEqual(m.phase, .engines)

            fake.autoReply = ["status": "ok"]; fake.listReply = ["usable": true]
            m.linkModel()
            await until { m.phase == .ready }
            XCTAssertEqual(m.phase, .ready, "再试一次接上了")
        }
        do {
            let fake = FakeDeps(), remote = MockRemote()
            fake.listReply = listNotUsable
            fake.autoReply = nil
            await remote.set(outputs: scriptOutput(detect: detectAuto))
            let m = makeModel(fake, remote, linkDeadline: 0.05)
            m.start(host: "h", port: 22, user: "u", password: "p")
            await until { if case .failed = m.modelLink { return true }; return false }
            if case .failed(let why) = m.modelLink { XCTAssertTrue(why.contains("还没报告模型可用"), why) } else { XCTFail("应 failed：\(m.modelLink)") }
            XCTAssertEqual(m.phase, .engines)
            let r = await m.testModel(key: "http://127.0.0.1:18099/v1", model: "qwen3-8b")
            XCTAssertTrue(r.ok, "\(r)")
            XCTAssertEqual(m.phase, .ready, "手动填地址照旧能完成")
            XCTAssertEqual(m.modelLink, .idle)
        }
    }

    /// 不自动接的情况：没引擎、引擎在跑但没权重（都要用户选）；停着的引擎起来之后才接
    @MainActor func testAutoLinkOnlyWithRunningEngine() async throws {
        for d in [detectNoEngineGPU, detectNoWeights] {
            let fake = FakeDeps(), remote = MockRemote()
            await remote.set(outputs: scriptOutput(detect: d))
            let m = makeModel(fake, remote)
            m.start(host: "h", port: 22, user: "u", password: "p")
            await until { m.phase == .engines }
            m.linkModel()
            XCTAssertEqual(m.modelLink, .idle)
            XCTAssertEqual(m.phase, .engines)
            XCTAssertTrue(fake.calls("models.autosetup").isEmpty)
        }
        let fake = FakeDeps(), remote = MockRemote()
        await remote.set(outputs: scriptOutput(detect: detectStoppedOnly))
        await remote.set(probes: [["", "000"], [#"{"data":[{"id":"Qwen/Qwen3-8B"}]}"#, "200"]])
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .ready }
        XCTAssertEqual(m.phase, .ready, "auto_start 的引擎起来后自动接上")
        XCTAssertEqual(m.engineStates["http://127.0.0.1:8000/v1"], .running)
        XCTAssertEqual(fake.calls("models.autosetup").count, 1)
    }

    /// 就绪页「让 Familiar 帮我配」：models.autosetup {lan: true}；choose → 列候选，「接上」调 models.adopt，保存了再读 models.list；none / failed 给原因
    @MainActor func testReadyAutoSetup() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = listNotUsable
        fake.autoReply = ["status": "none", "candidates": [], "reason": "这台机器和局域网里都没找到推理引擎"]
        await remote.set(outputs: scriptOutput(detect: detectNoEngineGPU))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .engines }
        m.autoSetupModel()
        XCTAssertEqual(m.modelLink, .idle, "不在就绪页不动")
        m.continueWithoutModel()
        await until { m.modelReady != nil }
        XCTAssertEqual(m.modelReady, false)
        XCTAssertTrue(m.canAutoSetup)

        m.autoSetupModel()
        XCTAssertEqual(m.modelLink, .linking(""))
        await until { !m.modelLink.isLinking }
        XCTAssertEqual(m.modelLink, .failed("这台机器和局域网里都没找到推理引擎"))
        XCTAssertEqual(fake.calls("models.autosetup").last?["lan"] as? Bool, true)

        let engine: [String: Any] = ["kind": "ollama", "name": "Ollama", "base_url": "http://192.168.1.20:11434/v1", "where": "lan", "host": "192.168.1.20",
                                     "state": "running", "models": ["qwen3:8b", "bge-m3"], "model": "qwen3:8b", "registered": false]
        fake.autoReply = ["status": "choose", "candidates": [engine, ["kind": "broken"]], "reason": ""]
        m.autoSetupModel()
        await until { !m.modelLink.isLinking }
        let cand = EngineCandidate(name: "Ollama", host: "192.168.1.20", baseURL: "http://192.168.1.20:11434/v1", model: "qwen3:8b")
        XCTAssertEqual(m.modelLink, .choose([cand]), "没地址的候选不列")

        fake.adoptReply = ["saved": false, "error": "工具调用没通过"]
        m.adoptEngine(cand)
        XCTAssertEqual(m.modelLink, .linking("Ollama · qwen3:8b"))
        await until { !m.modelLink.isLinking }
        XCTAssertEqual(m.modelLink, .failed("工具调用没通过"))
        XCTAssertEqual(m.modelReady, false)
        XCTAssertEqual(fake.calls("models.adopt").last?["base_url"] as? String, "http://192.168.1.20:11434/v1")
        XCTAssertEqual(fake.calls("models.adopt").last?["model"] as? String, "qwen3:8b")

        fake.adoptReply = ["saved": false, "checks": [
            ["id": "tools", "ok": false, "error": "这个模型没有按要求调用工具，请换用支持工具调用的模型。"],
        ]]
        m.adoptEngine(cand)
        await until { !m.modelLink.isLinking }
        XCTAssertEqual(m.modelLink, .failed("这个模型没有按要求调用工具，请换用支持工具调用的模型。"), "顶层没给 error 时保留检查项的具体原因")

        fake.rpcErrors["models.adopt"] = FakeDeps.Boom(m: "引擎地址已变更，请重新查找。")
        m.adoptEngine(cand)
        await until { !m.modelLink.isLinking }
        XCTAssertEqual(m.modelLink, .failed("引擎地址已变更，请重新查找。"))
        fake.rpcErrors["models.adopt"] = nil

        fake.adoptReply = ["saved": true, "id": "eng-ollama"]; fake.listReply = ["usable": true, "autosetup": ["state": "idle"]]
        m.adoptEngine(cand)
        await until { m.modelReady == true }
        XCTAssertEqual(m.modelReady, true)
        XCTAssertEqual(m.modelLink, .idle)

        // 本机有引擎：autosetup 直接接上（ok），不用选
        let fake2 = FakeDeps(), remote2 = MockRemote()
        fake2.listReply = listNotUsable
        await remote2.set(outputs: scriptOutput(detect: detectNoEngineGPU))
        let m2 = makeModel(fake2, remote2)
        m2.start(host: "h", port: 22, user: "u", password: "p")
        await until { m2.phase == .engines }
        m2.continueWithoutModel()
        await until { m2.modelReady != nil }
        fake2.listReply = ["usable": true, "autosetup": ["state": "idle"]]
        m2.autoSetupModel()
        await until { m2.modelReady == true }
        XCTAssertEqual(m2.modelReady, true)
        XCTAssertEqual(m2.modelLink, .idle)
    }

    @MainActor func testBridgeSkipSearchAdoptAndRetry() async {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = listNotUsable
        await remote.set(outputs: scriptOutput(detect: detectNoWeights))
        var events: [[String: Any]] = []
        let bridge = OwnMachineSSHBridge(emit: { event in
            if let payload = event["payload"] as? [String: Any] { events.append(payload) }
        }, deps: fake.deps, makeInstaller: { host in
            OwnMachineInstaller(host: host, remote: remote, relay: MockRelay(), script: fakeScript, engineScript: fakeScript,
                                claimGen: { testClaim }, waitDeadline: 5, retryDelayNs: 1_000_000)
        })
        let type = "ownmachine.ssh.model_link"
        let url = "http://192.168.1.20:11434/v1"
        let reason = "这个模型没有按要求调用工具，请换用支持工具调用的模型。"
        _ = await bridge.handle(["type": "ownmachine.ssh.start", "host": "h", "user": "u", "password": "p"])
        await until { bridge.status()["phase"] as? String == "engines" }
        let skip = await bridge.handle(["type": type, "skip": true])
        XCTAssertEqual(skip["ok"] as? Bool, true)
        XCTAssertTrue((skip["status"] as? [String: Any])?["model_ready"] is NSNull)
        await until { bridge.status()["model_ready"] as? Bool == false }
        XCTAssertEqual(bridge.status()["phase"] as? String, "ready")
        XCTAssertEqual(bridge.status()["can_auto_setup"] as? Bool, true)
        XCTAssertEqual(fake.finished, 0)
        XCTAssertTrue(fake.calls("models.autosetup").isEmpty)

        let candidate: [String: Any] = ["name": "Ollama", "base_url": url, "host": "192.168.1.20", "model": "qwen3"]
        let local = ["where": "local", "state": "stopped", "base_url": "http://127.0.0.1:11434/v1"]
        fake.autoReply = ["status": "choose", "candidates": [local, candidate]]
        let search = await bridge.handle(["type": type])
        XCTAssertEqual(search["ok"] as? Bool, true)
        await until { (bridge.status()["model_link"] as? [String: Any])?["state"] as? String == "choose" }
        let choice = bridge.status()["model_link"] as? [String: Any]
        XCTAssertEqual((choice?["candidates"] as? [[String: Any]])?.count, 1)
        XCTAssertEqual((choice?["candidates"] as? [[String: Any]])?.first?["base_url"] as? String, url)
        XCTAssertEqual(fake.calls("models.autosetup").last?["lan"] as? Bool, true)

        let tools: [String: Any] = ["id": "tools", "ok": false, "required": true, "detail": reason]
        fake.adoptReply = ["saved": false, "checks": [], "test": ["checks": [tools]]]
        let attach = await bridge.handle(["type": type, "base_url": url, "model": "qwen3"])
        XCTAssertEqual(attach["ok"] as? Bool, true)
        await until { (events.last?["model_link"] as? [String: Any])?["state"] as? String == "failed" }
        XCTAssertEqual((events.last?["model_link"] as? [String: Any])?["reason"] as? String, reason)
        XCTAssertEqual(events.last?["model_ready"] as? Bool, false)
        XCTAssertEqual(fake.calls("models.adopt").first?["base_url"] as? String, url)
        XCTAssertEqual(fake.calls("models.adopt").first?["model"] as? String, "qwen3")
        XCTAssertTrue(fake.manualCalls.isEmpty)

        fake.rpcErrors["models.autosetup"] = CoreError.remote("denied", "请先在这台机器上允许自动配置。")
        _ = await bridge.handle(["type": type])
        await until { (bridge.status()["model_link"] as? [String: Any])?["state"] as? String == "failed" }
        XCTAssertEqual((bridge.status()["model_link"] as? [String: Any])?["reason"] as? String, "请先在这台机器上允许自动配置。")
        XCTAssertEqual(fake.calls("models.autosetup").count, 2)

        fake.testReply = ["ok": false, "error": reason, "checks": [tools]]
        let manual = await bridge.handle(["type": "ownmachine.ssh.model_test", "key": url, "model": "qwen3"])
        let result = manual["result"] as? [String: Any]
        XCTAssertEqual(manual["passed"] as? Bool, false)
        XCTAssertEqual(manual["error"] as? String, reason)
        XCTAssertNil(result?["error"], "明细里不重复列同一个错误")
        XCTAssertEqual((result?["checks"] as? [[String: Any]])?.first?["required"] as? Bool, true)
        XCTAssertEqual((result?["checks"] as? [[String: Any]])?.first?["detail"] as? String, reason)
        XCTAssertTrue(fake.calls("models.set").isEmpty)
    }

    @MainActor func testBridgeRetryOnEnginesRestartsAutoLink() async {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = ["ok": false, "error": "请先恢复模型来源的访问权限。"]
        await remote.set(outputs: scriptOutput(detect: detectAuto))
        let bridge = OwnMachineSSHBridge(emit: { _ in }, deps: fake.deps, makeInstaller: { host in
            OwnMachineInstaller(host: host, remote: remote, relay: MockRelay(), script: fakeScript, engineScript: fakeScript,
                                claimGen: { testClaim }, waitDeadline: 5, retryDelayNs: 1_000_000,
                                enginePollNs: 1_000_000, engineDeadline: 0.2)
        })
        _ = await bridge.handle(["type": "ownmachine.ssh.start", "host": "h", "user": "u", "password": "p"])
        await until { (bridge.status()["model_link"] as? [String: Any])?["state"] as? String == "failed" }
        XCTAssertEqual((bridge.status()["model_link"] as? [String: Any])?["reason"] as? String, "请先恢复模型来源的访问权限。")
        fake.listReply = ["usable": true]
        let retry = await bridge.handle(["type": "ownmachine.ssh.model_link"])
        XCTAssertEqual(retry["ok"] as? Bool, true)
        await until { bridge.status()["phase"] as? String == "ready" && fake.calls("models.autosetup").count == 2 }
        XCTAssertEqual(bridge.status()["phase"] as? String, "ready")
        XCTAssertEqual(fake.calls("models.autosetup").count, 2)
        XCTAssertTrue(fake.manualCalls.isEmpty)
    }

    @MainActor func testAutoLinkRPCFailuresKeepTheirReason() async {
        let reason = "模型来源的额度已用完，请更换来源。"
        for method in ["models.autosetup", "models.list"] {
            let fake = FakeDeps(), remote = MockRemote()
            fake.listReply = listNotUsable
            fake.rpcErrors[method] = CoreError.remote("quota", reason)
            await remote.set(outputs: scriptOutput(detect: detectAuto))
            let m = makeModel(fake, remote)
            m.start(host: "h", port: 22, user: "u", password: "p")
            await until { if case .failed = m.modelLink { return true }; return false }
            XCTAssertEqual(m.modelLink, .failed(reason), method)
            XCTAssertEqual(m.phase, .engines)
        }
    }

    @MainActor func testAutoSetupRejectsRawDiagnostics() {
        XCTAssertEqual(OwnMachineModel.autoSetupReason(["status": "failed", "reason": "HTTP 503 /internal"]), "找到了推理引擎，但它没通过自检")
        XCTAssertNil(OwnMachineModel.concreteFailureReason(["checks": [["ok": false, "detail": "/internal/models"]]]))
    }

    @MainActor func testCandidateAndReasonParsing() {
        XCTAssertNil(EngineCandidate.parse(["name": "x"]), "没地址不算")
        XCTAssertEqual(EngineCandidate.parse(["kind": "vllm", "base_url": "http://10.0.0.9:8000/v1"]),
                       EngineCandidate(name: "vllm", host: "10.0.0.9", baseURL: "http://10.0.0.9:8000/v1", model: ""), "没名字用 kind，没 host 从地址取")
        XCTAssertEqual(OwnMachineModel.autoSetupReason(["status": "failed", "reason": "上下文太短"]), "上下文太短")
        XCTAssertEqual(OwnMachineModel.autoSetupReason(["status": "failed", "candidates": [
            ["note": "这个模型没有按要求调用工具，请换用支持工具调用的模型。"],
        ]]), "这个模型没有按要求调用工具，请换用支持工具调用的模型。")
        XCTAssertTrue(OwnMachineModel.autoSetupReason(["status": "none", "reason": ""]).contains("没找到"))
        XCTAssertTrue(OwnMachineModel.autoSetupReason(["status": "failed"]).contains("自检"))
    }

    /// 测试没过：不登记、不进 ready；必需项失败才算失败
    @MainActor func testTestModelFails() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        fake.testReply = ["ok": true, "checks": [["id": "reply", "ok": true], ["id": "tools", "ok": false, "error": "不会调工具"]]]
        fake.listReply = listNotUsable  // 停在引擎页
        await remote.set(outputs: scriptOutput(detect: detectAuto))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .engines }
        let r = await m.testModel(key: "http://127.0.0.1:18099/v1", model: "qwen3-8b")
        XCTAssertFalse(r.ok)
        XCTAssertEqual(r.checks.last?.name, "工具调用")
        XCTAssertEqual(r.checks.last?.detail, "不会调工具")
        XCTAssertEqual(r.error, "不会调工具")
        XCTAssertNil(r.summaryError, "每项已列出原因，不重复显示总错误")
        XCTAssertEqual(fake.manualCalls, ["models.test"])
        XCTAssertEqual(m.phase, .engines)

        let r2 = await m.testModel(key: "vllm serve nope", model: "x")  // 不是检测到的引擎，也不是地址
        XCTAssertFalse(r2.ok)
        XCTAssertNotNil(r2.error)
    }

    @MainActor func testModelCheckReasons() {
        let reason = "这个模型没有按要求调用工具，请换用支持工具调用的模型。"
        let result = OwnMachineModel.parseTest(["ok": false, "error": reason, "checks": [
            ["id": "tools", "ok": false, "detail": "", "error": reason, "error_detail": "HTTP 500 /internal"],
            ["id": "vision", "ok": false, "required": false, "state": "skipped", "detail": "工具调用未通过，已跳过。"]
        ]])
        XCTAssertEqual(result.checks.map(\.detail), [reason, "工具调用未通过，已跳过。"])
        XCTAssertEqual(result.error, reason)
        XCTAssertNil(result.summaryError, "总错误与单项原因相同，只显示一次")
        let overall = OwnMachineModel.parseTest(["ok": false, "error": reason, "checks": []])
        XCTAssertEqual(overall.error, reason)
    }

    @MainActor func testRequiredCheckOverridesOptionalAndSummary() {
        let optional: [String: Any] = ["id": "vision", "required": false, "ok": false, "detail": "不支持图片"]
        let skipped: [String: Any] = ["id": "tools", "required": true, "state": "skipped", "ok": false, "detail": "已跳过"]
        let tools: [String: Any] = ["id": "tools", "required": true, "ok": false, "error": "HTTP 503 /internal", "detail": "请换用支持工具调用的模型。"]
        let reply: [String: Any] = ["ok": true, "error": "不支持图片", "checks": [optional, skipped], "test": ["checks": [tools]]]
        XCTAssertEqual(OwnMachineModel.concreteFailureReason(reply), "请换用支持工具调用的模型。")
        XCTAssertNil(OwnMachineModel.concreteFailureReason(["error": "不支持图片", "checks": [optional, skipped]]))
        let parsed = OwnMachineModel.parseTest(reply)
        XCTAssertFalse(parsed.ok)
        XCTAssertEqual(parsed.checks.count, 3)
        XCTAssertEqual(parsed.error, "请换用支持工具调用的模型。")
        XCTAssertFalse(parsed.checks.first?.required ?? true)
        XCTAssertTrue(OwnMachineModel.parseTest(["ok": true, "checks": [optional]]).ok)
    }

    /// 自检：超时 / 报错 / 状态不认识 → unverified；failed 照传
    @MainActor func testBrowserSelfcheckOutcomes() async throws {
        let cases: [(FakeDeps) -> Void] = [
            { $0.selfcheckDelayNs = 2_000_000_000 },                                // 超时（模型设 50 ms）
            { $0.selfcheck = nil },                                                  // 报错
            { $0.selfcheck = ["status": "weird"] },                                  // 不认识
            { $0.selfcheck = ["status": "failed", "reason": "缺 x11vnc"] },
        ]
        let want: [BrowserStatus] = [.unverified, .unverified, .unverified, .failed]
        for (i, set) in cases.enumerated() {
            let fake = FakeDeps(), remote = MockRemote()
            set(fake)
            await remote.set(outputs: scriptOutput(detect: detectAuto))
            let m = makeModel(fake, remote, selfcheckTimeoutNs: 50_000_000)
            m.start(host: "h", port: 22, user: "u", password: "p")
            await until { m.phase == .ready }  // 有在跑的引擎、Core 报 usable：自动进就绪页并跑自检
            await until { m.browser != nil }
            XCTAssertEqual(m.browser?.status, want[i], "case \(i)")
        }
    }

    /// finish：交给 AppState（FirstRun.done），安装器释放 ssh 连接
    @MainActor func testFinish() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .engines }
        m.finish()
        XCTAssertEqual(fake.finished, 1)
    }

    /// 正在装时再点开始：忽略
    @MainActor func testStartIgnoredWhileInstalling() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        await remote.block()
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        m.start(host: "h2", port: 22, user: "u", password: "p")
        await remote.release()
        await until { m.phase == .engines }
        XCTAssertEqual(await remote.calls.filter { $0.command == "true" }.count, 1)
    }

    /// DetectEngine.key：有地址用地址，没有用 start_cmd，再没有用 kind
    func testEngineKey() {
        XCTAssertEqual(DetectEngine(kind: "k", base_url: "http://a/v1", models: [], state: "running", start_cmd: "c", model_hint: nil, auto_start: nil, auto_start_reason: nil).key, "http://a/v1")
        XCTAssertEqual(DetectEngine(kind: "k", base_url: "", models: [], state: "stopped", start_cmd: "c", model_hint: nil, auto_start: nil, auto_start_reason: nil).key, "c")
        XCTAssertEqual(DetectEngine(kind: "k", base_url: "", models: [], state: "stopped", start_cmd: nil, model_hint: nil, auto_start: nil, auto_start_reason: nil).key, "k")
        XCTAssertEqual(OwnMachineInstaller.engineKey(["kind": "k", "base_url": "", "start_cmd": "c"]), "c")
    }

    /// 新检测格式（local_models / selected_model / needs_choice / guide）解码；老格式没有这些字段也能解
    func testDecodeExtendedDetect() throws {
        let j = #"{"engines":[{"kind":"vllm","base_url":"","models":[],"state":"stopped","start_cmd":"systemctl --user start vllm","model_hint":null,"auto_start":false,"auto_start_reason":"本机有 2 个模型，请选择要用哪个","local_models":[{"name":"Qwen3-8B","path":"/data/hf/qwen3-8b","size_gb":16.4,"configured":false},{"name":"Llama-3-8B","path":"/data/hf/llama3","size_gb":15.0,"configured":false}],"selected_model":null,"needs_choice":true}],"has_nvidia":true,"gpu_info":"1× H100 (80 GB)","os":"Ubuntu 22.04","cpu_cores":64,"mem_gb":256,"disk_free_gb":500,"resources":{"gpus":[],"mem_available_gb":200},"guide":{"case":"no_weights","text":"…"}}"#
        let d = try JSONDecoder().decode(DetectResult.self, from: Data(j.utf8))
        XCTAssertEqual(d.engines.first?.local_models?.map(\.path), ["/data/hf/qwen3-8b", "/data/hf/llama3"])
        XCTAssertEqual(d.engines.first?.needs_choice, true)
        XCTAssertNil(d.engines.first?.selected_model)
        XCTAssertEqual(d.guide?.kind, "no_weights")
        let old = try JSONDecoder().decode(DetectResult.self, from: Data(detectAuto.utf8))
        XCTAssertNil(old.guide)
        XCTAssertNil(old.engines.first?.local_models)
    }

    /// 给人看的模型名：引擎报的第一个 → 自动选好的权重 → model_hint → nil
    func testModelLabel() {
        func e(_ models: [String] = [], sel: String? = nil, hint: String? = nil) -> DetectEngine {
            DetectEngine(kind: "vllm", base_url: "http://127.0.0.1:8000/v1", models: models, state: "running", start_cmd: nil, model_hint: hint,
                         auto_start: nil, auto_start_reason: nil, local_models: nil, selected_model: sel, needs_choice: nil)
        }
        XCTAssertEqual(e(["served", "b"], sel: "Qwen3-8B", hint: "h").modelLabel, "served")
        XCTAssertEqual(e(sel: "Qwen3-8B", hint: "h").modelLabel, "Qwen3-8B")
        XCTAssertEqual(e(hint: "hinted").modelLabel, "hinted")
        XCTAssertNil(e().modelLabel)
        XCTAssertEqual(enginesLinkingText("推理引擎 · qwen3-8b"), "正在接上模型（推理引擎 · qwen3-8b）…")
        XCTAssertEqual(enginesLinkingText(""), "正在接上模型…")
    }

    /// 引导：guide.case 优先；没 guide 时没引擎 = noEngine；no_weights 用有地址的引擎
    func testEnginesGuide() {
        func r(_ engines: [DetectEngine], _ g: DetectGuide?) -> DetectResult {
            DetectResult(engines: engines, has_nvidia: false, gpu_info: nil, os: "x", cpu_cores: 1, mem_gb: 1, disk_free_gb: 1, resources: nil, guide: g)
        }
        let strata = DetectEngine(kind: "strata", base_url: "http://127.0.0.1:18099/v1", models: [], state: "running", start_cmd: nil, model_hint: nil,
                                  auto_start: nil, auto_start_reason: nil, local_models: [], selected_model: nil, needs_choice: false)
        XCTAssertEqual(enginesGuide(nil), .noEngine)
        XCTAssertEqual(enginesGuide(r([], nil)), .noEngine)
        XCTAssertEqual(enginesGuide(r([], DetectGuide(kind: "no_engine", text: ""))), .noEngine)
        XCTAssertEqual(enginesGuide(r([strata], DetectGuide(kind: "no_weights", text: ""))), .noWeights(name: "推理引擎", baseURL: "http://127.0.0.1:18099/v1"))
        XCTAssertEqual(enginesGuide(r([strata], nil)), .none)
    }

    /// 手动填的地址（no_engine / no_weights / 没接上时）：models.test 参数（key 空）→ 全过（required:false 的不算）→ models.set（key 空、source_id）→ ready → 自检 ok
    @MainActor func testTestModelManualURL() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        await remote.set(outputs: scriptOutput(detect: #"{"engines":[],"has_nvidia":false,"os":"x","cpu_cores":1,"mem_gb":1,"disk_free_gb":1,"guide":{"case":"no_engine","text":"t"}}"#))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .engines }
        let bad = await m.testModel(key: "not a url", model: "x")
        XCTAssertFalse(bad.ok)
        XCTAssertEqual(fake.manualCalls, [], "不是地址不发请求")
        let r = await m.testModel(key: "http://10.0.0.9:8000/v1/", model: "my-model")
        XCTAssertTrue(r.ok, "\(r)")
        XCTAssertEqual(r.checks.map(\.name), ["普通回复", "工具调用", "结构化回复"])
        XCTAssertEqual(r.checks.first?.ms, 120)
        XCTAssertEqual(fake.manualCalls, ["models.test", "models.set"])
        let test = fake.calls("models.test")[0], set = fake.calls("models.set")[0]
        XCTAssertEqual(test["base_url"] as? String, "http://10.0.0.9:8000/v1")
        XCTAssertEqual(test["key"] as? String, "")
        XCTAssertEqual(test["model"] as? String, "my-model")
        XCTAssertEqual(set["key"] as? String, "")
        XCTAssertEqual(set["source_id"] as? String, "own-10-0-0-9-8000-v1")
        XCTAssertEqual(m.phase, .ready)
        await until { m.browser != nil }
        XCTAssertEqual(m.browser, BrowserCheck(status: .ok, reason: "Xvfb、x11vnc、websockify 都在"))
    }

    /// 没引擎「先跳过」→ 就绪页：模型一行先转圈，读 models.list.usable=false 后给入口；点入口结束首次运行并打开 web 的同一页
    @MainActor func testSkipToReadyWithoutModel() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = ["usable": false, "sources": [["id": "platform", "kind": "platform", "providers": [], "enabled": true]], "share": ["available": true]]
        await remote.set(outputs: scriptOutput(detect: detectNoEngineGPU))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .engines }
        XCTAssertEqual(m.modelReady, true, "还没跳过时不动")
        var readyStates: [Bool?] = []
        m.onEvent = { if $0.phase == .ready { readyStates.append($0.modelReady) } }
        m.continueWithoutModel()
        XCTAssertEqual(m.phase, .ready)
        XCTAssertNil(m.modelReady, "读 models.list 之前转圈")
        XCTAssertEqual(readyStates, [nil], "首次就绪通知不能先宣称模型可用")
        await until { m.modelReady != nil }
        XCTAssertEqual(m.modelReady, false)
        XCTAssertTrue(m.shareAvailable)
        XCTAssertTrue(fake.rpcCalls.contains { $0.0 == "models.list" })
        m.setupModel()
        XCTAssertEqual(fake.finished, 1)
        XCTAssertEqual(fake.routes, [ModelSetupEntry.hash])
        m.continueWithoutModel()
        XCTAssertEqual(m.phase, .ready, "不在引擎页时再点无效")
    }

    @MainActor func testSkipWithUnavailableModelListRemainsUnverified() async {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = nil
        await remote.set(outputs: scriptOutput(detect: detectNoEngineGPU))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.phase == .engines }
        m.continueWithoutModel()
        await until { m.browser != nil }
        XCTAssertNotNil(m.browser)
        XCTAssertEqual(fake.calls("models.list").count, 1)
        XCTAssertNil(m.modelReady, "读取失败不能推断没有模型")
        XCTAssertEqual(m.modelLink, .failed("连不上这台机器"))
    }

    /// 有 GPU 没引擎：先跑 --plan 给按钮；点了跑 --yes，装好后 Strata 以 running 补进检测结果，Core 接上后自动进就绪页
    @MainActor func testInstallEngine() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        await remote.set(outputs: scriptOutput(detect: detectNoEngineGPU))
        await remote.set(engine: ["plan": [enginePlanJSON], "yes": ["STEP:start:model", "==> 下载中", "STEP:done:wait"]])
        await remote.set(probes: [[#"{"data":[{"id":"qwen3-flash-next"}]}"#, "200"]])
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.enginePlan != nil }
        XCTAssertEqual(m.enginePlan?.ok, true)
        XCTAssertEqual(m.enginePlan?.buttonTitle, "安装推理引擎（约 7 分钟、占 12 GB）")
        XCTAssertFalse(await remote.calls.contains { $0.command.contains("--yes") }, "只算计划，不装")
        m.installEngine()
        await until { if case .done = m.engineInstall { return true }; return false }
        XCTAssertEqual(m.engineInstall, .done(models: ["qwen3-flash-next"]))
        XCTAssertTrue(await remote.calls.contains { $0.kind == "upload" && $0.command == OwnMachineInstaller.engineRemotePath })
        let key = OwnMachineInstaller.engineBaseURL
        XCTAssertEqual(m.engineStates[key], .running)
        XCTAssertEqual(m.detect?.engines.first { $0.key == key }?.models, ["qwen3-flash-next"])
        XCTAssertEqual(enginesGuide(m.detect), .none, "装好后不再显示没引擎的引导")
        await until { m.phase == .ready }
        XCTAssertEqual(m.phase, .ready, "装好的引擎不用再点「测试并完成」")
        XCTAssertEqual(fake.manualCalls, [])
    }

    /// 装引擎失败：旧版失败说明用于归类，能重试
    @MainActor func testInstallEngineFails() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        await remote.set(outputs: scriptOutput(detect: detectNoEngineGPU))
        await remote.set(engine: ["plan": [enginePlanJSON], "yes": ["STEP:start:model", "STEP:fail:model:磁盘写满了"]])
        await remote.fail(on: "--yes", SSHError.commandFailed(1))
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.enginePlan != nil }
        m.installEngine()
        await until { if case .failed = m.engineInstall { return true }; return false }
        XCTAssertEqual(m.engineInstall, .failed("请释放服务器上的磁盘空间后重试"))
    }

    @MainActor func testCancelledEngineInstallationReturnsToPlan() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        await remote.set(outputs: scriptOutput(detect: detectNoEngineGPU))
        await remote.set(engine: ["plan": [enginePlanJSON], "yes": ["private installer output"]])
        await remote.set(blockEngine: true)
        let m = makeModel(fake, remote)
        m.start(host: "h", port: 22, user: "u", password: "p")
        await until { m.enginePlan != nil }
        m.installEngine()
        for _ in 0..<500 where !(await remote.calls.contains { $0.command.contains("--yes") }) { try await Task.sleep(nanoseconds: 1_000_000) }
        XCTAssertEqual(m.engineInstall, .running(last: "正在准备…"))
        m.cancelEngineInstall()
        await until { m.engineInstall == .idle }
        XCTAssertEqual(m.engineInstall, .idle)
        XCTAssertEqual(m.enginePlan?.ok, true)
    }

    func testEnginePlanAndModelSetupParsing() {
        XCTAssertNil(EnginePlan.parse(["STEP:start:detect", "乱码"]))
        let p = EnginePlan.parse(["  显卡：1 张", #"{"ok":false,"model":"","download_gb":0,"minutes":0,"class":"gpu_unsupported","reason":"没检测到 NVIDIA 显卡","next":"raw command"}"#])
        XCTAssertEqual(p?.ok, false)
        XCTAssertEqual(p?.reason, "这台服务器没有支持的显卡，请选择其他模型来源")
        let kind = EnginePlan.failureClass(#"FAILURE:{"class":"disk","next":"raw command"}"#)
        XCTAssertEqual(kind, "disk")
        XCTAssertEqual(EnginePlan.failureText(kind, detail: "raw log"), "请释放服务器上的磁盘空间后重试")
        XCTAssertEqual(EnginePlan.parse([#"{"ok":true,"download_gb":2.5,"minutes":3}"#])?.buttonTitle, "安装推理引擎（约 3 分钟、占 2.5 GB）")
        XCTAssertEqual(EnginePlan.parse([#"{"ok":true,"label":"Qwen","disk_need_gb":72,"text":"raw command"}"#])?.text,
                       "安装模型 Qwen。 需 72 GB 可用磁盘空间。")
        XCTAssertEqual(EnginePlan.progressText(#"PROGRESS:{"stage":"model","done_gb":12.3,"total_gb":69,"mbps":17.2,"eta_min":41,"text":"raw output"}"#),
                       "已下载 12.3 / 69 GB · 17.2 MB/s · 还需约 41 分钟")
        XCTAssertNil(EnginePlan.progressText(#"PROGRESS:{"text":"raw output"}"#))
        XCTAssertNil(EnginePlan.progressText("STEP:start:model"))
        XCTAssertNil(EnginePlan.progressText("PROGRESS:乱码"))
        XCTAssertEqual(OwnMachineInstaller.stepFailure("STEP:fail:wait:等了 1200s 引擎还没响应"), "等了 1200s 引擎还没响应")
        XCTAssertNil(OwnMachineInstaller.stepFailure("STEP:done:wait"))
        XCTAssertNil(OwnMachineInstaller.stepFailure("STEP:fail:wait:"))
        // 旧 Core 没有 usable：按来源行算
        XCTAssertEqual(ModelSetupEntry.read(["usable": true]).usable, true)
        XCTAssertEqual(ModelSetupEntry.read(["sources": [["kind": "platform", "providers": [], "enabled": true]]]).usable, false)
        XCTAssertEqual(ModelSetupEntry.read(["sources": [["kind": "share", "state": "revoked", "enabled": true]]]).usable, false)
        XCTAssertEqual(ModelSetupEntry.read(["sources": [["kind": "share", "state": "daily_limit", "enabled": true]]]).usable, true)
        XCTAssertEqual(ModelSetupEntry.read(["sources": [["kind": "user", "enabled": true, "unreadable": true]]]).usable, false)
        XCTAssertEqual(ModelSetupEntry.read([:]).share, false)
        XCTAssertEqual(ModelSetupEntry.hash, "#/settings?p=model&s=new", "同 web lib/modelSetup.ts SETUP_ROUTE")
    }
    /// T-324：装到一半记下服务器和步骤（不记密码），装好清掉；表单预填的写法
    @MainActor func testPendingRememberedUntilInstalled() async throws {
        let d = UserDefaults(suiteName: "pam-test-pending-\(UUID().uuidString)")!
        XCTAssertEqual(OwnMachinePending(host: "h", port: 2222, user: "ubuntu", step: 3).serverText, "ubuntu@h:2222")
        XCTAssertEqual(OwnMachinePending(host: "h", port: 22, user: nil, step: 0).serverText, "h")
        let m = makeModel(FakeDeps(), MockRemote(), MockRelay([.success(.expired)]))
        m.pendingDefaults = d
        m.start(host: "h", port: 22, user: "u", password: "secret-pw")
        await until { m.error != nil }
        let p = OwnMachinePending.load(d)
        XCTAssertEqual(p?.host, "h"); XCTAssertEqual(p?.user, "u"); XCTAssertEqual(p?.step, 4)
        XCTAssertFalse(String(describing: d.dictionaryRepresentation()).contains("secret-pw"))
        m.forgetPending()
        XCTAssertNil(OwnMachinePending.load(d))
    }
}

let detectNoEngineGPU = #"{"engines":[],"has_nvidia":true,"gpu_info":"A10","os":"Ubuntu 22.04","cpu_cores":16,"mem_gb":64,"disk_free_gb":500,"guide":{"case":"no_engine","text":"t"}}"#
let enginePlanJSON = #"{"ok":true,"model":"qwen3-flash-next-q2","label":"Qwen3.8-Flash-Next（Q2）","download_gb":12,"minutes":7,"gpu":"NVIDIA A10","gpu_count":1,"vram_gb":22,"disk_free_gb":500,"port":18099,"already_running":false,"reason":""}"#
