import Foundation
import XCTest
@testable import PamMac

@MainActor
final class AgentProjectDirectoryMappingsTests: XCTestCase {
    func testProjectLabelsUseNamesInsteadOfPathsOrIdentifiers() {
        XCTAssertEqual(AgentProjectDirectoryMappings.displayName("Art", folder: "/Users/a/work"), "Art")
        XCTAssertEqual(AgentProjectDirectoryMappings.displayName("prj_stored", folder: "/Users/a/work"), "work")
        XCTAssertEqual(AgentProjectDirectoryMappings.displayName("/Users/a/work", folder: "/Users/a/prj_123"), "未命名项目")
        XCTAssertEqual(AgentProjectDirectoryMappings.displayName("0123456789abcdef", folder: nil), "未命名项目")
    }

    func testDuplicateProjectsUseDistinctFolderNames() {
        let labels = AgentProjectDirectoryMappings.menuLabels([
            ["name": "Site", "display_path": "/Users/alex/Design/Site"],
            ["name": "Site", "display_path": "/Users/alex/Content/Site"],
            ["name": "Notes", "display_path": "/Users/alex/projects/Notes"]
        ])
        XCTAssertEqual(labels, ["Site · Design", "Site · Content", "Notes"])
    }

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
