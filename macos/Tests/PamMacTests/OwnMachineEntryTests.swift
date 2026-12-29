// 验证本机核删除后的首次分流、旧会话清理和外部绑定保护。
// 在隔离的测试用户偏好域运行 PamMacTests 的 OwnMachineEntryTests。
// 需要 XCTest，磁盘用例只在临时 HOME 保存会话，不启动本机服务。
import Foundation
import XCTest
@testable import PamMac

final class OwnMachineEntryTests: XCTestCase {
    private let solo = AdoptedMachine(hostId: OwnMachineEntry.soloHostID, corePub: "", relayURL: "",
                                      coreId: nil, adoptedAt: 1, lastOkURL: nil)

    private func checkStartup(_ expected: Bool, adopted: AdoptedMachine?, localPresent: Bool = false,
                              external: Bool = false, boundLocal: Bool = false, roster: Bool = false,
                              bootstrap: [String] = [], refresh: Bool = true, secret: Bool = false,
                              file: StaticString = #filePath, line: UInt = #line) {
        let first = OwnMachineEntry.isFirstRun(hasSession: refresh || secret, hasRefreshToken: refresh, hasRoster: roster,
                                               adopted: adopted, bootstrap: bootstrap, localCorePresent: localPresent,
                                               hasDeviceSecret: secret, hasExternalBinding: external, boundLocal: boundLocal)
        let clean = OwnMachineEntry.shouldCleanDanglingStartup(hasSession: refresh || secret, hasRefreshToken: refresh,
                                                               hasRoster: roster, adopted: adopted, bootstrap: bootstrap,
                                                               localCorePresent: localPresent, hasDeviceSecret: secret,
                                                               hasExternalBinding: external, boundLocal: boundLocal)
        XCTAssertEqual(first, expected, "首次分流", file: file, line: line)
        XCTAssertEqual(clean, expected, "清理旧绑定", file: file, line: line)
    }

    func testDeletedSoloInvalidatesItsCredentials() {
        checkStartup(true, adopted: solo)
        checkStartup(true, adopted: solo, refresh: false, secret: true)
        checkStartup(true, adopted: nil, boundLocal: true)
        checkStartup(true, adopted: nil, roster: true, refresh: false)
    }

    func testStoppedSoloAndBootstrapKeepTheirCredentials() {
        checkStartup(false, adopted: solo, localPresent: true)
        checkStartup(false, adopted: solo, bootstrap: ["https://factory.example.org"])
    }

    func testExternalBindingTakesPriorityOverLocalHints() {
        checkStartup(false, adopted: nil, external: true)
        checkStartup(false, adopted: solo, external: true, boundLocal: true, roster: true)
        checkStartup(false, adopted: solo, external: true, refresh: false)
        XCTAssertTrue(OwnMachineEntry.hasExternalBinding(boundHost: "", boundLocal: true,
            rosterURLs: ["http://localhost:18820/h/abcdefghijklmnop"], hasCustomEntry: false))
        XCTAssertTrue(OwnMachineEntry.hasExternalBinding(boundHost: "abcdefghijklmnop", boundLocal: true,
            rosterURLs: [], hasCustomEntry: true, adopted: solo))
        let external = OwnMachineEntry.hasExternalBinding(boundHost: "abcdefghijklmnop", boundLocal: false,
            rosterURLs: [], hasCustomEntry: false, adopted: solo)
        XCTAssertTrue(external)
        checkStartup(false, adopted: solo, external: external, secret: true)
    }

    func testRemoteAdoptionProtectsEvenWithoutOtherExternalHints() {
        let remote = AdoptedMachine(hostId: "remote-123", corePub: "", relayURL: "", coreId: nil, adoptedAt: 1, lastOkURL: nil)
        checkStartup(false, adopted: remote)
        checkStartup(false, adopted: remote, boundLocal: true, roster: true)
    }

    func testCredentialsAndRoutesAreNotEvidenceOfLocalOwnership() {
        checkStartup(false, adopted: nil)
        checkStartup(false, adopted: nil, refresh: false, secret: true)
        checkStartup(false, adopted: nil, roster: true)
        checkStartup(false, adopted: nil, roster: true, refresh: false, secret: true)
    }

