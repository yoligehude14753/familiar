/// 页面模式只影响包内入口的注入值。选路、掉线、重连都不应销毁正在输入的文档。
enum ShellPageMode {
    case firstOpen, pending, session

    init(firstOpen: Bool, hasSession: Bool) {
        self = firstOpen ? .firstOpen : (hasSession ? .session : .pending)
    }

    func needsReload(to next: ShellPageMode) -> Bool {
        self != next && !(self == .session && next == .pending)
    }
}
