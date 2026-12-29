// OwnMachineInstaller 单元测试：假 SSH / 假中继 / 假 App（脚本输出经真的 InstallProgressParser），验证 0…5 步进度、接入码流程、claim 只走 stdin、root 空 sudo 行、
// 密码可不填 / user、port 没写（密钥登录）、错误 code + 中文说明、启动引擎（start_cmd + 探 /models）、finish 释放连接。
// 跑法：bash macos/scripts/test_own_machine.sh（不需要 Xcode / 真 SSH / 网络）
import XCTest
@testable import PamMac

// MARK: 假远端

actor MockRemote: OwnMachineRemote {
    struct Call: Sendable { let kind: String; let command: String; let stdinLines: [String] }
    var calls: [Call] = []
    var outputs: [String] = scriptOutput()  // 安装命令 stdout 的行
    var stderrLines: [String] = []
    var failOn: (String, Error)? = nil  // command 包含这个子串时抛这个错
    var probes: [[String]] = []         // 每次 curl 探 /models 的输出（用完后一直回 503）
    var coreUp = true                   // curl 探 127.0.0.1:18820/v1/health 回 200
    var blockInstall = false            // 安装命令挂住，直到 release()
    var engineLines: [String: [String]] = [:]  // install_engine.sh 的 stdout："plan" / "yes"
    private var gate: CheckedContinuation<Void, Never>?
    // 后台安装：安装命令只回 bg（BG:started），输出和退出码在 --poll 里给
    var bg = "BG:started:nohup"
    var exitCode = 0
    var dead = false            // 输出给完后报 BG:dead
    var dropAtPoll = -1         // 第几次 poll 时 ssh 断开（之后再断 dropsAfter 次才连回来）
    var dropsAfter = 2
    private var drops = 0
    var launches = 0
    var polls = 0
    var blockEngine = false     // install_engine.sh --yes 挂住，直到取消命令来了
    private var engineGate: CheckedContinuation<Void, Never>?

    func set(outputs: [String], stderr: [String] = []) { self.outputs = outputs; stderrLines = stderr }
    func set(probes: [[String]]) { self.probes = probes }
    func set(coreUp: Bool) { self.coreUp = coreUp }
    func fail(on s: String, _ e: Error) { failOn = (s, e) }
    func block() { blockInstall = true }
    func set(engine: [String: [String]]) { engineLines = engine }
    func release() { gate?.resume(); gate = nil; blockInstall = false }
    func set(bg: String) { self.bg = bg }
    func set(dead: Bool) { self.dead = dead }
    func set(dropAtPoll: Int) { self.dropAtPoll = dropAtPoll }
    func reconnect() { drops = 0; dropAtPoll = -1 }
    func set(blockEngine: Bool) { self.blockEngine = blockEngine }

    func exec(_ conn: SSHConnection, command: String, stdinLines: [String],
              onOutput: @escaping @Sendable (String) -> Void, onError: @escaping @Sendable (String) -> Void) async throws -> Int {
        if drops > 0 { drops -= 1; throw SSHError.hostUnreachable }
        calls.append(Call(kind: "exec", command: command, stdinLines: stdinLines))
        let install = command.contains("--join")
        if install, blockInstall { await withCheckedContinuation { gate = $0 } }
        if install {
            launches += 1
            // 脚本失败（退出码 n）在后台那一份里发生：轮询时报 BG:exit:n
            if let (s, e) = failOn, command.contains(s), case SSHError.commandFailed(let n) = e { exitCode = n }
            onOutput(bg)
            return 0
        }
        if command.contains("--poll") {
            polls += 1
            if polls == dropAtPoll { drops = dropsAfter; throw SSHError.commandFailed(255) }
            let seen = Int(command.split(separator: " ").drop(while: { $0 != "--poll" }).dropFirst().first.map(String.init)?
                .trimmingCharacters(in: CharacterSet(charactersIn: ";")) ?? "0") ?? 0
            let log = outputs + stderrLines  // 后台安装 stdout、stderr 都进 log
            log.dropFirst(seen).forEach(onOutput)
            onOutput(dead ? "BG:dead" : "BG:exit:\(exitCode)")
            return 0
        }
        if command == OwnMachineInstaller.engineCancelCommand { engineGate?.resume(); engineGate = nil; return 0 }
        if command.contains("pam_install_engine.sh") {
            (engineLines[command.contains("--plan") ? "plan" : "yes"] ?? []).forEach(onOutput)
            if command.contains("--yes"), blockEngine {
                await withCheckedContinuation { engineGate = $0 }
                throw SSHError.commandFailed(143)  // 被取消命令按组停掉
            }
        }
        if command == OwnMachineInstaller.coreHealthCommand { [#"{"ok":true}"#, coreUp ? "200" : "000"].forEach(onOutput) }
        else if command.hasPrefix("curl") { (probes.isEmpty ? ["", "503"] : probes.removeFirst()).forEach(onOutput) }
        if let (s, e) = failOn, command.contains(s) { throw e }
        return 0
    }

    func upload(_ conn: SSHConnection, data: Data, remotePath: String) async throws {
        calls.append(Call(kind: "upload", command: remotePath, stdinLines: []))
    }
}

// MARK: 假中继

final class MockRelay: OwnMachineRelay, @unchecked Sendable {
    let baseURL = "https://relay.example"
    var joinResult: Result<String, Error> = .success("J-1a2b3c4d")
    var waits: [Result<RelayWait, Error>]
    private(set) var waitCodes: [String] = []
    private let lock = NSLock()
    init(_ waits: [Result<RelayWait, Error>] = [.success(.ready(hostId: "aal55j3xb57m755l", corePub: "cHVi"))]) { self.waits = waits }
    func join() async throws -> String { try joinResult.get() }
    func wait(code: String) async throws -> RelayWait {
        let r: Result<RelayWait, Error> = lock.withLock { waitCodes.append(code); return waits.isEmpty ? .success(.pending) : waits.removeFirst() }
        return try r.get()
    }
}

// MARK: 假 App

actor MockHost: OwnMachineHost {
    var events: [OwnMachineProgress] = []
    func ownMachine(_ p: OwnMachineProgress) async { events.append(p) }
    var online: OwnMachinePairing? { events.last(where: { $0.online != nil })?.online }
    var errors: [String] { events.compactMap(\.error) }
    var codes: [String] { events.compactMap(\.code) }
}

let testClaim = "CLAIM_SECRET_0123456789abcdefghijklmnopqrs"
let detectJSON = #"{"engines":[{"kind":"strata","base_url":"http://127.0.0.1:18099/v1","models":["qwen3-8b"],"state":"running"}],"has_nvidia":true,"gpu_info":"H100","os":"Ubuntu 22.04","cpu_cores":128,"mem_gb":400,"disk_free_gb":802}"#
let detectWithStart = #"{"engines":[{"kind":"vllm","base_url":"http://127.0.0.1:8000/v1","models":[],"state":"stopped","start_cmd":"vllm serve 'Qwen/Qwen3-8B'"}],"os":"Ubuntu 22.04"}"#
let scriptIDs = ["preflight", "download", "install", "detect", "register", "start"]
/// 脚本完整输出（proto/CONTRACT.md「一键安装」）：6 个 id 各 start/done 一次，DETECT_RESULT 在 detect 步里
func scriptOutput(detect: String? = #"{"engines":[]}"#, skip: Set<String> = []) -> [String] {
    scriptIDs.filter { !skip.contains($0) }.flatMap { id -> [String] in
        id == "detect" ? ["STEP:start:detect"] + (detect.map { ["DETECT_RESULT:" + b64($0)] } ?? []) + ["STEP:done:detect"]
                       : ["STEP:start:\(id)", "STEP:done:\(id)"]
    }
}
@Sendable func fakeScript() async throws -> Data { Data("#!/bin/bash\necho hi\n".utf8) }
func b64(_ s: String) -> String { Data(s.utf8).base64EncodedString() }

func makeInstaller(_ host: MockHost, _ remote: MockRemote, _ relay: MockRelay,
                   deadline: TimeInterval = 5, engineDeadline: TimeInterval = 5, reconnectDeadline: TimeInterval = 5) -> OwnMachineInstaller {
    OwnMachineInstaller(host: host, remote: remote, relay: relay, script: fakeScript, claimGen: { testClaim },
                        waitDeadline: deadline, retryDelayNs: 1_000_000, enginePollNs: 1_000_000, engineDeadline: engineDeadline,
                        pollNs: 1_000_000, reconnectDeadline: reconnectDeadline)
}

class OwnMachineInstallerTests: XCTestCase {

    /// 完整成功：step 0…5 都推到 done、按顺序不倒退、label 对上；只有第 5 步 done 带 detectResult 和 online（claim 登录交给页面）
    func testHappyPathProgress() async throws {
        let remote = MockRemote(), host = MockHost(), relay = MockRelay()
        await remote.set(outputs: ["  一些普通输出"] + scriptOutput(detect: detectJSON))
        let p = try await makeInstaller(host, remote, relay).start(host: "10.0.0.5", port: 2222, user: "ubuntu", password: "pw")
        XCTAssertEqual(p.hostId, "aal55j3xb57m755l")
        XCTAssertEqual(p.entryURL, "https://relay.example/h/aal55j3xb57m755l")
        XCTAssertEqual(relay.waitCodes, ["J-1a2b3c4d"])

        let ev = await host.events
        XCTAssertTrue(ev.allSatisfy { $0.total == 6 && $0.error == nil && $0.code == nil && $0.label == OwnMachineInstaller.steps[$0.step] })
        XCTAssertTrue(zip(ev, ev.dropFirst()).allSatisfy { $0.step <= $1.step }, "不倒退：\(ev.map(\.step))")
        let done = ev.filter { $0.state == "done" }.map(\.step)
        XCTAssertEqual(done, [0, 1, 2, 3, 4, 5], "每步都 done 一次：\(done)")
        XCTAssertTrue(ev.dropLast().allSatisfy { $0.detectResult == nil && $0.online == nil })
        XCTAssertEqual(ev.last?.step, 5)
        XCTAssertEqual(ev.last?.state, "done")
        XCTAssertEqual(ev.last?.detectResult, detectJSON)
        XCTAssertEqual(await remote.calls.filter { $0.command == OwnMachineInstaller.coreHealthCommand }.count, 0, "脚本 start done 了就不再自己探")
        XCTAssertEqual(ev.last?.online, OwnMachinePairing(hostId: "aal55j3xb57m755l", corePub: "cHVi", relayURL: "https://relay.example", claim: testClaim))
        XCTAssertEqual(p, ev.last?.online)
    }

    /// 第 0 步在 ssh 连上、上传完脚本后就 done，早于脚本任何步骤
    func testStepZeroDoneAfterConnect() async throws {
        let host = MockHost()
        _ = try await makeInstaller(host, MockRemote(), MockRelay()).start(host: "h", port: 22, user: "u", password: "p")
        let ev = await host.events
        XCTAssertEqual(ev.first, OwnMachineProgress(step: 0, label: "连接服务器"))
        XCTAssertEqual(ev.dropFirst().first, OwnMachineProgress(step: 0, label: "连接服务器", state: "done"))
    }

    /// 没有 DETECT_RESULT：第 5 步不能算完成，报错
    func testNoDetectFails() async throws {
        let remote = MockRemote(), host = MockHost()
        await remote.set(outputs: scriptOutput(detect: nil))
        do { _ = try await makeInstaller(host, remote, MockRelay()).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") } catch {}
        let last = await host.events.last
        XCTAssertEqual(last?.state, "error")
        XCTAssertEqual(last?.code, "commandFailed")
        XCTAssertNil(last?.detectResult)
    }

    /// 脚本没报 start done（输出被截断等）：原生自己探 18820
    func testProbesHealthWhenScriptDidNot() async throws {
        let remote = MockRemote()
        await remote.set(outputs: scriptOutput(detect: detectJSON, skip: ["start"]))
        let host = MockHost()
        _ = try await makeInstaller(host, remote, MockRelay()).start(host: "h", port: 22, user: "u", password: "p")
        XCTAssertEqual(await remote.calls.filter { $0.command == OwnMachineInstaller.coreHealthCommand }.count, 1)
    }

    /// 安全：claim、密码都不进任何 command 参数；非 root 时安装命令 stdin 第 1 行 sudo 密码、第 2 行 claim
    func testClaimOnlyInStdin() async throws {
        let remote = MockRemote(), host = MockHost()
        let pw = "S3cret-Passw0rd"
        _ = try await makeInstaller(host, remote, MockRelay()).start(host: "h", port: 22, user: "ubuntu", password: pw)
        let calls = await remote.calls
        XCTAssertEqual(calls.map(\.kind), ["exec", "upload", "exec", "exec"])
        for c in calls {
            XCTAssertFalse(c.command.contains(testClaim), "claim 出现在 command：\(c.command)")
            XCTAssertFalse(c.command.contains(pw), "密码出现在 command：\(c.command)")
        }
        XCTAssertEqual(calls[0].stdinLines, [], "试连不带 stdin")
        XCTAssertEqual(calls[1].command, "/tmp/pam_install.sh")
        XCTAssertEqual(calls[2].command, "bash /tmp/pam_install.sh --join J-1a2b3c4d --secrets-stdin --background")
        XCTAssertEqual(calls[2].stdinLines, [pw, testClaim])
        XCTAssertEqual(calls[3].command, OwnMachineInstaller.pollCommand(seen: 0))
        XCTAssertEqual(calls[3].stdinLines, [], "看进度不带密钥")
    }

    /// root：stdin 第 1 行留空（脚本不调 sudo）
    func testRootSendsEmptySudoLine() async throws {
        let remote = MockRemote(), host = MockHost()
        _ = try await makeInstaller(host, remote, MockRelay()).start(host: "h", port: 22, user: "root", password: "rootpw")
        let install = await remote.calls.first { $0.command.contains("--join") }
        XCTAssertEqual(install?.stdinLines ?? [], ["", testClaim])
    }

    /// SSH 错误：停在第 1 步，error 中文、code 用 SSHError 的名字，不往下走
    func testSSHErrorsTranslated() async throws {
        let cases: [(SSHError, String)] = [(.authFailed, "密码不对"), (.hostUnreachable, "连不上服务器"),
                                           (.hostFingerprintMismatch, "服务器身份已变化。请核对服务器后再继续。"), (.permissionDenied, "管理员权限"), (.needPassword, "请填密码")]
        for (e, want) in cases {
            let remote = MockRemote(), host = MockHost(), relay = MockRelay()
            await remote.fail(on: "true", e)
            do { _ = try await makeInstaller(host, remote, relay).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛 \(e)") }
            catch { XCTAssertEqual(error as? SSHError, e) }
            let errs = await host.errors
            XCTAssertEqual(errs.count, 1)
            XCTAssertTrue(errs.first?.contains(want) ?? false, "\(e) → \(errs)")
            XCTAssertEqual(await host.codes, ["\(e)"])
            XCTAssertEqual(await host.events.last?.step, 0)
            XCTAssertEqual(await host.events.last?.state, "error")
            XCTAssertEqual(await remote.calls.count, 1, "试连失败后不上传")
            XCTAssertTrue(relay.waitCodes.isEmpty)
        }
    }

    /// 脚本中途失败：停在 parser 给的那一步，code=commandFailed，诊断保留退出码和 STEP:fail 原因，页面只给操作提示；不去等 /wait
    func testScriptFailureNamesStep() async throws {
        let remote = MockRemote(), host = MockHost(), relay = MockRelay()
        await remote.set(outputs: ["STEP:start:preflight", "STEP:done:preflight", "STEP:start:download", "STEP:fail:download:git clone 失败"],
                         stderr: ["fatal: could not read Username"])
        await remote.fail(on: "--join", SSHError.commandFailed(3))
        do { _ = try await makeInstaller(host, remote, relay).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") }
        catch { XCTAssertEqual(error as? OwnMachineInstaller.ScriptFailed, .init(exit: 3, detail: "git clone 失败")) }
        let last = await host.events.last
        XCTAssertEqual(last?.step, 2)
        XCTAssertEqual(last?.label, "下载 Familiar")
        XCTAssertEqual(last?.state, "error")
        XCTAssertEqual(last?.code, "commandFailed")
        let msg = last?.error ?? ""
        XCTAssertEqual(msg, "服务器未能完成安装，请重试")
        XCTAssertTrue(relay.waitCodes.isEmpty)
    }

    // MARK: 后台安装：轮询、断线重连、重试接上

    func testParsePoll() {
        func eq(_ a: ([String], BgStatus, Int?), _ b: ([String], BgStatus), next: Int? = nil, line: Int = #line) {
            XCTAssertEqual(a.0, b.0, line: line); XCTAssertEqual(a.1, b.1, line: line); XCTAssertEqual(a.2, next, line: line)
        }
        // --poll2：下次起点由脚本给，客户端不自己数行
        eq(OwnMachineInstaller.parsePoll(["a", "BG:running:7"]), (["a"], .running), next: 7)
        eq(OwnMachineInstaller.parsePoll(["BG:exit:3:12"]), ([], .exit(3)), next: 12)
        eq(OwnMachineInstaller.parsePoll(["a", "b", "BG:running"]), (["a", "b"], .running))
        eq(OwnMachineInstaller.parsePoll(["STEP:done:start", "BG:exit:0"]), (["STEP:done:start"], .exit(0)))
        eq(OwnMachineInstaller.parsePoll(["BG:exit:3"]), ([], .exit(3)))
        eq(OwnMachineInstaller.parsePoll(["BG:dead"]), ([], .dead))
        eq(OwnMachineInstaller.parsePoll(["BG:none"]), ([], .none))
        eq(OwnMachineInstaller.parsePoll(["a", "b"]), ([], .running))  // 没有状态行：这次的行不算
        XCTAssertEqual(OwnMachineInstaller.pollCommand(seen: 12),
                       #"f=~/.pam-own/install-run/install_core.sh; if [ -f "$f" ]; then bash "$f" --poll2 12 2>/dev/null || bash "$f" --poll 12; else echo BG:none; fi"#)
        XCTAssertTrue(OwnMachineInstaller.connectionLost(SSHError.commandFailed(255)))
        XCTAssertTrue(OwnMachineInstaller.connectionLost(SSHError.hostUnreachable))
        XCTAssertFalse(OwnMachineInstaller.connectionLost(SSHError.commandFailed(1)))
        XCTAssertFalse(OwnMachineInstaller.connectionLost(SSHError.authFailed))
    }

    /// ssh 断了：安装只交出去一次，这边推一次 reconnecting、连回来接着看，步骤不重复不倒退
    func testDroppedConnectionKeepsPolling() async throws {
        let remote = MockRemote(), host = MockHost()
        await remote.set(dropAtPoll: 1)
        _ = try await makeInstaller(host, remote, MockRelay()).start(host: "h", port: 22, user: "u", password: "p")
        XCTAssertEqual(await remote.launches, 1)
        let ev = await host.events
        XCTAssertEqual(ev.filter(\.reconnecting).count, 1)
        if let i = ev.firstIndex(where: \.reconnecting) { XCTAssertFalse(ev[i + 1].reconnecting) }
        XCTAssertEqual(ev.filter { $0.state == "done" }.map(\.step), [0, 1, 2, 3, 4, 5])
        XCTAssertTrue(zip(ev, ev.dropFirst()).allSatisfy { $0.step <= $1.step })
    }

    /// 一直连不回来：报连不上，但留着这次的接入码和 claim；连回来点重试接上同一次安装（不再申请接入码）
    func testRetryAfterLostConnectionReattaches() async throws {
        let remote = MockRemote(), host = MockHost(), relay = MockRelay()
        await remote.set(dropAtPoll: 1)
        let inst = makeInstaller(host, remote, relay, reconnectDeadline: 0)
        do { _ = try await inst.start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") }
        catch { XCTAssertEqual(error as? SSHError, .hostUnreachable) }
        XCTAssertEqual(await host.codes.last, "hostUnreachable")
        XCTAssertEqual(await inst.inFlight?.code, "J-1a2b3c4d")
        relay.joinResult = .failure(InstallFailure.relay("不该再申请"))
        await remote.reconnect()
        await remote.set(bg: "BG:attached")
        let p = try await inst.start(host: "h", port: 22, user: "u", password: "p")
        XCTAssertEqual(p.claim, testClaim)
        XCTAssertEqual(await remote.launches, 2)
        XCTAssertNil(await inst.inFlight, "装好了就清掉")
    }

    /// 后台进程没了也没写退出码：报错、不留接入码（下次换新码，脚本按续装记录接着装）
    func testDeadBackgroundRunFails() async throws {
        let remote = MockRemote(), host = MockHost()
        await remote.set(outputs: Array(scriptOutput().prefix(5)))
        await remote.set(dead: true)
        let inst = makeInstaller(host, remote, MockRelay())
        do { _ = try await inst.start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") } catch {}
        XCTAssertEqual(await host.codes.last, "commandFailed")
        XCTAssertEqual(await host.events.last?.step, 3)
        XCTAssertNil(await inst.inFlight)
    }

    /// 服务器没回 BG:started / BG:attached：不去轮询
    func testBackgroundLaunchRefused() async throws {
        let remote = MockRemote(), host = MockHost()
        await remote.set(bg: "bash: something odd")
        do { _ = try await makeInstaller(host, remote, MockRelay()).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") } catch {}
        XCTAssertEqual(await remote.polls, 0)
    }

    /// 装引擎可以取消：停这边的 ssh，再到那台机器上按进程组停掉脚本；向上层传递取消状态
    func testEngineInstallCancel() async throws {
        let remote = MockRemote(), host = MockHost()
        let inst = OwnMachineInstaller(host: host, remote: remote, relay: MockRelay(), script: fakeScript, engineScript: fakeScript, claimGen: { testClaim },
                                       retryDelayNs: 1_000_000, enginePollNs: 1_000_000, pollNs: 1_000_000)
        _ = try await inst.start(host: "h", port: 22, user: "u", password: "p")
        await remote.set(blockEngine: true)
        let t = Task { try await inst.installEngine(onLine: { _ in }) }
        for _ in 0..<500 where !(await remote.calls.contains { $0.command.contains("--yes") }) { try await Task.sleep(nanoseconds: 1_000_000) }
        let yes = await remote.calls.first { $0.command.contains("--yes") }?.command
        XCTAssertEqual(yes, OwnMachineInstaller.engineInstallCommand)
        XCTAssertTrue(yes?.hasPrefix("echo $$ > /tmp/pam_install_engine.pid; exec bash ") ?? false)
        await inst.cancelEngineInstall()
        do { _ = try await t.value; XCTFail("应抛") }
        catch { XCTAssertTrue(error is CancellationError) }
        XCTAssertTrue(await remote.calls.contains { $0.command == OwnMachineInstaller.engineCancelCommand })
        XCTAssertTrue(OwnMachineInstaller.engineCancelCommand.contains(#"kill -TERM -- "-$p""#))
    }

    /// 脚本跑完但 18820 一直不通：停在「注册中继」报 Core 没起来，不去等 /wait
    func testCoreNotHealthy() async throws {
        let remote = MockRemote(), host = MockHost(), relay = MockRelay()
        await remote.set(coreUp: false)
        await remote.set(outputs: scriptOutput(detect: detectJSON, skip: ["start"]))
        do { _ = try await makeInstaller(host, remote, relay).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") } catch {}
        let last = await host.events.last
        XCTAssertEqual(last?.step, 4)
        XCTAssertEqual(last?.code, "commandFailed")
        XCTAssertEqual(last?.error, "服务器上的 Familiar 未能启动，请查看运行日志后重试")
        XCTAssertEqual(await remote.calls.filter { $0.command == OwnMachineInstaller.coreHealthCommand }.count, OwnMachineInstaller.healthTries)
        XCTAssertTrue(relay.waitCodes.isEmpty)
    }

    /// /wait：pending、网络错误都接着等，ready 才往下走
    func testWaitRetriesUntilReady() async throws {
        struct Net: Error {}
        let relay = MockRelay([.success(.pending), .failure(Net()), .success(.pending), .success(.ready(hostId: "olgw5bbcyqd7w3ij", corePub: "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE"))])
        let host = MockHost()
        let p = try await makeInstaller(host, MockRemote(), relay).start(host: "h", port: 22, user: "u", password: "p")
        XCTAssertEqual(p.hostId, "olgw5bbcyqd7w3ij")
        XCTAssertEqual(relay.waitCodes.count, 4)
    }

    /// /wait：接入码过期 / 一直 pending 到超时，都停在「注册中继」
    func testWaitExpiredAndTimeout() async throws {
        do {
            let host = MockHost()
            do { _ = try await makeInstaller(host, MockRemote(), MockRelay([.success(.expired)])).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") } catch {}
            XCTAssertTrue((await host.errors.first ?? "").contains("过期"))
            XCTAssertEqual(await host.events.last?.step, 4)
        }
        do {
            let host = MockHost()
            do { _ = try await makeInstaller(host, MockRemote(), MockRelay([]), deadline: 0.05).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") }
            catch { XCTAssertEqual(error as? InstallFailure, .timeout) }
            XCTAssertTrue((await host.errors.first ?? "").contains("没连上 Familiar 通道"))
            XCTAssertNil(await host.online)
        }
    }

    /// /join 失败 / 返回格式不对的接入码（防命令注入）
    func testJoinFailures() async throws {
        let host = MockHost(), relay = MockRelay()
        relay.joinResult = .failure(InstallFailure.relay("没能获取加入码，请稍后重试"))
        do { _ = try await makeInstaller(host, MockRemote(), relay).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") } catch {}
        XCTAssertEqual(await host.errors, ["没能获取加入码，请稍后重试"])
        XCTAssertEqual(await host.codes, ["relayFailed"])

        let host2 = MockHost(), relay2 = MockRelay(), remote2 = MockRemote()
        relay2.joinResult = .success("J-1234; rm -rf /")
        do { _ = try await makeInstaller(host2, remote2, relay2).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") } catch {}
        XCTAssertFalse(await remote2.calls.contains { $0.command.contains("rm -rf") })
    }

    /// 同一时间只能装一台：第二次 start 报 busy，第一次不受影响
    func testSecondStartIsBusy() async throws {
        let remote = MockRemote(), host = MockHost()
        await remote.block()
        let inst = makeInstaller(host, remote, MockRelay())
        let first = Task { try await inst.start(host: "h", port: 22, user: "u", password: "p") }
        for _ in 0..<200 where !(await remote.calls.contains { $0.command.contains("--join") }) { try await Task.sleep(nanoseconds: 1_000_000) }
        XCTAssertTrue(await inst.isRunning)
        do { _ = try await inst.start(host: "h2", port: 22, user: "u", password: "p"); XCTFail("应 busy") }
        catch { XCTAssertEqual(error as? InstallFailure, .busy) }
        await remote.release()
        let p = try await first.value
        XCTAssertEqual(p.hostId, "aal55j3xb57m755l")
        XCTAssertFalse(await inst.isRunning)
    }

    /// 输入校验：空主机、以 - 开头的主机名 / 用户名（防被 ssh 当参数）、空的用户名（没写应传 nil）、端口越界、密码带换行
    func testBadInput() async throws {
        let cases: [(String, Int?, String?, String)] = [("", 22, "root", "p"), ("-oProxyCommand=x", 22, "root", "p"), ("h", 22, "", "p"),
                                                        ("h", 22, "-oX", "p"), ("h", 0, "root", "p"), ("h", 70000, nil, "p"), ("h", nil, "root", "a\nb")]
        for (h, port, u, pw) in cases {
            let host = MockHost(), remote = MockRemote()
            do { _ = try await makeInstaller(host, remote, MockRelay()).start(host: h, port: port, user: u, password: pw); XCTFail("应抛") } catch {}
            XCTAssertTrue(await remote.calls.isEmpty, "\(h)/\(u ?? "nil") 不该连")
            XCTAssertEqual(await host.codes, ["badInput"])
        }
    }

    /// 密码可不填（用这台 Mac 的密钥登录）；user / port 没写就原样交给 ssh（nil）。sudo 一行：没填密码是空行（脚本只试免密 sudo）；
    /// user 没写拿不准是不是 root，按非 root 给密码
    func testKeyLoginWithoutPasswordOrUser() async throws {
        final class Conns: @unchecked Sendable { var seen: [SSHConnection] = [] }
        struct Spy: OwnMachineRemote {
            let inner: MockRemote, conns: Conns
            func exec(_ conn: SSHConnection, command: String, stdinLines: [String],
                      onOutput: @escaping @Sendable (String) -> Void, onError: @escaping @Sendable (String) -> Void) async throws -> Int {
                conns.seen.append(conn)
                return try await inner.exec(conn, command: command, stdinLines: stdinLines, onOutput: onOutput, onError: onError)
            }
            func upload(_ conn: SSHConnection, data: Data, remotePath: String) async throws { try await inner.upload(conn, data: data, remotePath: remotePath) }
        }
        let remote = MockRemote(), conns = Conns()
        let inst = OwnMachineInstaller(host: MockHost(), remote: Spy(inner: remote, conns: conns), relay: MockRelay(), script: fakeScript, claimGen: { testClaim },
                                       waitDeadline: 5, retryDelayNs: 1_000_000, enginePollNs: 1_000_000, engineDeadline: 5)
        _ = try await inst.start(host: "mybox", port: nil, user: nil, password: "")
        XCTAssertEqual(conns.seen.first?.host, "mybox")
        XCTAssertNil(conns.seen.first?.port)
        XCTAssertNil(conns.seen.first?.user)
        XCTAssertEqual(conns.seen.first?.password, "")
        let install = await remote.calls.first { $0.command.contains("--join") }
        XCTAssertEqual(install?.stdinLines ?? [], ["", testClaim])

        XCTAssertEqual(OwnMachineInstaller.secretLines(user: nil, password: "pw", claim: "c"), ["pw", "c"], "user 没写：按非 root")
        XCTAssertEqual(OwnMachineInstaller.secretLines(user: "ubuntu", password: "", claim: "c"), ["", "c"])
        XCTAssertEqual(OwnMachineInstaller.secretLines(user: "root", password: "pw", claim: "c"), ["", "c"])
        XCTAssertEqual(OwnMachineInstaller.code(SSHError.needPassword), "needPassword")
    }

    /// 启动引擎：按 key 找 start_cmd、后台跑、curl 探 /models 到 200，返回模型 id；finish 后连接释放
    func testStartEngine() async throws {
        let remote = MockRemote(), host = MockHost()
        await remote.set(outputs: scriptOutput(detect: detectWithStart))
        await remote.set(probes: [["", "000"], [#"{"object":"list","data":[{"id":"Qwen/Qwen3-8B"}]}"#, "200"]])
        let inst = makeInstaller(host, remote, MockRelay())
        _ = try await inst.start(host: "h", port: 22, user: "u", password: "pw")
        XCTAssertTrue(await inst.hasConnection, "装完连接留着")
        let models = try await inst.startEngine(key: "http://127.0.0.1:8000/v1")
        XCTAssertEqual(models, ["Qwen/Qwen3-8B"])

        let cmds = await remote.calls.map(\.command)
        let wantStart = "nohup sh -c " + OwnMachineInstaller.shellQuote("vllm serve 'Qwen/Qwen3-8B'") + " >>/tmp/pam_engine.log 2>&1 </dev/null &"
        XCTAssertTrue(cmds.contains(wantStart), "\(cmds)")
        XCTAssertEqual(cmds.filter { $0.hasPrefix("curl") && $0.contains("/models") }.count, 2)
        XCTAssertTrue(cmds.contains { $0.hasPrefix("curl") && $0.contains("'http://127.0.0.1:8000/v1/models'") }, "\(cmds)")

        XCTAssertNotNil(await inst.last?.online)
        await inst.finish()
        XCTAssertFalse(await inst.hasConnection)
        XCTAssertNil(await inst.last?.online, "finish 后不再留 claim")
        do { _ = try await inst.startEngine(key: "http://127.0.0.1:8000/v1"); XCTFail("连接已释放应抛") } catch {}
        XCTAssertEqual(await host.codes.last, "engineStartFailed")
    }

    /// 启动引擎失败：找不到引擎 / 没有 start_cmd / 没地址 / 一直不 200 —— code=engineStartFailed，连接保留可重试
    func testStartEngineFailures() async throws {
        let remote = MockRemote(), host = MockHost()
        let det = #"{"engines":[{"kind":"ollama","base_url":"http://127.0.0.1:11434/v1","models":[],"state":"stopped"},{"kind":"vllm","base_url":"http://127.0.0.1:8000/v1","models":[],"state":"stopped","start_cmd":"vllm serve x"},{"kind":"sglang","base_url":"","models":[],"state":"stopped","start_cmd":"sglang run"}]}"#
        await remote.set(outputs: scriptOutput(detect: det))
        let inst = makeInstaller(host, remote, MockRelay(), engineDeadline: 0.05)
        _ = try await inst.start(host: "h", port: 22, user: "u", password: "pw")
        for (k, want) in [("http://nope/v1", "没有这个引擎"), ("http://127.0.0.1:11434/v1", "手动启动"), ("sglang run", "缺少引擎地址"),
                          ("http://127.0.0.1:8000/v1", "没响应")] {
            do { _ = try await inst.startEngine(key: k); XCTFail("应抛 \(k)") } catch {}
            let last = await host.events.last
            XCTAssertTrue(last?.error?.contains(want) ?? false, "\(k) → \(last?.error ?? "")")
            XCTAssertEqual(last?.code, "engineStartFailed")
        }
        XCTAssertTrue(await inst.hasConnection, "失败不释放连接，可以再试")
    }

    /// 中继回的 host_id 和 core_pub 推不上：当指纹不符处理，不往下走
    func testHostIdMismatch() async throws {
        let host = MockHost()
        let relay = MockRelay([.success(.ready(hostId: "aaaaaaaaaaaaaaaa", corePub: "cHVi"))])
        do { _ = try await makeInstaller(host, MockRemote(), relay).start(host: "h", port: 22, user: "u", password: "p"); XCTFail("应抛") } catch {}
        let last = await host.events.last
        XCTAssertEqual(last?.code, "hostIdMismatch")
        XCTAssertEqual(last?.step, 4)
        XCTAssertNil(await host.online)
    }

    /// /models 探测输出解析
    func testParseProbe() {
        XCTAssertEqual(OwnMachineInstaller.parseProbe([#"{"data":[{"id":"a"},{"id":"b"}]}"#, "200"]), ["a", "b"])
        XCTAssertEqual(OwnMachineInstaller.parseProbe(["not json", "200"]), [])
        XCTAssertNil(OwnMachineInstaller.parseProbe(["", "000"]))
        XCTAssertNil(OwnMachineInstaller.parseProbe(["{}", "404"]))
        XCTAssertNil(OwnMachineInstaller.parseProbe([]))
    }

    /// HTTPOwnMachineRelay：/join 带平台令牌、解析 code；/wait 解析 ready / pending / expired
    func testHTTPRelayParsing() async throws {
        final class Seen: @unchecked Sendable { var reqs: [URLRequest] = [] }
        let seen = Seen()
        var relay = HTTPOwnMachineRelay()
        relay.baseURL = "https://relay.example"
        relay.http = { req in
            seen.reqs.append(req)
            switch req.url?.path {
            case "/join": return (Data(#"{"code":"J-0011aabb","expires_in":1800}"#.utf8), 200)
            default:
                let q = req.url?.query ?? ""
                if q.contains("J-ready000") { return (Data(#"{"status":"ready","host_id":"hhhhhhhhhhhhhhhh","core_pub":"cGs"}"#.utf8), 200) }
                if q.contains("J-expired0") { return (Data(#"{"status":"expired"}"#.utf8), 410) }
                return (Data(#"{"status":"pending"}"#.utf8), 200)
            }
        }
        XCTAssertEqual(try await relay.join(), "J-0011aabb")
        XCTAssertEqual(seen.reqs[0].httpMethod, "POST")
        XCTAssertEqual(seen.reqs[0].value(forHTTPHeaderField: "X-Platform-Token"), Endpoints.joinToken) // 登记口令来自 familiar.env 的 PAM_RELAY_JOIN_TOKEN，没有写死的值
        XCTAssertEqual(try await relay.wait(code: "J-ready000"), .ready(hostId: "hhhhhhhhhhhhhhhh", corePub: "cGs"))
        XCTAssertEqual(seen.reqs[1].url?.absoluteString, "https://relay.example/wait?code=J-ready000")
        XCTAssertEqual(try await relay.wait(code: "J-expired0"), .expired)
        XCTAssertEqual(try await relay.wait(code: "J-pending0"), .pending)

        relay.http = { _ in (Data("forbidden".utf8), 403) }
        do { _ = try await relay.join(); XCTFail("403 应抛") }
        catch { XCTAssertEqual(error as? InstallFailure, .relay("没能获取加入码，请稍后重试")) }
        do { _ = try await relay.wait(code: "J-ready000"); XCTFail("403 应抛") }
        catch { XCTAssertEqual(error as? InstallFailure, .relay("暂时无法确认服务器是否在线")) }
    }

    /// claim：32 字节 base64url 无填充；接入码格式
    func testClaimAndCodeFormat() throws {
        let a = try OwnMachineInstaller.makeClaim(), b = try OwnMachineInstaller.makeClaim()
        XCTAssertEqual(a.count, 43)
        XCTAssertTrue(a.range(of: "^[A-Za-z0-9_-]{43}$", options: .regularExpression) != nil, a)
        XCTAssertFalse(a == b)

        XCTAssertTrue(OwnMachineInstaller.validCode("J-0a1b2c3d"))
        XCTAssertFalse(OwnMachineInstaller.validCode("J-0A1B2C3D"))
        XCTAssertFalse(OwnMachineInstaller.validCode("J-0a1b2c3d\n"))
    }

    /// T-329：兜底健康检查不写死 18820，端口从 ~/.pam-own/config.toml 读，经 stderr 报回来
    func testCoreHealthPortFromConfig() {
        XCTAssertFalse(OwnMachineInstaller.coreHealthCommand.contains("127.0.0.1:18820"))
        XCTAssertEqual(OwnMachineInstaller.probedPort(["x", "port=18833"]), 18833)
        XCTAssertNil(OwnMachineInstaller.probedPort(["curl: (7)"]))
    }
}
