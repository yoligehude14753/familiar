import XCTest
@testable import PamMac

/// 隧道排除名单只来自 Core 下发的 tunnel.deny（hello_ok.client_config）：名单里的路径不走隧道、名单外的走；没下发一律不走
final class TunnelDenyTests: XCTestCase {
    private let cfg: [String: Any] = ["values": ["tunnel": ["deny": ["/v1/ws", "/v1/auth/", "/v1/health"]]], "rev": "t"]

    func testDenyListFromClientConfig() {
        XCTAssertEqual(Tunnel.denyList(cfg), ["/v1/ws", "/v1/auth/", "/v1/health"])
        XCTAssertEqual(Tunnel.denyList(nil), [])
        XCTAssertEqual(Tunnel.denyList(["values": ["links": [:]]]), [])
    }

    func testCoversFollowsDeliveredList() {
        let t = Tunnel(host: "core.example", deny: Tunnel.denyList(cfg)) { _ in }
        XCTAssertTrue(t.covers(URL(string: "https://core.example/v1/files/x")!))
        XCTAssertFalse(t.covers(URL(string: "https://core.example/v1/health")!))
        XCTAssertFalse(t.covers(URL(string: "https://core.example/v1/auth/login")!))
        let none = Tunnel(host: "core.example") { _ in }
        XCTAssertFalse(none.covers(URL(string: "https://core.example/v1/files/x")!))
    }
}
