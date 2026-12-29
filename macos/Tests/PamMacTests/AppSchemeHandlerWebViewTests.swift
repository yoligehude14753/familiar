// 包内前端供源（app://familiar/*）的守卫测试（P14 / P7）：路径穿越、符号链接逃逸、MIME、404 与首屏来源判定。
// 覆盖 AppSchemeHandler.resolve / reply / mimeType 与 ShellTrust.isBundledPage —— 都是纯函数，不需要真 WKWebView。
// 本机只有 CommandLineTools 时跑不了 XCTest（与 swift build 同一条已知问题），测试随 release 构建一起保留：
// 有完整 Xcode 的机器上 `swift test --package-path macos --filter AppSchemeHandlerWebViewTests` 直接可跑。
import XCTest
@testable import PamMac

final class AppSchemeHandlerWebViewTests: XCTestCase {
    private var root: URL!
    private var outside: URL!

    override func setUpWithError() throws {
        let base = FileManager.default.temporaryDirectory.appendingPathComponent("w07-scheme-\(UUID().uuidString)", isDirectory: true)
        root = base.appendingPathComponent("Core/web", isDirectory: true)
        outside = base.appendingPathComponent("outside", isDirectory: true)
        try FileManager.default.createDirectory(at: root.appendingPathComponent("assets", isDirectory: true), withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: outside, withIntermediateDirectories: true)
        try "<!doctype html><title>familiar</title>".write(to: root.appendingPathComponent("index.html"), atomically: true, encoding: .utf8)
        try "console.log(1)".write(to: root.appendingPathComponent("assets/index-abc.js"), atomically: true, encoding: .utf8)
        try "secret".write(to: outside.appendingPathComponent("secret.txt"), atomically: true, encoding: .utf8)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: root.deletingLastPathComponent())
    }

    // MARK: 路径穿越 / 逃逸

    func testRejectsTraversal() {
        for path in ["/../outside/secret.txt", "/assets/../../outside/secret.txt", "/%2e%2e/outside/secret.txt",
                     "/%2e%2e%2foutside%2fsecret.txt", "/./index.html", "/assets/./index-abc.js"] {
            XCTAssertNil(AppSchemeHandler.resolve(path: path, root: root), "必须拒绝：\(path)")
        }
    }

    func testRejectsAbsoluteAndForeignSyntax() {
        for path in ["/etc/passwd", "//etc/passwd", "/C:/Windows/win.ini", "/assets\\\\index-abc.js", "/index.html\0"] {
            XCTAssertNil(AppSchemeHandler.resolve(path: path, root: root), "必须拒绝：\(path)")
        }
    }

    func testRejectsSymlinkEscape() throws {
        // 包内被塞进一条指向包外的软链：解析符号链接后不在根目录里，不能供
        let link = root.appendingPathComponent("escape.txt")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: outside.appendingPathComponent("secret.txt"))
        XCTAssertNil(AppSchemeHandler.resolve(path: "/escape.txt", root: root))
    }

    func testServesFilesInsideRoot() {
        XCTAssertEqual(AppSchemeHandler.resolve(path: "/index.html", root: root)?.lastPathComponent, "index.html")
        XCTAssertEqual(AppSchemeHandler.resolve(path: "/assets/index-abc.js", root: root)?.lastPathComponent, "index-abc.js")
        XCTAssertEqual(AppSchemeHandler.resolve(path: "/", root: root)?.lastPathComponent, "index.html")
        XCTAssertEqual(AppSchemeHandler.resolve(path: "/assets/index%2Dabc.js", root: root)?.lastPathComponent, "index-abc.js")
    }

    // MARK: 回包

    func testRejectsOtherSchemeAndHost() {
        XCTAssertEqual(AppSchemeHandler.reply(for: URL(string: "app://evil/index.html"), root: root).status, 404)
        XCTAssertEqual(AppSchemeHandler.reply(for: URL(string: "file:///etc/passwd"), root: root).status, 404)
        XCTAssertEqual(AppSchemeHandler.reply(for: nil, root: root).status, 404)
    }

    func testEntryPageCarriesMimeCspAndNoCache() {
        let r = AppSchemeHandler.reply(for: URL(string: "app://familiar/index.html"), root: root)
        XCTAssertEqual(r.status, 200)
        XCTAssertEqual(r.headers["Content-Type"], "text/html; charset=utf-8")
        XCTAssertEqual(r.headers["Cache-Control"], "no-cache")
        XCTAssertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        let csp = r.headers["Content-Security-Policy"] ?? ""
        XCTAssertTrue(csp.contains("default-src 'self'"), csp)
        XCTAssertTrue(csp.contains("object-src 'none'"), csp)
        XCTAssertTrue(csp.contains("connect-src"), csp)
        XCTAssertEqual(String(decoding: r.body, as: UTF8.self), "<!doctype html><title>familiar</title>")
    }

    func testOnlyBoundOriginsCanSupplyMediaAndFrames() {
        let r = AppSchemeHandler.reply(for: AppSchemeHandler.entryURL, root: root,
            coreURLs: ["http://127.0.0.1:18820", "https://example.test/", "https://relay.example/h/abcdefghijklmnop"])
        let csp = r.headers["Content-Security-Policy"] ?? ""
        for kind in ["img-src", "media-src", "frame-src"] {
            XCTAssertTrue(csp.contains("\(kind) 'self' data: blob: http://127.0.0.1:18820 https://example.test"), csp)
        }
        XCTAssertTrue(csp.contains("script-src 'self' 'unsafe-inline' blob:;"), csp)
        XCTAssertTrue(csp.contains("https://player.bilibili.com"), csp)
        XCTAssertFalse(csp.contains("relay.example"))
    }

    func testMiliArtworkRevalidatesWithoutDisablingHashedAssetCache() throws {
        let path = "mili/00-white/00-idle.webp"
        let file = root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data([1, 2, 3]).write(to: file)
        let art = AppSchemeHandler.reply(for: URL(string: "app://familiar/\(path)"), root: root)
        XCTAssertEqual(art.headers["Content-Type"], "image/webp")
        XCTAssertEqual(art.headers["Cache-Control"], "no-cache")
        let js = AppSchemeHandler.reply(for: URL(string: "app://familiar/assets/index-abc.js"), root: root)
        XCTAssertEqual(js.headers["Cache-Control"], "public, max-age=31536000, immutable")
    }

    func testMissingAssetIs404NotTheEntryPage() {
        // 带扩展名的缺失资源必须是 404：拿 index.html 顶上会让 <script> 收到 text/html，错得比 404 还难查
        XCTAssertEqual(AppSchemeHandler.reply(for: URL(string: "app://familiar/assets/index-gone.js"), root: root).status, 404)
        // 无扩展名的路径回落到入口页（hash 路由页面自己处理）
        XCTAssertEqual(AppSchemeHandler.reply(for: URL(string: "app://familiar/some/route"), root: root).status, 200)
    }

    func testTraversalThroughReplyIs404() {
        XCTAssertEqual(AppSchemeHandler.reply(for: URL(string: "app://familiar/../outside/secret.txt"), root: root).status, 404)
        XCTAssertEqual(AppSchemeHandler.reply(for: URL(string: "app://familiar/%2e%2e/outside/secret.txt"), root: root).status, 404)
    }

    func testMissingRootIs404() {
        XCTAssertEqual(AppSchemeHandler.reply(for: URL(string: "app://familiar/index.html"), root: nil).status, 404)
    }

    // MARK: MIME

    func testMimeTypes() {
        XCTAssertEqual(AppSchemeHandler.mimeType(forExtension: "html"), "text/html; charset=utf-8")
        XCTAssertEqual(AppSchemeHandler.mimeType(forExtension: "JS"), "text/javascript; charset=utf-8")
        XCTAssertEqual(AppSchemeHandler.mimeType(forExtension: "css"), "text/css; charset=utf-8")
        XCTAssertEqual(AppSchemeHandler.mimeType(forExtension: "json"), "application/json; charset=utf-8")
        XCTAssertEqual(AppSchemeHandler.mimeType(forExtension: "woff2"), "font/woff2")
        XCTAssertEqual(AppSchemeHandler.mimeType(forExtension: "wasm"), "application/wasm")
        XCTAssertEqual(AppSchemeHandler.mimeType(forExtension: "png"), "image/png")
    }

    // MARK: 首屏来源判定（ShellTrust 只信 app://familiar）

    func testModeDoesNotDependOnTransport() {
        XCTAssertEqual(ShellPageMode(firstOpen: true, hasSession: false), .firstOpen)
        XCTAssertEqual(ShellPageMode(firstOpen: true, hasSession: true), .firstOpen)
        XCTAssertEqual(ShellPageMode(firstOpen: false, hasSession: false), .pending)
        XCTAssertEqual(ShellPageMode(firstOpen: false, hasSession: true), .session)
        XCTAssertFalse(ShellPageMode.session.needsReload(to: .pending), "断网时保留草稿和聊天界面")
        XCTAssertFalse(ShellPageMode.session.needsReload(to: .session), "切换网络线路不重载网页")
        XCTAssertTrue(ShellPageMode.session.needsReload(to: .firstOpen), "重置后回到未登录页面")
        XCTAssertTrue(ShellPageMode.pending.needsReload(to: .session), "恢复会话后注入新身份")
        XCTAssertTrue(ShellPageMode.firstOpen.needsReload(to: .pending))
    }

    func testBundledPageTrust() {
        XCTAssertTrue(ShellTrust.isBundledPage(URL(string: "app://familiar/index.html")))
        XCTAssertTrue(ShellTrust.isBundledPage(URL(string: "app://familiar/assets/index-abc.js")))
        XCTAssertFalse(ShellTrust.isBundledPage(URL(string: "app://evil/index.html")))
        XCTAssertFalse(ShellTrust.isBundledPage(URL(string: "app://familiar.evil.example/index.html")))
        XCTAssertFalse(ShellTrust.isBundledPage(URL(string: "https://familiar/index.html")))
        XCTAssertTrue(ShellTrust.isEntry(URL(string: "app://familiar/index.html")), "首屏没有入口时也要能发桥消息")
    }
}
