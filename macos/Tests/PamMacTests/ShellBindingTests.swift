// 隔离验证同一份 session.json 的冷启、迁移、切机与重置。
// 用 swift test --filter ShellBindingTests 运行，需要 Xcode。
// 临时 HOME、独立偏好域和替换读取器避免访问实际账号、服务及用户数据。
import CryptoKit
import Foundation
import XCTest
@testable import PamMac

final class ShellBindingTests: XCTestCase {
    private let suite = "dev.yoli.pam.binding-test." + UUID().uuidString
    private lazy var defaults = UserDefaults(suiteName: suite)!
    private let home = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    private var dataDir: URL { home.appendingPathComponent(".pam-solo") }
    private let host = "abcdefghijklmnop"
    private let lan = "http://192.0.2.1:18820"
    private let local = "http://127.0.0.1:18820"
    private var legacyReads = 0

    override func setUp() {
        SecretFile.homeOverride = home.path
        SecretSession.resetForTests()
        KeychainGate.loginKeychainProbe = { true }
        LegacyKeychain.readOne = { [weak self] _ in self?.legacyReads += 1; return .missing }
    }

    override func tearDown() {
        ShellBinding.reset(defaults)
        defaults.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(at: home)
        SecretSession.resetForTests()
        SecretFile.homeOverride = nil
    }

    private func restore() -> ShellBinding.Startup {
        ShellBinding.restore(defaults: defaults, bundleID: suite, dataDir: dataDir)
    }

    private func legacy(local: Bool) {
        let address = local ? self.local : lan
        defaults.set(try? JSONEncoder().encode([RosterEntry(core_id: "primary", url: address, priority: 0)]), forKey: "roster")
        defaults.set("mac-16a85d72", forKey: "node_id")
        defaults.set(host, forKey: "bound_host")
        defaults.set(local, forKey: "bound_local")
        defaults.set(address, forKey: "pam.coldstart.last_entry")
        if local { OwnMachineEntry.adoptSolo(url: address, defaults) }
    }

    func testCleanAndOrphanedPreferencesStayUnconfigured() {
        XCTAssertEqual(restore(), .unconfigured)
        XCTAssertEqual(legacyReads, 0)
        legacy(local: true)
        defaults.set(true, forKey: "first_open_pending")
        XCTAssertEqual(restore(), .unconfigured)
        XCTAssertFalse(ShellBinding.current.ownsLocalCore)
        XCTAssertNil(ShellBinding.current.base)
    }

    func testIntactLegacyRemotePersistsWithoutNetworkOrDefaults() {
        legacy(local: false)
        XCTAssertTrue(SecretSession.setToken("test-refresh", bundleID: suite))
        XCTAssertTrue(SecretSession.setSecret("test-device", bundleID: suite))
        XCTAssertEqual(restore(), .remote)
        XCTAssertEqual(ShellBinding.current.base, lan)
        XCTAssertNil(defaults.object(forKey: "roster"))
        defaults.removePersistentDomain(forName: suite)
        XCTAssertEqual(restore(), .remote)
        XCTAssertEqual(defaults.string(forKey: "node_id"), "mac-16a85d72")
        XCTAssertEqual(SecretSession.load(bundleID: suite).secret, "test-device")
        XCTAssertFalse(ShellBinding.current.ownsLocalCore)
        XCTAssertTrue(SecretSession.clearToken(bundleID: suite))
        XCTAssertEqual(restore(), .remote)
        XCTAssertTrue(SecretSession.clearSession(bundleID: suite))
        XCTAssertEqual(restore(), .unconfigured)
        XCTAssertEqual(legacyReads, 0)
    }

