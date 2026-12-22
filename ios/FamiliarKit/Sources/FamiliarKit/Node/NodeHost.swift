// 原生能力模块的接口（给 ios-node 填：推送、照片、日历、提醒事项、定位、快捷指令…）。约定写在 ios/Familiar/Node/README.md。
// CoreLink 连上后用 NodeHost.commands 做 node.register；Core 发 invoke 时交给 NodeHost.invoke，结果回 client.invoke.result；
// 每次连上（hello_ok）调 NodeHost.attached，模块可借 link 发 RPC（如 sources.publish 上传数据）；断开时调 detached。
import Foundation

/// 一个原生能力模块：声明自己的设备命令，并执行它们
@MainActor
protocol NodeCapability: AnyObject {
    /// node.register 的 commands 项：{name, description, params_schema, timeout_ms}
    var commands: [[String: Any]] { get }
    /// 上报给 Core 的系统授权状态（node.register.permissions）：{项: granted/denied/not_determined/restricted}
    var permissions: [String: String] { get }
    /// command 是 commands 里的 name；返回结果对象，失败抛 NodeError
    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any]
    /// 连上 / 断开 Core（模块据此开始或停止上传）
    func attached(_ link: CoreLink)
    func detached()
    /// 手上有件事要连着 Core 做完（操控版的手机任务会把 App 换到后台）：App 进后台时先不断开
    var keepsLink: Bool { get }
}

extension NodeCapability {
    var permissions: [String: String] { [:] }
    var keepsLink: Bool { false }
    func attached(_ link: CoreLink) {}
    func detached() {}
}

struct NodeError: Error, Equatable {
    var code: String
    var message: String
    static func unsupported(_ command: String) -> NodeError { NodeError(code: "not_supported", message: "iPhone 上没有这个能力：\(command)") }
}

/// 所有模块的登记处：App 启动时 NodeHost.shared.add(模块)
@MainActor
final class NodeHost {
    static let shared = NodeHost()
    private(set) var modules: [NodeCapability] = []
    /// 模块加进来或授权变了：让当前连接重新 node.register
    var onChange: (() -> Void)?

    func add(_ m: NodeCapability) { modules.append(m); onChange?() }
    func changed() { onChange?() }

    var commands: [[String: Any]] { modules.flatMap(\.commands) }
    var permissions: [String: String] { modules.reduce(into: [:]) { acc, m in acc.merge(m.permissions) { $1 } } }
    var keepsLink: Bool { modules.contains { $0.keepsLink } }

    func invoke(_ command: String, params: [String: Any]) async throws -> [String: Any] {
        guard let m = modules.first(where: { $0.commands.contains { ($0["name"] as? String) == command } }) else {
            throw NodeError.unsupported(command)
        }
        return try await m.invoke(command, params: params)
    }

    func attached(_ link: CoreLink) { modules.forEach { $0.attached(link) } }
    func detached() { modules.forEach { $0.detached() } }
}
