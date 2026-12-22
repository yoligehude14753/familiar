import Foundation
import XCTest
@testable import PamMac

/// E7 / E6 / B1 Mac 的三条判定（都用纯函数，不联网、不碰真 Core）：
///   ① 更新清单 / 安装包只走 https 或「回环 / 局域网 / tailscale」的 http，公网明文一律不认；
///   ② remote.build 必须**严格大于**本机（相等 = 装完还是同号 = 无限更新循环；更小 = 降级包）；
///   ③ 本机回环口令（core.json 的 token → X-Pam-Local）只发给本机核，绝不发给中继 / 公网入口。
final class UpdaterTransportTests: XCTestCase {

    // MARK: ① 传输方式

    func testHTTPSAlwaysAllowed() {
        XCTAssertTrue(UpdatePolicy.transportAllowed("https://dl.example.com/v1/app/i/abc/x.zip"))
        XCTAssertTrue(UpdatePolicy.transportAllowed(" https://203.0.113.9:8443/x.zip "))
    }

    func testLoopbackAndLANPlaintextAllowed() {
        for u in ["http://127.0.0.1:18820/v1/app/x.zip",
                  "http://localhost:18820/v1/app/x.zip",
                  "http://192.168.1.20:18820/v1/app/x.zip",
                  "http://10.0.0.5:18820/x.zip",
                  "http://172.16.3.4:18820/x.zip",
                  "http://100.64.12.7:18820/x.zip",       // tailscale CGNAT
                  "http://169.254.9.9:18820/x.zip",       // 链路本地
                  "http://mac-mini.local:18820/x.zip",    // mDNS
                  "http://[::1]:18820/x.zip"] {
            XCTAssertTrue(UpdatePolicy.transportAllowed(u), "局域网 / 回环的明文 http 必须放行：\(u)")
        }
    }

    func testPublicPlaintextRejected() {
        for u in ["http://59.110.42.197:28810/v1/app/x.zip",
                  "http://dl.example.com/v1/app/x.zip",
                  "http://8.8.8.8/x.zip"] {
            XCTAssertFalse(UpdatePolicy.transportAllowed(u), "公网明文 http 一个字节都不下：\(u)")
        }
    }

    func testUnknownSchemeRejected() {
        for u in ["ftp://example.com/x.zip", "file:///tmp/x.zip", "", "   ", "not a url"] {
            XCTAssertFalse(UpdatePolicy.transportAllowed(u), "认不出的传输方式一律不认：\(u)")
        }
    }

    /// Updater.directURL 是下载地址的第一道闸：公网明文 http 返回 nil（调用方退到「这一版不可用」）
    func testDirectURLRejectsPublicPlaintext() {
        XCTAssertEqual(Updater.directURL("https://dl.example.com/a.zip"), "https://dl.example.com/a.zip")
        XCTAssertEqual(Updater.directURL("http://192.168.1.20:18820/a.zip"), "http://192.168.1.20:18820/a.zip")
        XCTAssertNil(Updater.directURL("http://59.110.42.197:28810/a.zip"), "公网明文：不认")
        XCTAssertNil(Updater.directURL("/v1/app/i/abc/a.zip"), "相对地址不在这里判")
        XCTAssertNil(Updater.directURL(""))
        XCTAssertNil(Updater.directURL(nil))
    }

    // MARK: ② 严格递增

    func testStrictUpgrade() {
        XCTAssertTrue(UpdatePolicy.isUpgrade(remote: 11, local: 10))
        XCTAssertFalse(UpdatePolicy.isUpgrade(remote: 10, local: 10), "相等 → 装完还是同号，等于无限更新循环")
        XCTAssertFalse(UpdatePolicy.isUpgrade(remote: 9, local: 10), "更小 → 降级包")
        XCTAssertFalse(UpdatePolicy.isUpgrade(remote: 11, local: 0), "本机 build 读不到（≤0）绝不升级")
    }

    func testDecideNeverDownloadsSameOrOlderBuild() {
        XCTAssertEqual(UpdatePolicy.decide(manifest: 10, current: 10, ready: nil).next, .latest)
        XCTAssertEqual(UpdatePolicy.decide(manifest: 9, current: 10, ready: nil).next, .latest)
        XCTAssertEqual(UpdatePolicy.decide(manifest: 11, current: 10, ready: nil).next, .download)
    }

    // MARK: ③ 本机回环口令

    func testTokenReadFromCoreJSON() throws {
        let dir = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("pam-localauth-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let f = dir.appendingPathComponent("core.json")

        XCTAssertNil(LocalAuth.readToken(f), "文件不存在 → nil（Core 还没起）")
        try #"{"pid":1,"port":18820,"role":"serve"}"#.write(to: f, atomically: true, encoding: .utf8)
        XCTAssertNil(LocalAuth.readToken(f), "没有 token 字段 → nil")
        try #"{"pid":1,"port":18820,"role":"serve","token":"aB3x-local-9Q"}"#.write(to: f, atomically: true, encoding: .utf8)
        XCTAssertEqual(LocalAuth.readToken(f), "aB3x-local-9Q")
        try "not json".write(to: f, atomically: true, encoding: .utf8)
        XCTAssertNil(LocalAuth.readToken(f), "坏文件按「没有口令」处理，不崩")
    }

    /// 只有「回环 + 本机核端口」才算本机核；别的端口 / 别的机器一个头都不加
    func testLocalCoreDetection() {
        let port = SoloCore.port
        XCTAssertTrue(LocalAuth.isLocalCore("http://127.0.0.1:\(port)"))
        XCTAssertTrue(LocalAuth.isLocalCore("http://localhost:\(port)"))
        XCTAssertFalse(LocalAuth.isLocalCore("http://127.0.0.1:\(port + 1)"), "别的本机服务不是本机核")
        XCTAssertFalse(LocalAuth.isLocalCore("http://192.168.1.20:\(port)"), "局域网入口不带本机口令")
        XCTAssertFalse(LocalAuth.isLocalCore("https://relay.example/h/abcdefghijklmnop"))
        XCTAssertFalse(LocalAuth.isLocalCore(""))
        XCTAssertEqual(LocalAuth.header, "X-Pam-Local", "头名与 Core 的 cli_local.HEADER 一致（跨路契约第 1 条）")
        XCTAssertTrue(LocalAuth.headers(base: "http://192.168.1.20:\(port)").isEmpty, "非本机核：不加头")
    }
}
