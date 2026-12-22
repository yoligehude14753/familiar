// swift-tools-version:5.9
// macOS App 可执行文件。scripts/build_app.sh 优先用 swift build；本机 CLT 的 SwiftPM 坏了时退回直接 swiftc（见 README 节）。
import PackageDescription

let package = Package(
    name: "PamMac",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "PamMac",
            path: "Sources/PamMac",
            swiftSettings: [.unsafeFlags(["-swift-version", "5"])]
        ),
        // 单测（XCTest，需要完整 Xcode；只有命令行工具时跑 scripts/test_*.sh）
        .testTarget(name: "PamMacTests", dependencies: ["PamMac"], path: "Tests/PamMacTests"),
    ]
)
