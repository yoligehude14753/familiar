import XCTest
@testable import PamMac

/// 同 scripts/test_sslip_host.sh（只有命令行工具时跑那个）：sslip 主机名→IP 的规则和 Android SslipDns.kt 一致
final class SslipHostTests: XCTestCase {
    func testDashedIPv4() {
        XCTAssertEqual(SslipHost.ip("familiar.203-0-113-7.sslip.io"), "203.0.113.7")
        XCTAssertEqual(SslipHost.ip("203-0-113-7.sslip.io"), "203.0.113.7")
        XCTAssertEqual(SslipHost.ip("a.b.10-0-0-1.sslip.io"), "10.0.0.1")
        XCTAssertEqual(SslipHost.ip("FAMILIAR.1-2-3-4.SSLIP.IO"), "1.2.3.4")
        XCTAssertEqual(SslipHost.ip("x.001-002-003-004.sslip.io"), "1.2.3.4")
    }

    func testNotSslipFallsBackToSystemDNS() {
        for h in ["familiar.256-1-1-1.sslip.io", "familiar.1-2-3.sslip.io", "familiar.1-2-3-4-5.sslip.io", "familiar.1-2-3-x.sslip.io",
                  "familiar.1-2-3-4.sslip.io.evil.com", "familiar.example.com", "sslip.io", "1.2.3.4"] {
            XCTAssertNil(SslipHost.ip(h), h)
        }
    }

    func testURL() {
        XCTAssertTrue(SslipHost.isSslip(URL(string: "https://familiar.203-0-113-7.sslip.io:8443/v1/health")!))
        XCTAssertFalse(SslipHost.isSslip(URL(string: "https://familiar.example.com/v1/health")!))
    }

    func testFallbackSessionKeepsRelayDelegate() {
        let session = SslipHost.makeSession(proxyPort: nil)
        XCTAssertFalse(session === URLSession.shared)
        XCTAssertTrue(session.delegate === SslipURLProtocol.relay)
        session.invalidateAndCancel()
    }

    func testParseConnect() {
        let c = SslipHost.parseConnect("CONNECT familiar.1-2-3-4.sslip.io:8443 HTTP/1.1")
        XCTAssertEqual(c?.host, "familiar.1-2-3-4.sslip.io"); XCTAssertEqual(c?.port, 8443)
        XCTAssertEqual(SslipHost.parseConnect("CONNECT example.com HTTP/1.1")?.port, 443)
        XCTAssertNil(SslipHost.parseConnect("GET / HTTP/1.1"))
        XCTAssertNil(SslipHost.parseConnect("CONNECT :8443 HTTP/1.1"))
    }
}
