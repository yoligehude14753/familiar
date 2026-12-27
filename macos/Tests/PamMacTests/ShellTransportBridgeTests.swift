// 统一 Native Transport Bridge（ShellTransportBridge）单元测试：
// 协议版本 / status 形状、事件缓冲与去重、session.save / session.clear 的精确 ack 与落盘清理、
// 请求头清洗与错误码映射、中继 / 本机入口解析（CoreClient.resolveHTTPTarget）。
// 不联网、不碰真钥匙串（脚本用临时 HOME 隔离）。
import XCTest
@testable import PamMac

class ShellTransportBridgeTests: XCTestCase {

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
}