    private func localIdentity() -> Curve25519.KeyAgreement.PrivateKey {
        legacy(local: true)
        XCTAssertTrue(SecretSession.setToken("test-refresh", bundleID: suite))
        let key = Curve25519.KeyAgreement.PrivateKey()
        let pub = key.publicKey.rawRepresentation
        defaults.set(pub.base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").trimmingCharacters(in: CharacterSet(charactersIn: "=")), forKey: "core_pub")
        // Core 的 host_id 是公钥 SHA-256 前 80 位的小写 Base32。
        let alphabet = Array("abcdefghijklmnopqrstuvwxyz234567")
        var hostID = "", bits = 0, buffer = 0
        for byte in SHA256.hash(data: pub).prefix(10) {
            buffer = (buffer << 8) | Int(byte)
            bits += 8
            while bits >= 5 {
                bits -= 5
                hostID.append(alphabet[(buffer >> bits) & 31])
            }
        }
        defaults.set(hostID, forKey: "bound_host")
        return key
    }

    func testLocalDirectoryWithoutNoiseKeyCannotRestoreBinding() throws {
        _ = localIdentity()
        try FileManager.default.createDirectory(at: dataDir.appendingPathComponent("keys"), withIntermediateDirectories: true)
        XCTAssertEqual(restore(), .unconfigured)
        XCTAssertFalse(ShellBinding.current.ownsLocalCore)
    }

    func testMissingAgentCanHealButMissingDataAndRetiredCoreCannotStart() throws {
        let key = localIdentity()
        XCTAssertEqual(restore(), .unconfigured)
        let keys = dataDir.appendingPathComponent("keys")
        try FileManager.default.createDirectory(at: keys, withIntermediateDirectories: true)
        try key.rawRepresentation.write(to: keys.appendingPathComponent("noise.key"))
        XCTAssertEqual(restore(), .local)
        XCTAssertTrue(ShellBinding.current.ownsLocalCore)
        XCTAssertTrue(ShellBinding.current.allowsRecovery(in: dataDir))
        XCTAssertEqual(ShellBinding.current.base, local)
        XCTAssertTrue(FileManager.default.createFile(atPath: dataDir.appendingPathComponent(RetireMarker.name).path, contents: nil))
        XCTAssertEqual(restore(), .unconfigured)
        try FileManager.default.removeItem(at: dataDir)
        XCTAssertEqual(restore(), .unconfigured)
        XCTAssertFalse(ShellBinding.current.ownsLocalCore)
    }

    func testRelayRequiresPublicKeyAndMatchingIdentity() {
        let remote = AdoptedMachine(hostId: host, corePub: "test-key", relayURL: "https://relay.example.org",
                                    coreId: nil, adoptedAt: 1, lastOkURL: nil)
        var profile = ShellBinding(adopted: remote, boundHost: host)
        XCTAssertEqual(profile.startup(hasToken: true, localData: true), .remote)
        XCTAssertFalse(profile.ownsLocalCore)
        profile.boundLocal = true
        XCTAssertEqual(profile.startup(hasToken: true, localData: true), .unconfigured)
        profile.boundLocal = false
        profile.boundHost = "aaaaaaaaaaaaaaaa"
        XCTAssertEqual(profile.startup(hasToken: true, localData: true), .unconfigured)
        profile = ShellBinding(coreURL: "https://relay.example.org/h/" + host)
        XCTAssertEqual(profile.startup(hasToken: true, localData: true), .unconfigured)
    }

    func testInterruptedSwitchKeepsLastSuccessfulBinding() {
        legacy(local: false)
        XCTAssertTrue(SecretSession.setToken("test-refresh", bundleID: suite))
        XCTAssertEqual(restore(), .remote)
        ShellBinding.stage(ShellBinding(coreURL: "http://192.0.2.2:18820"))
        XCTAssertTrue(ShellBinding.current.firstOpenPending)
        XCTAssertTrue(ShellBinding.update { $0.lastGood = "http://192.0.2.2:18820" })
        XCTAssertEqual(restore(), .remote)
        XCTAssertEqual(ShellBinding.current.base, lan)
        XCTAssertEqual(SecretSession.load(bundleID: suite).refresh, "test-refresh")
    }

    func testFailedSwitchWritePreservesPreviousFileAndActiveBinding() throws {
        legacy(local: false)
        XCTAssertTrue(SecretSession.setToken("test-refresh", bundleID: suite))
        XCTAssertEqual(restore(), .remote)
        let previous = ShellBinding.current
        let file = SecretFile.url(SecretSession.fileName)
        let bytes = try Data(contentsOf: file)
        let blocked = SecretFile.directory.appendingPathComponent(".\(SecretSession.fileName).\(getpid()).tmp")
        try FileManager.default.createDirectory(at: blocked, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: blocked) }
        XCTAssertFalse(ShellBinding.update(refresh: "other-refresh", replace: true) {
            $0 = ShellBinding(boundHost: "aaaaaaaaaaaaaaaa", coreURL: "https://other.example.org")
        })
        XCTAssertEqual(ShellBinding.current, previous)
        XCTAssertEqual(try Data(contentsOf: file), bytes)
        XCTAssertEqual(restore(), .remote)
        XCTAssertEqual(ShellBinding.current, previous)
    }

    func testSwitchAndResetCannotReviveOldBindingOrDeviceSecret() {
        legacy(local: false)
        XCTAssertTrue(SecretSession.setToken("test-refresh", bundleID: suite))
        XCTAssertTrue(SecretSession.setSecret("test-device", bundleID: suite))
        XCTAssertEqual(restore(), .remote)
        XCTAssertTrue(ShellBinding.update(refresh: "second-refresh", replace: true) {
            $0 = ShellBinding(boundHost: "aaaaaaaaaaaaaaaa", coreURL: "https://other.example.org")
        })
        XCTAssertEqual(restore(), .remote)
        XCTAssertEqual(ShellBinding.current.boundHost, "aaaaaaaaaaaaaaaa")
        XCTAssertNil(SecretSession.load(bundleID: suite).secret)
        ShellBinding.reset(defaults)
        legacy(local: false)
        XCTAssertEqual(restore(), .unconfigured)
        XCTAssertTrue(SecretSession.load(bundleID: suite).isEmpty)
        XCTAssertNil(defaults.object(forKey: "pam.coldstart.last_entry"))
        XCTAssertTrue(SecretFile.remove(SecretSession.fileName))
        XCTAssertEqual(restore(), .unconfigured)
        XCTAssertEqual(legacyReads, 0)
    }
}
