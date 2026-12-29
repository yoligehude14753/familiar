// 本机安装与切换共用的错误提示。系统原始错误留在日志中。
import Foundation

enum InstallFailureText {
    static func message(for error: Error) -> String {
        if let e = error as? CoreError, let reason = e.errorDescription { return reason }
        if error is CancellationError { return L("已取消") }
        if let e = error as? URLError, e.code == .timedOut { return L("连接超时，请稍后重试。") }
        NSLog("Local setup failed: %@", String(describing: error))
        return L("无法启动这台 Mac 上的 Familiar，请重试。")
    }
}
