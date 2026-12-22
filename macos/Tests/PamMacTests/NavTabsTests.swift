import XCTest
@testable import PamMac

final class NavTabsTests: XCTestCase {
    var d: UserDefaults!
    var suite = ""
    override func setUp() { suite = "pam.test.navtabs.\(UUID().uuidString)"; d = UserDefaults(suiteName: suite)! }
    override func tearDown() { d.removePersistentDomain(forName: suite) }

    func testMissingIsUnknown() { XCTAssertNil(NavTabs.load(from: d)) }

    func testStoreThenLoad() {
        XCTAssertEqual(NavTabs.store(["主要聊天", "日记", "产物"], to: d) ?? [], ["主要聊天", "日记", "产物"])
        XCTAssertEqual(NavTabs.load(from: d) ?? [], ["主要聊天", "日记", "产物"])
    }

    func testEmptyNamesDropped() {
        XCTAssertEqual(NavTabs.store(["", "动态", ""], to: d) ?? [], ["动态"])
        XCTAssertEqual(NavTabs.load(from: d) ?? [], ["动态"])
    }

    func testInvalidDoesNotOverwrite() {
        NavTabs.store(["主要聊天", "产物"], to: d)
        for bad: Any in [[String](), [""], "主要聊天", 1, [1, 2]] { XCTAssertNil(NavTabs.store(bad, to: d), "\(bad)") }
        XCTAssertEqual(NavTabs.load(from: d) ?? [], ["主要聊天", "产物"])
    }

    func testCorruptStoredValueIsUnknown() {
        d.set("主要聊天", forKey: NavTabs.defaultsKey); XCTAssertNil(NavTabs.load(from: d))
        d.set([String](), forKey: NavTabs.defaultsKey); XCTAssertNil(NavTabs.load(from: d))
    }

    func testKey() { XCTAssertEqual(NavTabs.defaultsKey, "shell.nav.tabs") }
}
