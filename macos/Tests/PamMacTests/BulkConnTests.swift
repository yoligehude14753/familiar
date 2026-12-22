import XCTest
@testable import PamMac

/// 大文件的第二条加密连接（X41）：选路（没有直连入口才开）、中继地址带 kind=bulk、连续失败两次换回聊天隧道。握手 / 空闲关闭在 CI 上不连真 Core，这里只测纯规则
final class BulkConnTests: XCTestCase {
    private let mb8: Int64 = 8 << 20
    private func entry(_ url: String, _ kind: String?) -> RosterEntry { RosterEntry(core_id: "c", url: url, priority: 0, kind: kind) }

    func testWsURLRelayGetsKindBulkOthersDoNot() {
        XCTAssertEqual(BulkConn.wsURL("https://r.example/h/abcdefghijklmnop"), "wss://r.example/h/abcdefghijklmnop/v1/noise?kind=bulk")
        XCTAssertEqual(BulkConn.wsURL("http://203.0.113.9:28810"), "ws://203.0.113.9:28810/v1/noise")
    }

    func testSecondConnectionOnlyWhenBigAndNoDirectEntryAndNoiseUp() {
        let relay = "https://r.example/h/abcdefghijklmnop"
        let only = [entry(relay, "relay")]
        let conn = BulkRoute.Base(url: BulkRoute.connBase, direct: false, conn: true)
        XCTAssertEqual(BulkRoute.bases(active: relay, roster: only, size: 200 << 20, minBytes: mb8, tunnelUp: true).first, conn)
        XCTAssertEqual(BulkRoute.bases(active: relay, roster: only, size: mb8, minBytes: mb8, tunnelUp: true).first, conn)  // 正好到阈值算大文件
        XCTAssertFalse(BulkRoute.bases(active: relay, roster: only, size: mb8 - 1, minBytes: mb8, tunnelUp: true).contains { $0.conn })
        XCTAssertFalse(BulkRoute.bases(active: relay, roster: only, size: 200 << 20, minBytes: mb8, tunnelUp: false).contains { $0.conn })  // Noise 没连上
        let withHttps = only + [entry("https://pub.example", "public")]
        XCTAssertFalse(BulkRoute.bases(active: relay, roster: withHttps, size: 200 << 20, minBytes: mb8, tunnelUp: true).contains { $0.conn })  // 有直连入口：不开
    }

    func testSecondConnectionFailsOverToChatTunnelAfterTwoFailures() {
        let conn = BulkRoute.Base(url: BulkRoute.connBase, direct: false, conn: true)
        let chat = BulkRoute.Base(url: "https://r.example/h/abcdefghijklmnop", direct: false)
        var f = BulkRoute.Failover([conn, chat])
        XCTAssertFalse(f.failed(URLError(.networkConnectionLost)))  // 第一次：同一条再取票重连，偏移不动
        XCTAssertEqual(f.current, conn)
        XCTAssertTrue(f.failed(URLError(.networkConnectionLost)))   // 连续第二次：换到聊天隧道
        XCTAssertEqual(f.current, chat)
        XCTAssertEqual(conn.headerValue, "conn")
        XCTAssertNil(chat.headerValue)
    }

    /// 共享用例 proto/vectors/bulk_route.json（web / Android 读同一份）：换路只往后走、到隧道为止，不回绕（S07-F3）
    func testSharedBulkRouteVectors() throws {
        let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("../../../proto/vectors/bulk_route.json")
        let vec = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? [String: Any])
        for c in try XCTUnwrap(vec["cases"] as? [[String: Any]]) {
            let input = try XCTUnwrap(c["input"] as? [String: Any])
            let bases = try XCTUnwrap(input["bases"] as? [String]).map { k -> BulkRoute.Base in
                k == "direct" ? BulkRoute.Base(url: "https://a.example", direct: true)
                    : k == "conn" ? BulkRoute.Base(url: BulkRoute.connBase, direct: false, conn: true) : BulkRoute.Base(url: "https://a.example", direct: false)
            }
            var f = BulkRoute.Failover(bases)
            let got = try XCTUnwrap(input["events"] as? [String]).map { e -> Int in
                switch e {
                case "ok": f.ok()
                case "hard": f.failed(URLError(.timedOut))
                default: f.failed(URLError(.networkConnectionLost))
                }
                return min(f.index, bases.count - 1)
            }
            XCTAssertEqual(got, c["expect"] as? [Int], c["name"] as? String ?? "")
        }
    }

    func testLoopbackCountsAsDirectAndBusyWait() {
        let local = "http://127.0.0.1:18810"
        XCTAssertEqual(BulkRoute.bases(active: local, roster: [], size: 200 << 20, minBytes: mb8).first, BulkRoute.Base(url: local, direct: true))  // S07-F2
        XCTAssertEqual(BulkRoute.busyWaitNanos("3"), 3_000_000_000)
        XCTAssertEqual(BulkRoute.busyWaitNanos(nil), 2_000_000_000)
        XCTAssertEqual(BulkRoute.busyWaitNanos("999"), 30_000_000_000)
    }
}
