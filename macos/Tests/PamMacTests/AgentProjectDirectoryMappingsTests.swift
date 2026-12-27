import Foundation
import XCTest
@testable import PamMac

@MainActor
final class AgentProjectDirectoryMappingsTests: XCTestCase {
    func testSavedBookmarkResolvesOnlyWhileProjectMetadataMatches() throws {
        let suite = "dev.yoli.pam.agent-worker-projects." + UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("pam-agent-worker-project-" + UUID().uuidString, isDirectory: true)
        defer {
            try? FileManager.default.removeItem(at: root)
            defaults.removePersistentDomain(forName: suite)
        }
        let metadata = root.appendingPathComponent(".familiar/project.json")
        try FileManager.default.createDirectory(
            at: metadata.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        try #"{"project_id":"prj_worker_test","name":"Worker test"}"#.write(to: metadata, atomically: true, encoding: .utf8)

        let mappings = AgentProjectDirectoryMappings(defaults: defaults)
        try mappings.saveMapping(root: root)
        XCTAssertEqual(
            mappings.startWorkerAccess()["prj_worker_test"],
            root.resolvingSymlinksInPath().standardizedFileURL.path
        )
        mappings.stopWorkerAccess()

        try #"{"project_id":"prj_another_project"}"#.write(to: metadata, atomically: true, encoding: .utf8)
        XCTAssertNil(mappings.startWorkerAccess()["prj_worker_test"])
        mappings.stopWorkerAccess()
    }

    func testSaveRejectsFolderWithoutFamiliarProjectMetadata() throws {
        let suite = "dev.yoli.pam.agent-worker-projects." + UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("pam-agent-worker-empty-" + UUID().uuidString, isDirectory: true)
        defer {
            try? FileManager.default.removeItem(at: root)
            defaults.removePersistentDomain(forName: suite)
        }
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)

        let mappings = AgentProjectDirectoryMappings(defaults: defaults)
        XCTAssertThrowsError(try mappings.saveMapping(root: root))
        XCTAssertTrue(mappings.startWorkerAccess().isEmpty)
    }
}
