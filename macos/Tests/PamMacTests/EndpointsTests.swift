// Endpoints（出厂地址的来源）单元测试：只读 familiar.env（数据目录里的文件 > .app 里的默认文件是同一份内容的两个位置），写了就用、没写用内置默认、不合格用内置默认；登记口令没有默认值；官方站点写在文案里的链接换站点后改开头。
// 跑法：bash macos/scripts/test_own_machine.sh（和 OwnMachineInstallerTests 一起）
import XCTest
@testable import PamMac

final class EndpointsTests: XCTestCase {
    func testFileValueThenDefaultAndNothingElse() async throws {
        let d = Endpoints.defaultRelay
        XCTAssertEqual(Endpoints.pick(file: "https://u.example/", default: d), "https://u.example")
        XCTAssertEqual(Endpoints.pick(file: "", default: d), d)
        XCTAssertEqual(Endpoints.pick(file: nil, default: d), d)
    }

    func testBadValueFallsToDefaultInsteadOfBreaking() async throws {
        let d = Endpoints.defaultRelay
        XCTAssertEqual(Endpoints.pick(file: "http://relay.example.com", default: d), d)
        XCTAssertEqual(Endpoints.pick(file: "https://u:p@x.example", default: d), d)
    }

    func testParseEnvFile() async throws {
        let v = Endpoints.parse("# c\nPAM_RELAY_URL=https://a.example\nexport PAM_SITE_URL=\"https://s.example\"\n  PAM_X = 'y z'\nPAM_RELAY_JOIN_TOKEN=\nbad line\n9X=1\n")
        XCTAssertEqual(v, ["PAM_RELAY_URL": "https://a.example", "PAM_SITE_URL": "https://s.example", "PAM_X": "y z", "PAM_RELAY_JOIN_TOKEN": ""])
    }

    func testDataDirFileWinsOverBundledDefaultAsAWhole() async throws {
        let fm = FileManager.default
        let home = fm.temporaryDirectory.appendingPathComponent("pam-ep-\(UUID().uuidString)")
        try fm.createDirectory(at: home, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: home) }
        let bundled = home.appendingPathComponent("bundled.env")
        try "PAM_RELAY_URL=https://pkg.example\nPAM_RELAY_JOIN_TOKEN=pkg-token\n".write(to: bundled, atomically: true, encoding: .utf8)
        XCTAssertEqual(Endpoints.read(home: home, bundled: bundled)["PAM_RELAY_URL"], "https://pkg.example")
        XCTAssertEqual(Endpoints.read(home: home, bundled: nil), [:])
        try "PAM_RELAY_URL=https://mine.example\n".write(to: home.appendingPathComponent("familiar.env"), atomically: true, encoding: .utf8)
        XCTAssertEqual(Endpoints.read(home: home, bundled: bundled), ["PAM_RELAY_URL": "https://mine.example"])
    }

    func testJoinTokenFallsBackToTheCompatToken() async throws {
        XCTAssertEqual(Endpoints.defaultJoinToken, "familiar-join-v1")
        XCTAssertEqual(Endpoints.token(nil), "familiar-join-v1")
        XCTAssertEqual(Endpoints.token("  \n"), "familiar-join-v1")
        XCTAssertEqual(Endpoints.token("  k1\n"), "k1")
    }

    func testCheckOnlyAcceptsHttpsDomainOrLoopbackHttp() async throws {
        XCTAssertEqual(Endpoints.check(" https://relay.example.com/ "), "https://relay.example.com")
        XCTAssertEqual(Endpoints.check("http://127.0.0.1:8787"), "http://127.0.0.1:8787")
        for bad in ["http://relay.example.com", "https://u:p@x.example", "https://x.example/path", "https://x.example?a=1", "https://x.example#f", "x.example", "", "   "] {
            XCTAssertNil(Endpoints.check(bad), bad)
        }
        XCTAssertNil(Endpoints.check(nil))
    }

    func testDefaultsAreTheOfficialOnes() async throws {
        XCTAssertEqual(Endpoints.defaultSite, "https://familiar.yoliyoli.uk")  // 和 web / Android / Core / 站点的内置默认同值，core/tests/test_endpoint_guard.py 会核
        XCTAssertEqual(Endpoints.defaultRelay, "https://relay.yoliyoli.uk")
    }

    func testRebaseSiteSwapsOnlyTheOfficialPrefix() async throws {
        let hosting = Endpoints.defaultSite + "/hosting"
        XCTAssertEqual(Endpoints.rebaseSite(hosting, site: Endpoints.defaultSite), hosting)
        XCTAssertEqual(Endpoints.rebaseSite(hosting, site: "https://my.example"), "https://my.example/hosting")
        XCTAssertEqual(Endpoints.rebaseSite("https://other.example/x", site: "https://my.example"), "https://other.example/x")
    }

    func testRebaseTextSwapsAddressAndBareHost() {
        let t = "看 https://familiar.yoliyoli.uk/download ；familiar.yoliyoli.uk 连不上就换"
        XCTAssertEqual(Endpoints.rebaseText(t, site: Endpoints.defaultSite), t)
        XCTAssertEqual(Endpoints.rebaseText(t, site: "https://my.example"), "看 https://my.example/download ；my.example 连不上就换")
    }
}
