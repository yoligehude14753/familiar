import XCTest
@testable import PamMac

final class ShellTrustTests: XCTestCase {
    func testOnlyBundledEntryCanOwnTheBridge() {
        for text in ["app://familiar/index.html", "app://familiar/index.html?_r=2#/settings", "app://familiar/index.html#join=abc"] {
            let url = URL(string: text)
            XCTAssertTrue(ShellTrust.isEntry(url), text)
            XCTAssertTrue(ShellTrust.allowsMessage("ready", from: url, showingError: false))
            XCTAssertFalse(ShellTrust.allowsMessage("ready", from: url, showingError: true))
        }
        for text in ["https://familiar.example.com/", "http://127.0.0.1:18820/", "https://relay.example/h/abcdefghijklmnop",
                     "app://familiar.evil/index.html", "app://wrong@familiar/index.html", "app://familiar:123/index.html",
                     "app://familiar/assets/main.js", "app://familiar/", "about:blank", "file:///tmp/index.html", "data:text/html,x"] {
            let url = URL(string: text)
            XCTAssertFalse(ShellTrust.isEntry(url), text)
            XCTAssertFalse(ShellTrust.allowsMessage("session.save", from: url, showingError: false), text)
        }
        XCTAssertFalse(ShellTrust.isEntry(nil))
    }

    func testErrorPageCanOnlyRetryOrCopyLog() {
        let blank = URL(string: "about:blank")
        for type in ["reload", "copy_log"] {
            XCTAssertTrue(ShellTrust.allowsMessage(type, from: blank, showingError: true))
            XCTAssertFalse(ShellTrust.allowsMessage(type, from: blank, showingError: false))
        }
        for type in ["session.save", "ready", "reset", "permissions.set"] {
            XCTAssertFalse(ShellTrust.allowsMessage(type, from: blank, showingError: true))
        }
    }

    func testMediaOriginsAreNotPageOrigins() {
        XCTAssertEqual(ShellTrust.mediaOrigin("http://127.0.0.1:18820/v1/a?q=1#t"), "http://127.0.0.1:18820")
        XCTAssertEqual(ShellTrust.mediaOrigin("http://[::1]:18820/"), "http://[::1]:18820")
        XCTAssertNil(ShellTrust.mediaOrigin("https://user@host/"))
        XCTAssertNil(ShellTrust.mediaOrigin("https://*.example.com/"))
        XCTAssertNil(ShellTrust.mediaOrigin("https://relay.example/h/abcdefghijklmnop"))
        XCTAssertNil(ShellTrust.mediaOrigin("file:///tmp/file"))
    }

    func testNativeAssignmentChecksTheEntryDocument() {
        let js = ShellTrust.nativeAssignment(json: "{\"session\":null}")
        XCTAssertTrue(js.contains("location.protocol === \"app:\""))
        XCTAssertTrue(js.contains("location.host === \"familiar\""))
        XCTAssertTrue(js.contains("location.pathname === \"/index.html\""))
        XCTAssertFalse(js.contains("location.origin"))
    }
}