    func testEmptyAndLogOnlyDirectoriesDoNotCountAsCoreData() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        XCTAssertTrue(Store.emptySoloDirectory(directory))
        try Data().write(to: directory.appendingPathComponent("pam-core.log"))
        XCTAssertTrue(Store.emptySoloDirectory(directory))
        let keys = directory.appendingPathComponent("keys")
        try FileManager.default.createDirectory(at: keys, withIntermediateDirectories: false)
        XCTAssertTrue(Store.emptySoloDirectory(directory))
        try Data().write(to: keys.appendingPathComponent("noise.key"))
        XCTAssertFalse(Store.emptySoloDirectory(directory))
    }

    @MainActor private func withTemporarySession(_ check: () throws -> Void) rethrows {
        let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let defaults = UserDefaults.standard
        let keys = ["bootstrap", "roster", "core_url", "local_url", "core_pub", "custom_entry", "first_open_pending",
                    "device_removed", "bound_host", "bound_local", OwnMachineEntry.key, "pam.coldstart.last_entry",
                    "last_seq", "data_epoch", "pam.coldstart.last_chat", "pending_share_code"]
        let saved = keys.map { ($0, defaults.object(forKey: $0)) }
        defaults.set("", forKey: "bootstrap")
        SecretFile.homeOverride = home.path
        SecretSession.resetForTests()
        KeychainGate.loginKeychainProbe = { false }
        defer {
            ShellBinding.reset()
            for (key, value) in saved { defaults.set(value, forKey: key) }
            SecretSession.resetForTests()
            SecretFile.homeOverride = nil
            try? FileManager.default.removeItem(at: home)
        }
        try check()
    }

    @MainActor func testUpgradeFrom063KeepsRemoteCredentialsDespiteStaleSolo() async throws {
        try withTemporarySession {
            let defaults = UserDefaults.standard
            let remote = RosterEntry(core_id: "primary", url: "https://remote.example.org", priority: 0)
            defaults.set(try JSONEncoder().encode(solo), forKey: OwnMachineEntry.key)
            defaults.set("abcdefghijklmnop", forKey: "bound_host")
            defaults.set(false, forKey: "bound_local")
            defaults.set(try JSONEncoder().encode([remote]), forKey: "roster")
            XCTAssertTrue(SecretSession.setToken("remote-refresh", bundleID: "test"))
            XCTAssertTrue(SecretSession.setSecret("remote-device", bundleID: "test"))
            XCTAssertEqual(SecretFile.read(SecretSession.fileName)?["version"] as? Int, 1)
            XCTAssertFalse(AppState.localCorePresentOnDisk())

            for _ in 0..<2 {  // 旧偏好迁移及下一次从快照启动
                let state = AppState()
                XCTAssertFalse(state.showsFirstOpen)
                XCTAssertEqual(state.pendingCoreBase, remote.url)
                XCTAssertEqual(Store.boundHost, "abcdefghijklmnop")
                XCTAssertFalse(Store.boundLocal)
                XCTAssertNil(OwnMachineEntry.load())
                XCTAssertNil(defaults.object(forKey: OwnMachineEntry.key))
                XCTAssertEqual(SecretSession.current().refresh, "remote-refresh")
                XCTAssertEqual(SecretSession.current().secret, "remote-device")
            }
        }
    }

    @MainActor func testDeletedSoloWithLANAndRelayReturnsToFirstOpen() async throws {
        try withTemporarySession {
            let roster = [
                RosterEntry(core_id: "primary", url: "http://127.0.0.1:18840", priority: 0),
                RosterEntry(core_id: "primary", url: "http://192.168.199.10:18840", priority: 1),
                RosterEntry(core_id: "primary", url: "https://relay.example.org/h/abcdefghijklmnop", priority: 2)
            ]
            for binding in [ShellBinding(roster: roster, adopted: solo, boundHost: "abcdefghijklmnop", boundLocal: true, coreURL: roster[0].url),
                            ShellBinding(roster: roster, adopted: solo),
                            ShellBinding(roster: roster, boundHost: "abcdefghijklmnop", boundLocal: true)] {
                XCTAssertTrue(ShellBinding.update(refresh: "test-refresh", secret: "test-device", replace: true) { $0 = binding })
                let state = AppState()
                XCTAssertTrue(state.firstRun)
                XCTAssertTrue(state.showsFirstOpen)
                XCTAssertNil(state.pendingCoreBase)
                XCTAssertTrue(SecretSession.current().isEmpty)
                XCTAssertEqual(try XCTUnwrap(Store.unrestoredBinding()), ShellBinding())
            }
        }
    }

    @MainActor func testMissingSoloPreservesRemoteAndUnprovenLANBindings() async throws {
        try withTemporarySession {
            let lan = RosterEntry(core_id: "primary", url: "http://192.168.199.118:18810", priority: 0)
            for binding in [ShellBinding(roster: [lan], boundHost: "abcdefghijklmnop", coreURL: lan.url),
                            ShellBinding(roster: [lan], firstOpenPending: true)] {
                XCTAssertTrue(ShellBinding.update(refresh: "test-refresh", secret: "test-device", replace: true) { $0 = binding })
                let session = SecretFile.url(SecretSession.fileName)
                let before = try Data(contentsOf: session)
                let state = AppState()
                XCTAssertFalse(state.firstRun)
                XCTAssertEqual(try Data(contentsOf: session), before)
                XCTAssertEqual(state.pendingCoreBase, binding.coreURL)
            }
        }
    }

    @MainActor func testJoinLinkFollowsFirstOpenAndProtectsConnectedSession() async throws {
        try withTemporarySession {
            let json = #"{"v":1,"t":"join-test","k":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA","r":[{"url":"https://join.example.org"}]}"#
            let link = try XCTUnwrap(URL(string: "familiar://join#" + Data(json.utf8).base64EncodedString()))
            XCTAssertNotNil(FirstOpen.parseJoin(link.absoluteString))
            @MainActor func checkJoin(_ state: AppState, file: StaticString = #filePath, line: UInt = #line) {
                XCTAssertTrue(state.queueJoinLink(link), file: file, line: line)
                XCTAssertEqual(state.firstOpenJoinLink, link.absoluteString, file: file, line: line)
            }

            XCTAssertTrue(ShellBinding.reset())
            let fresh = AppState()
            XCTAssertTrue(fresh.firstRun)
            checkJoin(fresh)

            let remote = ShellBinding(boundHost: "abcdefghijklmnop", coreURL: "https://remote.example.org")
            XCTAssertTrue(ShellBinding.update(refresh: "test-refresh", replace: true) { $0 = remote })
            let connected = AppState()
            connected.accessToken = "test-access"
            connected.conn = .connected("https://remote.example.org")
            XCTAssertFalse(connected.queueJoinLink(link))
            XCTAssertNil(connected.firstOpenJoinLink)
            XCTAssertEqual(SecretSession.current().refresh, "test-refresh")
            connected.chooseHost()
            checkJoin(connected)

            Store.deviceRemoved = true
            let removed = AppState()
            XCTAssertTrue(removed.removed)
            XCTAssertFalse(removed.firstRun)
            checkJoin(removed)

            XCTAssertTrue(ShellBinding.update(replace: true) { $0 = remote })
            let reauth = AppState()
            XCTAssertTrue(reauth.reverify)
            XCTAssertFalse(reauth.firstRun)
            checkJoin(reauth)
        }
    }

    @MainActor func testColdStartReadsInactiveBindingAndClearsBothCredentials() async throws {
        try withTemporarySession { try checkColdStart() }
    }

    @MainActor private func checkColdStart() throws {
        let local = RosterEntry(core_id: "primary", url: Store.localURL, priority: 0)
        let binding = ShellBinding(roster: [local], adopted: solo, boundHost: "abcdefghijklmnop", boundLocal: true)
        XCTAssertTrue(ShellBinding.update(refresh: "test-refresh", secret: "test-device", replace: true) { $0 = binding })
        let session = SecretFile.url(SecretSession.fileName)
        let before = try Data(contentsOf: session)
        for marker in [SoloCore.plistURL, SoloCore.dataURL.appendingPathComponent("pam.db"),
                       SoloCore.dataURL.appendingPathComponent("config.toml"), SoloCore.coreInfoURL,
                       SoloCore.dataURL.appendingPathComponent("keys/noise.key")] {
            let parent = marker.deletingLastPathComponent()
            try FileManager.default.createDirectory(at: parent, withIntermediateDirectories: true)
            try Data().write(to: marker)
            XCTAssertFalse(AppState().firstRun, marker.lastPathComponent)
            XCTAssertEqual(try Data(contentsOf: session), before)
            try FileManager.default.removeItem(at: marker)
        }
        try FileManager.default.removeItem(at: SoloCore.dataURL)
        let state = AppState()
        XCTAssertTrue(state.firstRun)
        XCTAssertTrue(state.showsFirstOpen)
        XCTAssertNil(state.pendingCoreBase)
        XCTAssertTrue(SecretSession.current().isEmpty)
        XCTAssertEqual(Store.unrestoredBinding(), ShellBinding())
    }
}
