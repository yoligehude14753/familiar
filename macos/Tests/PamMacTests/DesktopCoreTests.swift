import Foundation
import XCTest
@testable import PamMac

final class DesktopCoreTests: XCTestCase {
    func testSoloPrimaryIsConnectedOnBothLoopbackPorts() {
        for url in [Store.localURL, "http://127.0.0.1:18840"] {
            let solo = RosterEntry(core_id: "mac-solo", url: url, priority: 0, kind: "local")
            var transport = TransportRole()
            transport.connected(role: "primary", via: solo, at: 100)
            XCTAssertEqual(transport.connectedState, "connected")
            XCTAssertEqual(transport.role, "primary")
            XCTAssertEqual(transport.backOnCloudAt, 0)
            XCTAssertTrue(solo.recoveryTargets(role: "primary", roster: [
                RosterEntry(core_id: "cloud", url: "https://cloud.example", priority: 1)
            ]).isEmpty)
        }
    }

    func testOnlyFallbackToRemotePrimaryMarksCloudReturn() {
        let local = RosterEntry(core_id: "mac-local", url: Store.localURL, priority: 1)
        let cloud = RosterEntry(core_id: "cloud", url: "https://cloud.example", priority: 0)
        let loopback = RosterEntry(core_id: "mac-solo", url: "http://[::1]:18840", priority: 0)
        var transport = TransportRole()
        transport.connected(role: "local", via: local, at: 10)
        XCTAssertEqual(transport.connectedState, "local")
        transport.connected(role: "primary", via: loopback, at: 20)
        XCTAssertEqual(transport.backOnCloudAt, 0)
        transport.connected(role: "local", via: local, at: 30)
        transport.connected(role: "hybrid", via: local, at: 40)
        XCTAssertEqual(transport.connectedState, "connected")
        XCTAssertEqual(transport.role, "hybrid")
        transport.connected(role: "primary", via: cloud, at: 50)
        XCTAssertEqual(transport.backOnCloudAt, 0)
        transport.connected(role: "local", via: local, at: 60)
        transport.connected(role: "primary", via: cloud, at: 70)
        transport.connected(role: "primary", via: cloud, at: 80)
        XCTAssertEqual(transport.backOnCloudAt, 70)
        transport.connected(role: "primary", via: loopback, at: 90)
        XCTAssertEqual(transport.backOnCloudAt, 0)
    }

    func testStatusFillsMissingHelloRoleWithoutLosingPreviousLocal() {
        let local = RosterEntry(core_id: "mac-local", url: Store.localURL, priority: 1)
        let cloud = RosterEntry(core_id: "cloud", url: "https://cloud.example", priority: 0)
        var transport = TransportRole()
        transport.connected(role: nil, via: local, at: 10)
        XCTAssertNil(transport.role)
        transport.connected(role: "local", via: local, at: 10)
        XCTAssertEqual(transport.connectedState, "local")
        transport.connected(role: nil, via: cloud, at: 20)
        XCTAssertNil(transport.role)
        XCTAssertEqual(transport.backOnCloudAt, 0)
        transport.connected(role: "primary", via: cloud, at: 20)
        XCTAssertEqual(transport.backOnCloudAt, 20)
        transport.connected(role: "primary", via: cloud, at: 30)
        XCTAssertEqual(transport.backOnCloudAt, 20)
    }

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
