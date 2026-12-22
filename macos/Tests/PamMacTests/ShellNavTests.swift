import XCTest
@testable import PamMac

final class ShellNavTests: XCTestCase {
    func testRunningListsBusySessionsThenRunningTasks() {
        let sessions: [[String: Any]] = [
            ["session_id": "main", "is_primary": true, "title": "", "status": "working", "background": 0],
            ["session_id": "s1", "title": "查机票", "status": "idle", "background": 0],
            ["session_id": "s2", "title": "  ", "status": "needs_approval", "background": 0],
            ["session_id": "s3", "title": "整理照片", "status": "idle", "background": 2],
        ]
        let tasks: [[String: Any]] = [
            ["job_id": "j1", "name": "每日简报", "state": "running"],
            ["job_id": "j2", "name": "周报", "state": "active"],
        ]
        let r = ShellNav.running(sessions: sessions, tasks: tasks)
        XCTAssertEqual(r.map(\.title), ["主要聊天", "旁聊", "整理照片", "每日简报"])
        XCTAssertEqual(r.map(\.detail), ["正在回复", "等你确认", "后台 2 项", "定时任务运行中"])
        XCTAssertEqual(r.map(\.route), ["#/chat", "#/chat?s=s2", "#/chat?s=s3", "#/goals"])
    }

    func testRunningEmptyWhenAllIdle() {
        XCTAssertTrue(ShellNav.running(sessions: [["session_id": "main", "is_primary": true, "status": "idle"]], tasks: []).isEmpty)
    }

    func testChatHashEscapesSessionID() {
        XCTAssertEqual(ShellNav.chatHash(nil), "#/chat")
        XCTAssertEqual(ShellNav.chatHash("main"), "#/chat")
        XCTAssertEqual(ShellNav.chatHash("a b&c"), "#/chat?s=a%20b%26c")
    }

    func testSideOrderSkipsMainArchivedUnlisted() {
        let s: [[String: Any]] = [
            ["session_id": "main", "is_primary": true], ["session_id": "a"], ["session_id": "b", "listed": false],
            ["session_id": "c", "archived": true], ["session_id": "d", "listed": true],
        ]
        XCTAssertEqual(ShellNav.sideOrder(s), ["a", "d"])
    }

    func testCycleWrapsAndStartsFromEnds() {
        let o = ["a", "b", "c"]
        XCTAssertEqual(ShellNav.cycle(o, current: "b", step: 1), "c")
        XCTAssertEqual(ShellNav.cycle(o, current: "c", step: 1), "a")
        XCTAssertEqual(ShellNav.cycle(o, current: "a", step: -1), "c")
        XCTAssertEqual(ShellNav.cycle(o, current: nil, step: 1), "a")
        XCTAssertEqual(ShellNav.cycle(o, current: nil, step: -1), "c")
        XCTAssertEqual(ShellNav.cycle(o, current: "gone", step: 1), "a")
        XCTAssertNil(ShellNav.cycle([], current: "a", step: 1))
    }

    func testCurrentSide() {
        XCTAssertEqual(ShellNav.currentSide(route: "chat?s=abc&m=m1"), "abc")
        XCTAssertNil(ShellNav.currentSide(route: "chat"))
        XCTAssertNil(ShellNav.currentSide(route: "chat?s=main"))
        XCTAssertNil(ShellNav.currentSide(route: "chat?s=new"))
        XCTAssertNil(ShellNav.currentSide(route: "feed"))
    }

    func testFocusesComposerOnlyOnChatPages() {
        XCTAssertTrue(ShellNav.focusesComposer(route: "chat"))
        XCTAssertTrue(ShellNav.focusesComposer(route: "chat?s=abc"))
        XCTAssertFalse(ShellNav.focusesComposer(route: "chat?s=new"))
        XCTAssertFalse(ShellNav.focusesComposer(route: "settings?p=about"))
        XCTAssertFalse(ShellNav.focusesComposer(route: ""))
    }

    func testDoubleClickFollowsSystemPreference() {
        XCTAssertEqual(ShellNav.doubleClick(nil), .zoom)
        XCTAssertEqual(ShellNav.doubleClick("Maximize"), .zoom)
        XCTAssertEqual(ShellNav.doubleClick("Fill"), .zoom)
        XCTAssertEqual(ShellNav.doubleClick("Minimize"), .minimize)
        XCTAssertEqual(ShellNav.doubleClick("None"), .none)
    }
}
