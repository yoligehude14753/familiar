import Foundation
import XCTest
@testable import PamMac

final class DesktopCoreTests: XCTestCase {
    func testHealthAndDesktopStatusRouting() {
        XCTAssertTrue(CoreHealth(["role": "primary"]).serving)
        XCTAssertTrue(CoreHealth(["role": "hybrid"]).serving)
        XCTAssertTrue(CoreHealth(["role": "local"]).serving)
        XCTAssertFalse(CoreHealth(["role": "standby"]).serving)
        XCTAssertFalse(CoreHealth(["role": "primary", "draining": true]).serving)
        XCTAssertTrue(DesktopStatus(body: ["enabled": true, "mode": "auto", "role": "hybrid"]).prefersLocal)
        XCTAssertFalse(DesktopStatus(body: ["module_enabled": false, "mode": "auto", "role": "hybrid"]).prefersLocal)
        XCTAssertFalse(DesktopStatus(body: ["enabled": true, "mode": "cloud", "role": "hybrid"]).prefersLocal)
    }

    func testNotPrimaryRosterAndLoopbackControl() throws {
        let body: [String: Any] = ["error": ["code": "not_primary"], "primary": "https://cloud.example",
                                   "roster": [["core_id": "cloud", "url": "https://cloud.example", "priority": 0],
                                              ["core_id": "mac-local", "url": "http://127.0.0.1:18810", "priority": 2]]]
        XCTAssertTrue(CoreTopology.isNotPrimary(body))
        let topology = CoreTopology(body)
        XCTAssertEqual(topology.primary, "https://cloud.example")
        XCTAssertEqual(topology.roster.map(\.core_id), ["cloud", "mac-local"])
        let request = try DesktopControl.request("desktop.sleep", base: "http://[::1]:18810")
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/v1/desktop")
        XCTAssertThrowsError(try DesktopControl.request("desktop.sleep", base: "https://cloud.example"))
        XCTAssertThrowsError(try DesktopControl.request("chat.stream", base: "http://127.0.0.1:18810"))
    }
}
