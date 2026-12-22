import Foundation
import XCTest
@testable import PamMac

/// 服务器凭据库（CredentialVault）的用例：密码存本机凭据文件 `secrets/vault.json`（0600），元数据存 UserDefaults。
/// 全部在临时 HOME 里跑：不碰真实 `~/Library/Application Support/Familiar`，也不碰任何钥匙串。
final class CredentialVaultTests: XCTestCase {
    var d: UserDefaults!
    var suite = ""
    var v: CredentialVault!
    var home = ""
    var legacyReads = 0

    override func setUp() {
        suite = "pam.test.vault.\(UUID().uuidString)"
        d = UserDefaults(suiteName: suite)!
        home = NSTemporaryDirectory() + "pam-vault-test-" + UUID().uuidString
        SecretFile.homeOverride = home
        SecretFile.supportDirOverride = "FamiliarTest"
        SecretFile.logSink = { _ in }
        SecretVault.resetForTests()
        KeychainGate.reset()
        KeychainGate.loginKeychainProbe = { true }
        legacyReads = 0
        LegacyKeychain.readAll = { [weak self] _ in self?.legacyReads += 1; return ([:], true) }  // 明确答复：旧库里没有
        v = CredentialVault(defaults: d, legacyService: "dev.yoli.pam.vault.test." + suite)
    }

    override func tearDown() {
        for c in v.list() { try? v.delete(id: c.id) }
        d.removePersistentDomain(forName: suite)
        try? FileManager.default.removeItem(atPath: home)
        SecretFile.homeOverride = nil
        SecretFile.supportDirOverride = nil
        SecretFile.logSink = { NSLog("%@", $0) }
        SecretVault.resetForTests()
        KeychainGate.reset()
    }

    func testIDNormalized() {
        XCTAssertEqual(ServerCredential.makeID(host: "SSH://Heyi.Example/ ", port: 22, username: "root"), "heyi.example:22:root")
        XCTAssertEqual(ServerCredential.make(host: "https://a.b/", username: "u").host, "a.b")
    }

    func testSaveListLoadDelete() throws {
        let c = ServerCredential.make(host: "test.example", port: 2222, username: "alice", password: "s3cret", label: "主核")
        try v.save(c)
        XCTAssertEqual(legacyReads, 1, "vault.json 还不存在：第一次访问迁移一次")
        let list = v.list()
        XCTAssertEqual(list.map(\.id), ["test.example:2222:alice"])
        XCTAssertEqual(list.first?.label ?? "", "主核")
        XCTAssertEqual(try v.load(id: c.id)?.password ?? "", "s3cret")
        try v.delete(id: c.id)
        XCTAssertTrue(v.list().isEmpty)
        XCTAssertNil(try v.load(id: c.id))
        XCTAssertEqual(legacyReads, 1, "迁移过一次之后主路径零 SecItem")
    }

    func testEmptyPasswordKeepsOld() throws {
        try v.save(ServerCredential.make(host: "h", username: "u", password: "old"))
        try v.save(ServerCredential.make(host: "h", username: "u", password: "", label: "改备注"))
        XCTAssertEqual(try v.load(id: "h:22:u")?.password ?? "", "old")
        XCTAssertEqual(v.list().first?.label ?? "", "改备注")
        XCTAssertEqual(v.list().count, 1)
    }

    func testNewPasswordEntryNeedsPassword() {
        XCTAssertThrowsError(try v.save(ServerCredential.make(host: "h", username: "u", password: "")))
        XCTAssertTrue(v.list().isEmpty)
    }

    func testPrivateKeyStoresPathOnlyAndDropsPassword() throws {
        try v.save(ServerCredential.make(host: "h", username: "u", password: "pw"))
        try v.save(ServerCredential.make(host: "h", username: "u", privateKeyPath: "/Users/u/.ssh/id_ed25519"))
        let c = try v.load(id: "h:22:u")
        XCTAssertEqual(c?.authKind ?? "", "privateKey")
        XCTAssertEqual(c?.privateKeyPath ?? "", "/Users/u/.ssh/id_ed25519")
        XCTAssertNil(c?.password)
    }

    func testInvalidInput() {
        XCTAssertThrowsError(try v.save(ServerCredential.make(host: "", username: "u", password: "p")))
        XCTAssertThrowsError(try v.save(ServerCredential.make(host: "h", port: 0, username: "u", password: "p")))
        XCTAssertThrowsError(try v.save(ServerCredential.make(host: "h", username: "u", privateKeyPath: "")))
    }

    /// 密码不进 UserDefaults、也不进列表摘要；只在 0600 的 vault.json 里
    func testPasswordOnlyInProtectedFile() throws {
        try v.save(ServerCredential.make(host: "h", username: "u", password: "topsecret"))
        let json = String(decoding: try JSONEncoder().encode(v.list()), as: UTF8.self)
        XCTAssertFalse(json.contains("topsecret"))
        XCTAssertFalse(String(decoding: d.data(forKey: "pam.vault.credentials") ?? Data(), as: UTF8.self).contains("topsecret"))
        let f = SecretFile.url("vault")
        let mode = ((try? FileManager.default.attributesOfItem(atPath: f.path))?[.posixPermissions] as? NSNumber)?.intValue
        XCTAssertEqual(mode, 0o600, "服务器密码必须落在 0600 文件里")
        XCTAssertTrue((try? String(contentsOf: f, encoding: .utf8))?.contains("topsecret") ?? false)
    }
}
