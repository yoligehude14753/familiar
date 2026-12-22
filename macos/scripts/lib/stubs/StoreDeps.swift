// 测 Store.swift / DesktopCore.swift 的脚本共用的替身：Store 往外依赖的功能模块（节点命令、本机核）。
// 这类脚本（test_entry_kind、test_custom_entry）以前各抄一份，Store 新依赖 SoloCore 时只有一份被改。现在只此一处。
import Foundation
enum NodeCommands { struct Spec { let name: String }; static let all: [Spec] = []; static let capabilities: [String] = []; static let capabilityCommands: [String: [String]] = [:] }
enum LocalCore { static var runtimeURL: URL { URL(fileURLWithPath: "/nonexistent") }; static var dataURL: URL { URL(fileURLWithPath: "/nonexistent") } }
enum SoloCore { static var dataURL: URL { URL(fileURLWithPath: "/nonexistent") }; static var installed: Bool { false } }
