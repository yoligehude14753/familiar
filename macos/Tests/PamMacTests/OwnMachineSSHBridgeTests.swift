// OwnMachineSSHBridge 单元测试：服务器文本解析、ownmachine.ssh.event 形状 / status 字段、引擎计划 / 测试模型 / 跳过 / finish，
// 以及从退役视图迁出的 BrowserSelfCheck 纯逻辑。真 OwnMachineInstaller + 假 SSH / 中继 / deps（复用 OwnMachineInstallerTests / OwnMachineModelTests 的替身）。
import XCTest
@testable import PamMac

class OwnMachineSSHBridgeTests: XCTestCase {

    func testTargetParsing() {
        XCTAssertEqual(OwnMachineTarget.parse("10.0.0.5"), OwnMachineTarget(host: "10.0.0.5", port: nil, user: nil))
        XCTAssertEqual(OwnMachineTarget.parse("ssh ubuntu@10.0.0.5 -p 2222"), OwnMachineTarget(host: "10.0.0.5", port: 2222, user: "ubuntu"))
        XCTAssertEqual(OwnMachineTarget.parse("ssh -p 2222 ubuntu@10.0.0.5"), OwnMachineTarget(host: "10.0.0.5", port: 2222, user: "ubuntu"))
        XCTAssertEqual(OwnMachineTarget.parse("user@host:2222"), OwnMachineTarget(host: "host", port: 2222, user: "user"))
        XCTAssertEqual(OwnMachineTarget.parse("host:22"), OwnMachineTarget(host: "host", port: 22, user: nil))
        XCTAssertEqual(OwnMachineTarget.parse("[2001:db8::1]:2222"), OwnMachineTarget(host: "2001:db8::1", port: 2222, user: nil))
        XCTAssertEqual(OwnMachineTarget.parse("ssh mybox"), OwnMachineTarget(host: "mybox", port: nil, user: nil))
        XCTAssertNil(OwnMachineTarget.parse(""))
        XCTAssertNil(OwnMachineTarget.parse("host:99999"))
        XCTAssertNil(OwnMachineTarget.parse("host:0"))
        XCTAssertNil(OwnMachineTarget.parse("user@"))
        XCTAssertNil(OwnMachineTarget.parse("a@b@c"))
        XCTAssertNil(OwnMachineTarget.parse("host one two"))
        XCTAssertNil(OwnMachineTarget.parse("-o ProxyCommand=x"))
        XCTAssertEqual(OwnMachineTarget.parse("host:2222")?.port, 2222)
        XCTAssertEqual(OwnMachineTarget.sshConfigHosts("Host a b\n  HostName x\nHost *.local !bad\n"), ["a", "b", "*.local"])
        XCTAssertTrue(OwnMachineTarget.isConfigured("Box", in: ["box"]))
    }

