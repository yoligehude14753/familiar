// 验证 Mac worker 的命令发现、启动帧字段与子进程 PATH。
// 在 macos/ 下运行 swift test --filter MacAgentWorkerTests。
// 依赖 XCTest，命令路径由测试提供，无需安装 DSH 或 Codex。
import Foundation
import XCTest
@testable import PamMac

@MainActor
final class MacAgentWorkerTests: XCTestCase {
    private let home = URL(fileURLWithPath: "/Users/Mac Worker")

    func testBothCommandsPreferPathAndKeepNodeAvailable() {
        let files: Set<String> = [
            "/Users/Mac Worker/.local/bin/dsh", "/opt/homebrew/bin/codex",
            "/tools/first/codex", "/tools/second/codex", "/tools/js/node",
        ]
        let plan = MacAgentWorker.executors(
            home: home, environment: ["PATH": "/tools/first:/tools/second:/tools/js"],
            isExecutable: files.contains
        )
        XCTAssertEqual(plan?.commands, [
            "dsh_command": ["/Users/Mac Worker/.local/bin/dsh"],
            "codex_command": ["/tools/first/codex"],
        ])
        XCTAssertEqual(plan?.path, "/Users/Mac Worker/.local/bin:/tools/first:/tools/js:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
    }

    func testCodexAloneWithoutShellPath() {
        for dir in ["/Users/Mac Worker/.local/bin", "/Users/Mac Worker/.npm-global/bin",
                    "/Users/Mac Worker/.npm/bin", "/Users/Mac Worker/.volta/bin",
                    "/opt/homebrew/bin", "/usr/local/bin"] {
            let codex = dir + "/codex"
            let plan = MacAgentWorker.executors(home: home, environment: [:]) { $0 == codex }
            XCTAssertEqual(plan?.commands, ["codex_command": [codex]])
        }
    }

    func testDshAloneOmitsCodexCommand() {
        let dsh = "/Users/Mac Worker/.dsh/bin/dsh"
        let plan = MacAgentWorker.executors(home: home, environment: [:]) { $0 == dsh }
        XCTAssertEqual(plan?.commands, ["dsh_command": [dsh]])
    }

    func testOverridesAreIndependentAndDoNotFallBackWhenInvalid() {
        let files: Set<String> = ["/bin/dsh", "/bin/codex", "/custom path/codex"]
        let plan = MacAgentWorker.executors(
            home: home, environment: ["PAM_DSH_BIN": "/missing", "PAM_CODEX_BIN": " /custom path/codex "],
            isExecutable: files.contains
        )
        XCTAssertEqual(plan?.commands, ["codex_command": ["/custom path/codex"]])
    }

    func testNoExecutorsDoesNotStartWorker() {
        XCTAssertNil(MacAgentWorker.executors(home: home, environment: [:]) { _ in false })
    }
}
