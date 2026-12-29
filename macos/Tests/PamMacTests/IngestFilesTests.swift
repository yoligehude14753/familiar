import Foundation
import XCTest
@testable import PamMac

final class IngestFilesTests: XCTestCase {
    private var tmp: URL!

    override func setUpWithError() throws {
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("pam-ingest-files-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        if let tmp {
            let locked = tmp.appendingPathComponent("Downloads/locked").path
            try? FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: locked)
            try? FileManager.default.removeItem(at: tmp)
        }
    }

    private func writeDoc(_ rel: String, body: String = "x") throws {
        let url = tmp.appendingPathComponent(rel)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(body.utf8).write(to: url)
    }

    func testForwardCapShortCircuitsWithoutFilesystemWalk() throws {
        for i in 0..<25 {
            try writeDoc("Downloads/_pm_deliverable_assets/re/Wake/item-\(i).md")
        }
        let wakeDir = tmp.appendingPathComponent("Downloads/_pm_deliverable_assets/re/Wake").path
        let lockedDir = tmp.appendingPathComponent("Downloads/locked").path
        try FileManager.default.createDirectory(atPath: lockedDir, withIntermediateDirectories: true)
        try FileManager.default.setAttributes([.posixPermissions: 0o000], ofItemAtPath: lockedDir)

        let source = FilesSource(home: tmp.path)
        source.forwardCap = 3
        var listCalls: [String] = []
        source.onList = { listCalls.append($0) }

        source.enqueue(wakeDir, id: 1001, isDir: true)
        source.enqueue(lockedDir, id: 1002, isDir: true)
        for i in 0..<10 {
            source.enqueue(wakeDir + "/item-\(i).md", id: UInt64(1003 + i), isDir: false)
        }
        XCTAssertEqual(source.pendingCount, 12)

        let now = Date(timeIntervalSince1970: 1_762_700_000)
        let day = Int(now.timeIntervalSince1970 / Ingest.day)
        let cursor: [String: String] = [
            "rules": FilesSource.rules,
            "backfill_done": "1",
            "event_id": "1000",
            "fw_d": String(day),
            "fw_n": "3",
        ]

        // limit=5 < pendingCount=12: must still short-circuit in a single batch with 0 walks and more == false
        let batch = try source.next(.forward, cursor: cursor, limit: 5, now: now)
        XCTAssertTrue(listCalls.isEmpty, "list() must not be called once fw_n >= forwardCap")
        XCTAssertFalse(source.permissionDenied, "opendir must not touch locked dir when capped")
        XCTAssertTrue(batch.items.isEmpty)
        XCTAssertFalse(batch.more)
        XCTAssertEqual(batch.cursor["event_id"], "1012")
        XCTAssertEqual(batch.cursor["fw_d"], String(day))
        XCTAssertEqual(batch.cursor["fw_n"], "3")

        source.committed(batch.cursor)
        XCTAssertEqual(source.pendingCount, 0)
    }

    func testIngestRunnerDrainsPendingWithoutSpinWhenForwardCapReached() async throws {
        let wakeDir = tmp.appendingPathComponent("Downloads/_pm_deliverable_assets/re/Wake").path
        for i in 0..<30 {
            try writeDoc("Downloads/_pm_deliverable_assets/re/Wake/sub-\(i)/doc.md")
        }

        let source = FilesSource(home: tmp.path)
        source.forwardCap = 2_000
        var listCalls: [String] = []
        source.onList = { listCalls.append($0) }

        for i in 0..<30 {
            source.enqueue(wakeDir + "/sub-\(i)", id: UInt64(2001 + i), isDir: true)
        }
        XCTAssertEqual(source.pendingCount, 30)

        let now = Date(timeIntervalSince1970: 1_762_700_000)
        let day = Int(now.timeIntervalSince1970 / Ingest.day)
        let store = IngestCursorStore(url: tmp.appendingPathComponent("cursors.json"))
        store.set("files", [
            "rules": FilesSource.rules,
            "backfill_done": "1",
            "reconciled_at": Ingest.fmt(now.timeIntervalSince1970.rounded()),
            "forward_at": Ingest.fmt((now.timeIntervalSince1970 - 120).rounded()),
            "event_id": "2000",
            "fw_d": String(day),
            "fw_n": "2000",
        ])

        var publishCalls = 0
        let runner = IngestRunner(sources: [source], store: store) { _, _, _ in
            publishCalls += 1
            return true
        }
        runner.batchLimit = 5
        runner.batchPause = 0

        let out = await runner.runOnce(now: now)
        XCTAssertEqual(out["files"], 0)
        XCTAssertEqual(publishCalls, 0)
        XCTAssertTrue(listCalls.isEmpty)
        XCTAssertEqual(source.pendingCount, 0)

        let saved = store.get("files")
        XCTAssertEqual(saved["event_id"], "2030")
        XCTAssertEqual(saved["forward_at"], Ingest.fmt(now.timeIntervalSince1970.rounded()))
        XCTAssertNil(runner.due(source, cursor: saved, now: now.addingTimeInterval(15), triggered: false))
    }

    func testMidBatchCapTransitionDrainsRemainderWithoutWalkingExtraDirectories() async throws {
        let wakeDir = tmp.appendingPathComponent("Downloads/_pm_deliverable_assets/re/Wake").path
        for i in 0..<25 {
            try writeDoc("Downloads/_pm_deliverable_assets/re/Wake/dir-\(i)/note.md")
        }

        let source = FilesSource(home: tmp.path)
        source.forwardCap = 3
        var listCalls: [String] = []
        source.onList = { listCalls.append($0) }

        for i in 0..<25 {
            source.enqueue(wakeDir + "/dir-\(i)", id: UInt64(101 + i), isDir: true)
        }

        let now = Date(timeIntervalSince1970: 1_762_700_000)
        let day = Int(now.timeIntervalSince1970 / Ingest.day)
        let store = IngestCursorStore(url: tmp.appendingPathComponent("cursors-mid.json"))
        store.set("files", [
            "rules": FilesSource.rules,
            "backfill_done": "1",
            "reconciled_at": Ingest.fmt(now.timeIntervalSince1970.rounded()),
            "forward_at": Ingest.fmt((now.timeIntervalSince1970 - 120).rounded()),
            "event_id": "100",
            "fw_d": String(day),
            "fw_n": "2",
        ])

        let runner = IngestRunner(sources: [source], store: store) { _, _, _ in true }
        runner.batchLimit = 5
        runner.batchPause = 0

        let out = await runner.runOnce(now: now)
        XCTAssertEqual(out["files"], 1)
        XCTAssertEqual(source.pendingCount, 0)
        XCTAssertEqual(listCalls.count, 5, "Only the first batch before hitting cap should walk directories")
        XCTAssertEqual(store.get("files")["event_id"], "125")
        XCTAssertEqual(store.get("files")["fw_n"], "3")
    }

    func testNextDayResetsForwardCapAndZeroLimitDoesNotSpin() throws {
        try writeDoc("Downloads/fresh/a.md")
        let freshDir = tmp.appendingPathComponent("Downloads/fresh").path

        let source = FilesSource(home: tmp.path)
        source.forwardCap = 3
        var listCalls: [String] = []
        source.onList = { listCalls.append($0) }
        source.enqueue(freshDir, id: 3001, isDir: true)

        let now = Date(timeIntervalSince1970: 1_762_700_000)
        let day = Int(now.timeIntervalSince1970 / Ingest.day)
        let yesterdayCursor: [String: String] = [
            "rules": FilesSource.rules,
            "event_id": "3000",
            "fw_d": String(day),
            "fw_n": "3",
        ]

        // Next day resets cap and resumes normal directory listing
        let tomorrow = now.addingTimeInterval(Ingest.day)
        let zeroLimit = try source.next(.forward, cursor: yesterdayCursor, limit: 0, now: tomorrow)
        XCTAssertFalse(zeroLimit.more, "limit == 0 must never return more == true")
        XCTAssertTrue(listCalls.isEmpty)

        let nextDayBatch = try source.next(.forward, cursor: yesterdayCursor, limit: 10, now: tomorrow)
        XCTAssertEqual(listCalls, [freshDir])
        XCTAssertEqual(nextDayBatch.items.count, 1)
        XCTAssertFalse(nextDayBatch.more)
        XCTAssertEqual(nextDayBatch.cursor["event_id"], "3001")
        XCTAssertEqual(nextDayBatch.cursor["fw_d"], String(day + 1))
        XCTAssertEqual(nextDayBatch.cursor["fw_n"], "1")
    }
}