    func testBrowserSelfCheckPureLogic() {
        XCTAssertEqual(BrowserSelfCheck.url(base: URL(string: "https://relay.example:444/h/abcdefghijklmnop/")!, tunnelHost: "relay.example:444")?.absoluteString,
                       "https://relay.example:444/v1/browser/selfcheck")
        XCTAssertNil(BrowserSelfCheck.url(base: URL(string: "https://relay.example/h/abcdefghijklmnop")!, tunnelHost: "other.example"))
        XCTAssertEqual(BrowserSelfCheck.url(base: URL(string: "https://core.example")!, tunnelHost: nil)?.absoluteString,
                       "https://core.example/v1/browser/selfcheck")
        XCTAssertEqual(BrowserSelfCheck.parse(status: 200, body: Data(#"{"status":"ok","reason":"都在"}"#.utf8)).status, .ok)
        XCTAssertEqual(BrowserSelfCheck.parse(status: 200, body: Data(#"{"status":"failed","reason":"缺 x11vnc"}"#.utf8)).status, .failed)
        XCTAssertEqual(BrowserSelfCheck.parse(status: 200, body: Data(#"{"status":"unverified","reason":"未验证"}"#.utf8)).status, .unverified)
        XCTAssertEqual(BrowserSelfCheck.parse(status: 200, body: Data(#"{"status":"weird"}"#.utf8)).status, .unverified)
        XCTAssertEqual(BrowserSelfCheck.parse(status: 404, body: Data()), BrowserCheck(status: .unverified, reason: "暂时无法确认服务器状态，请稍后重试"))
        XCTAssertEqual(BrowserSelfCheck.parse(status: 403, body: Data()), BrowserCheck(status: .unverified, reason: "请重新登录后再检查"))
        XCTAssertEqual(BrowserSelfCheck.parse(status: 200, body: Data(#"{"status":"failed","reason":"missing /private/path"}"#.utf8)),
                       BrowserCheck(status: .failed, reason: "云电脑未能启动，请检查服务器上的安装情况"))
        XCTAssertEqual(BrowserSelfCheck.parse(status: 200, body: Data(#"{"status":"unverified","reason":"正在安装云电脑依赖（raw）"}"#.utf8)),
                       BrowserCheck(status: .unverified, reason: "云电脑正在安装，可以先聊天"))
        XCTAssertEqual(BrowserSelfCheck.parse(status: 200, body: Data("not json".utf8)).status, .unverified)
    }

    @MainActor func testEventShapeAndStatusAndCommands() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = listNotUsable
        await remote.set(outputs: scriptOutput(detect: detectAuto))
        await remote.set(engine: ["plan": [enginePlanJSON], "yes": ["STEP:start:model", "STEP:done:model"]])
        var events: [[String: Any]] = []
        var bridge: OwnMachineSSHBridge!
        bridge = OwnMachineSSHBridge(emit: { events.append($0) }, deps: fake.deps, makeInstaller: { h in
            OwnMachineInstaller(host: h, remote: remote, relay: MockRelay(), script: fakeScript, engineScript: fakeScript,
                                claimGen: { testClaim }, waitDeadline: 5, retryDelayNs: 1_000_000,
                                enginePollNs: 1_000_000, engineDeadline: 0.2)
        })
        let initial = bridge.status()
        XCTAssertEqual(initial["phase"] as? String, "form")
        XCTAssertEqual(initial["step"] as? Int, 0)
        XCTAssertEqual(initial["total"] as? Int, 6)
        XCTAssertEqual(initial["state"] as? String, "running")
        XCTAssertEqual(initial["step_state"] as? String, "running")

        let startReply = await bridge.start(host: "ssh ubuntu@10.0.0.5 -p 2222", port: nil, user: nil, password: "pw")
        XCTAssertEqual(startReply["ok"] as? Bool, true)
        await until { bridge.status()["phase"] as? String == "engines" }
        let st = bridge.status()
        XCTAssertEqual(st["phase"] as? String, "engines")
        XCTAssertEqual(st["step"] as? Int, 5)
        XCTAssertEqual(st["label"] as? String, OwnMachineInstaller.steps[5])
        XCTAssertNotNil(st["detect"])
        XCTAssertNotNil(st["online"])
        XCTAssertNil((st["online"] as? [String: Any])?["claim"], "一次性 claim 不交给页面")
        XCTAssertNotNil(st["engine_states"])
        XCTAssertNotNil(st["browser"])
        XCTAssertNotNil(st["model_link"])
        XCTAssertNotNil(st["engine_install"])
        let pushes = events.filter { ($0["type"] as? String) == "ownmachine" }
        let progress = pushes.compactMap { $0["payload"] as? [String: Any] }
        XCTAssertFalse(progress.isEmpty, "有进度推送")
        XCTAssertTrue(progress.allSatisfy { $0["total"] as? Int == 6 && $0["label"] is String && $0["phase"] is String && $0["state"] is String })
        XCTAssertTrue(progress.contains { ($0["phase"] as? String) == "installing" && ($0["state"] as? String) == "running" })
        XCTAssertTrue(progress.contains { ($0["detect"] is [String: Any]) }, "检测结果以对象推给 React")
        XCTAssertTrue(progress.contains { p in
            guard let online = p["online"] as? [String: Any] else { return false }
            return online["claim"] == nil
        }, "配对结果推给 React 且不含 claim")

        // 引擎计划 / 启动 / 跳过 / 未知引擎
        let plan = await bridge.enginePlan()
        XCTAssertEqual(plan["ok"] as? Bool, true)
        XCTAssertEqual((plan["plan"] as? [String: Any])?["model"] as? String, "qwen3-flash-next-q2")
        let ollama = "http://127.0.0.1:11434/v1"
        let skipped = await bridge.skipEngine(key: ollama)
        XCTAssertEqual(skipped["ok"] as? Bool, true)
        let afterSkip = bridge.status()
        XCTAssertEqual((afterSkip["engine_states"] as? [String: Any])?[ollama] as? String, "skipped")
        let unknownStart = await bridge.startEngine(key: "nope")
        XCTAssertEqual(unknownStart["ok"] as? Bool, false)
        let unknownSkip = await bridge.skipEngine(key: "nope")
        XCTAssertEqual(unknownSkip["ok"] as? Bool, false)

        // 手动测试模型 + 完成
        let success = fake.testReply
        let reason = "这个模型没有按要求调用工具，请换用支持工具调用的模型。"
        fake.testReply = ["ok": false, "error": reason, "checks": [["id": "tools", "ok": false, "error": reason]]]
        let failure = await bridge.testModel(key: "http://10.0.0.9:8000/v1", model: "my-model")
        let result = failure["result"] as? [String: Any]
        XCTAssertEqual(failure["passed"] as? Bool, false)
        XCTAssertEqual(result?["ok"] as? Bool, false)
        XCTAssertEqual((result?["checks"] as? [[String: Any]])?.first?["detail"] as? String, reason)
        XCTAssertNil(result?["error"])
        XCTAssertTrue(fake.calls("models.set").isEmpty)
        fake.testReply = success
        let test = await bridge.testModel(key: "http://10.0.0.9:8000/v1", model: "my-model")
        XCTAssertEqual(test["ok"] as? Bool, true)
        XCTAssertEqual(test["passed"] as? Bool, true)
        XCTAssertNotNil(test["result"])
        let tested = await bridge.status()
        XCTAssertEqual(tested["phase"] as? String, "ready")

        let done = await bridge.finish()
        XCTAssertEqual(done["ok"] as? Bool, true)
        XCTAssertEqual(fake.finished, 1)
    }

    @MainActor func testModelRefreshPublishesExplicitNullUntilListArrives() async {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = listNotUsable
        await remote.set(outputs: scriptOutput(detect: detectNoEngineGPU))
        var model: OwnMachineModel?
        var ready: [[String: Any]] = []
        let bridge = OwnMachineSSHBridge(emit: { event in
            if let payload = event["payload"] as? [String: Any], payload["phase"] as? String == "ready" { ready.append(payload) }
        }, deps: fake.deps, makeInstaller: { host in
            model = host as? OwnMachineModel
            return OwnMachineInstaller(host: host, remote: remote, relay: MockRelay(), script: fakeScript, engineScript: fakeScript,
                                       claimGen: { testClaim }, waitDeadline: 5, retryDelayNs: 1_000_000)
        })
        _ = await bridge.start(host: "h", port: 22, user: "u", password: "p")
        await until { model?.phase == .engines }
        model?.continueWithoutModel()
        XCTAssertTrue(bridge.status()["model_ready"] is NSNull)
        XCTAssertTrue(ready.first?["model_ready"] is NSNull)
        await until { model?.modelReady == false }
        XCTAssertEqual(ready.last?["model_ready"] as? Bool, false)
    }

    @MainActor func testBusyAndInvalidInput() async throws {
        let fake = FakeDeps(), remote = MockRemote()
        fake.listReply = listNotUsable
        await remote.block()
        let bridge = OwnMachineSSHBridge(emit: { _ in }, deps: fake.deps, makeInstaller: { h in
            OwnMachineInstaller(host: h, remote: remote, relay: MockRelay(), script: fakeScript, engineScript: fakeScript,
                                claimGen: { testClaim }, waitDeadline: 5, retryDelayNs: 1_000_000,
                                enginePollNs: 1_000_000, engineDeadline: 0.2)
        })
        let bad = await bridge.start(host: " ", port: nil, user: nil, password: "pw")
        XCTAssertEqual(bad["ok"] as? Bool, false)
        XCTAssertEqual((bad["error"] as? [String: Any])?["code"] as? String, "badInput")
        let started = await bridge.start(host: "h", port: 22, user: "u", password: "pw")
        XCTAssertEqual(started["ok"] as? Bool, true)
        let busy = await bridge.start(host: "h2", port: 22, user: "u", password: "pw")
        XCTAssertEqual(busy["ok"] as? Bool, false)
        XCTAssertEqual((busy["error"] as? [String: Any])?["code"] as? String, "busy")
        await remote.release()
        await until { bridge.status()["phase"] as? String == "engines" }
        let cancel = await bridge.cancel(scope: "engine")
        XCTAssertEqual(cancel["ok"] as? Bool, true)
        let unknown = await bridge.handle(["type": "ownmachine.ssh.nope"])
        XCTAssertEqual(unknown["ok"] as? Bool, false)
    }
}
