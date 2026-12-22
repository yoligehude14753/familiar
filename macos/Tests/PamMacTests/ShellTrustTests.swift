import XCTest
@testable import PamMac

final class ShellTrustTests: XCTestCase {
    private let entry = "https://familiar.example.com/"

    func testSameOriginIsTrusted() {
        XCTAssertTrue(ShellTrust.trusted(URL(string: "https://familiar.example.com/#/chat?s=1"), base: entry))
        XCTAssertTrue(ShellTrust.trusted(URL(string: "https://familiar.example.com:443/x"), base: entry), "默认端口写不写都是同一来源")
        XCTAssertTrue(ShellTrust.trusted(URL(string: "http://127.0.0.1:38421/"), base: "http://127.0.0.1:38421/"))
    }

    /// Lean mac_ext_gets_session_and_bridge：主页面被带到别的网站，不能拿到令牌、不能发桥消息
    func testUserInfoTrickIsRejected() {
        XCTAssertFalse(ShellTrust.trusted(URL(string: "https://familiar.example.com@evil.example/"), base: entry))
        XCTAssertFalse(ShellTrust.trusted(URL(string: "https://familiar.example.com.evil.example/"), base: entry))
        XCTAssertFalse(ShellTrust.trusted(URL(string: "https://evil.example/"), base: entry))
    }

    func testDifferentPortOrSchemeIsRejected() {
        XCTAssertFalse(ShellTrust.trusted(URL(string: "https://familiar.example.com:8443/"), base: entry))
        XCTAssertFalse(ShellTrust.trusted(URL(string: "http://familiar.example.com/"), base: entry))
        XCTAssertFalse(ShellTrust.trusted(URL(string: "http://127.0.0.1:38422/"), base: "http://127.0.0.1:38421/"))
    }

    func testOwnFallbackPageIsTrusted() {
        XCTAssertTrue(ShellTrust.trusted(URL(string: "about:blank"), base: entry))
        XCTAssertTrue(ShellTrust.trusted(URL(string: "about:blank"), base: nil), "兜底页在入口还没定时也要能发「重试」")
    }

    func testOtherSchemesAndMissingBaseAreRejected() {
        XCTAssertFalse(ShellTrust.trusted(URL(string: "https://familiar.example.com/"), base: nil))
        XCTAssertFalse(ShellTrust.trusted(URL(string: "file:///etc/passwd"), base: entry))
        XCTAssertFalse(ShellTrust.trusted(URL(string: "data:text/html,x"), base: entry))
        XCTAssertFalse(ShellTrust.trusted(nil, base: entry))
    }

    func testNativeAssignmentIsGuardedByOrigin() {
        let js = ShellTrust.nativeAssignment(json: "{\"session\":1}", base: "https://familiar.example.com:8443/")
        XCTAssertEqual(js, "if (location.origin === \"https://familiar.example.com:8443\") { window.__PAM_NATIVE__ = {\"session\":1}; }")
        XCTAssertEqual(ShellTrust.nativeAssignment(json: "{}", base: nil), "", "入口没定不注入令牌")
    }

    /// 四个关口真的都接了 ShellTrust（去掉任何一处，这条就变红）
    func testAllGatesUseShellTrust() {
        guard let src = try? String(contentsOfFile: "Sources/PamMac/WebView.swift", encoding: .utf8) else { return XCTAssertTrue(false, "读不到 WebView.swift（要在 macos/ 下跑）") }
        guard let handler = src.range(of: "didReceive message: WKScriptMessage) async -> (Any?, String?)") else { return XCTAssertTrue(false, "找不到桥的入口函数") }
        let body = String(src[handler.upperBound...])
        guard let gate = body.range(of: "guard message.frameInfo.isMainFrame, ShellTrust.trusted(message.frameInfo.request.url, base: loadedBase)"),
              let dispatch = body.range(of: "switch (body[\"type\"]") else { return XCTAssertTrue(false, "桥入口里没有 ShellTrust 或 switch") }
        XCTAssertTrue(gate.lowerBound < dispatch.lowerBound, "ShellTrust 必须在按类型分发之前")
        XCTAssertTrue(src.contains("if ShellTrust.trusted(url, base: loadedBase) { return .allow }"), "主页面导航要过 ShellTrust")
        XCTAssertTrue(src.contains("ShellTrust.nativeAssignment(json: nativeJSON(), base: loadedBase)"), "注入要过 ShellTrust")
        XCTAssertFalse(src.contains("window.__PAM_NATIVE__ = \\(nativeJSON())"), "不能再无条件注入 __PAM_NATIVE__")
        XCTAssertFalse(src.contains("web.evaluateJavaScript(\"window.pamNative"), "往页面推 pamNative 一律走 push()")
    }
}
