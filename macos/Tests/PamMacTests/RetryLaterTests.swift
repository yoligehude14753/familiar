// Core 回的三个「可以稍后重试」的错误码（timeout / too_large / overloaded，M58）：当「暂时不可用」处理，读类自动重试一次，写类不重试；本地等超时（.bad）不算。
// 跑法：bash macos/scripts/test_own_machine.sh 同一套 swift test（纯逻辑，不连 Core）
import XCTest
@testable import PamMac

final class RetryLaterTests: XCTestCase {
    func testOnlyTheThreeRemoteCodesAreRetryLater() {
        for code in ["timeout", "too_large", "overloaded"] { XCTAssertTrue(CoreError.remote(code, "x").isRetryLater, code) }
        for code in ["busy", "not_found", "bad_request", "internal"] { XCTAssertFalse(CoreError.remote(code, "x").isRetryLater, code) }
        XCTAssertFalse(CoreError.bad(CoreClient.requestTimeoutReason).isRetryLater)  // 本地等超时：不是 Core 回的
        XCTAssertEqual(CoreError.retryLaterCodes, ["timeout", "too_large", "overloaded"])
    }

    func testSetupMessagesKeepDiagnosticsOutOfView() {
        let body = "HTTP 500 /Users/example/private.log"
        XCTAssertEqual(CoreError.http(500, body).localizedDescription, "Agent Computer 暂时无法完成请求，请稍后重试。")
        XCTAssertEqual(CoreHTTPError.other(body).message, "无法传输文件，请重试。")
        XCTAssertEqual(CoreBootDiagnosis.message(.timeout, seconds: 45), "Familiar 在 45 秒内未能启动，请重试。")
        XCTAssertEqual(InstallFailureText.message(for: URLError(.timedOut)), "连接超时，请稍后重试。")
        XCTAssertEqual(InstallFailureText.message(for: CoreError.wrongCore("0123456789abcdef")), "连接的 Agent Computer 与预期不符，请核对后重试。")
    }

    func testOnlyPlainReadsAreRetried() {
        for m in ["goals.list", "goals.get", "chat.history", "core.status"] { XCTAssertTrue(CoreError.isReadMethod(m), m) }
        for m in ["chat.stream", "data.export", "goals.update", "node.register", "sources.publish", "approval.decide"] { XCTAssertFalse(CoreError.isReadMethod(m), m) }
    }

    func testIngestBackoffDoesNotPauseOnRetryLaterCodes() {
        for code in CoreError.retryLaterCodes { XCTAssertNil(IngestFlags.backoffKey(code, source: "s"), code) }  // 下一轮照常重试，不记成失败 / 不暂停
    }
}
