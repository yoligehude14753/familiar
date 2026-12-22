// Familiar 在后台操作 Mac 上的应用时的提示条（T-133，docs/design/mac-operate.md）的纯逻辑：哪些命令算「在操作」、
// 这一下落在哪个窗口、同一个窗口同一时间只给一段对话、按了停止交出哪些窗口和还在跑的命令。
// 停止之后不设拒绝期：这一轮由 Core 收到 stopped / chat.cancel 后结束，之后同一段对话再来的操作属于新一轮，照常放行。
// 不碰 AppKit，单测直接覆盖（scripts/test_operate_lease.sh）；画遮罩和提示条、Esc、停止在 OperateBanner.swift。
import CoreGraphics
import Foundation

/// 屏幕上的一个普通窗口（CGWindowList 的一项；bounds 是 CGEvent 全局坐标：主屏左上角为原点、向下为正）
struct OpWindow: Equatable {
    let id: UInt32
    let pid: Int32
    let app: String
    let bounds: CGRect
}

/// 一个窗口被哪段对话占着；runs = 这个窗口上还没做完的命令（invoke id）。
/// 遮罩开关、放不放行鼠标、能不能到点收起、停止时要掐掉哪些命令，都只看这一张表（OperateBanner.sync）
struct OpHold: Equatable {
    let session: String
    var window: OpWindow
    var last: Date
    var runs: Set<String> = []
}

struct OperateLease {
    /// 这么久没有新动作就收起提示条、窗口让出来（模型想下一步的间隔通常在这以内）
    var idle: TimeInterval = 20
    /// 自己发出去的键盘事件打上这个标记（eventSourceUserData），Esc 监听认出来不当成用户按的。
    ///
    /// 值不是手写的十六进制：它由 brand 的前 8 个 ASCII 字节按大端拼成 Int64（"FAMILIAR" →
    /// 0x46414D49_4C494152）。以前这里写死的是旧品牌名的前 4 个字节，而注释已经被改成新品牌名，
    /// 改名时注释动了、常量没动，谁也没发现——所以现在从 brand 派生，注释不再手抄数值。
    ///
    /// 兼容边界：这个标记只在**本进程**里用（发键盘事件时写进 eventSourceUserData，自己的 Esc 监听读回），
    /// 不落盘、不过网、不进会话数据；进程退出后它没有意义，旧 App 发出去的事件也进不了新进程。
    /// 所以改这个值不需要兼容「已经发出去的旧 App」——只有同一进程内收发两端用同一个常量这一条要求。
    static let brand = "FAMILIAR"
    static let marker: Int64 = brand.utf8.prefix(8).reduce(Int64(0)) { ($0 << 8) | Int64($1) }

    private(set) var holds: [UInt32: OpHold] = [:]

    enum Verdict: Equatable {
        case ok
        /// 这个窗口正被另一段对话用着
        case busy(app: String)
    }

    /// 改动应用界面的命令才挂提示条；读屏、截图、列窗口只是看，不挡
    static func operating(_ cmd: String) -> Bool {
        ["computer.click", "computer.move", "computer.drag", "computer.scroll", "computer.type", "computer.key", "computer.window.focus"].contains(cmd)
    }

    /// Core 带来的对话 id（params.session.id）；没带时为空串（旧 Core、Core 侧没有会话的调用）。
    /// 空串照样当租约键用：停止它只掐掉这些窗口上正在跑的命令，不发 chat.cancel，也不挡这台 Core 之后的操作
    static func session(_ p: [String: Any]) -> String { ((p["session"] as? [String: Any])?["id"] as? String) ?? "" }

    /// 落点所在的窗口：从上往下第一个包含这一点的（列表是 CGWindowList 的前后顺序，前面的在上面）；自己的窗口不算
    static func window(at p: CGPoint, in list: [OpWindow], own: Int32) -> OpWindow? {
        list.first { $0.pid != own && $0.bounds.contains(p) && $0.bounds.width > 40 && $0.bounds.height > 40 }
    }

    /// 某个 App 最上面的窗口（键盘输入、切到应用时用前台 App 的）
    static func window(of pid: Int32, in list: [OpWindow]) -> OpWindow? {
        list.first { $0.pid == pid && $0.bounds.width > 40 && $0.bounds.height > 40 }
    }

    /// 这一下能不能动这个窗口；能就记下这条命令（同一段对话续上时间）
    mutating func claim(_ w: OpWindow, session: String, run: String, now: Date) -> Verdict {
        expire(now)
        if let h = holds[w.id], h.session != session { return .busy(app: h.window.app) }
        var hold = holds[w.id] ?? OpHold(session: session, window: w, last: now)
        hold.window = w
        hold.last = now
        hold.runs.insert(run)
        holds[w.id] = hold
        return .ok
    }

    /// 这条命令在哪个窗口上（还没做完的）
    func window(running run: String) -> UInt32? {
        holds.first { $0.value.runs.contains(run) }?.key
    }

    /// 命令做完：从窗口上划掉，刷新时间和窗口位置（切到应用后窗口可能变了）；从这一刻起才开始算 idle
    mutating func finish(_ run: String, window: OpWindow? = nil, now: Date) {
        guard let id = self.window(running: run), var h = holds[id] else { return }
        h.runs.remove(run)
        h.last = now
        if let window, window.id == id { h.window = window }
        holds[id] = h
    }

    /// 用户按了停止（按钮或 Esc）：这段对话占着的窗口都让出来；回让出来的窗口和这些窗口上还没做完的命令（调用方当场掐掉）。
    /// 不留任何记录：之后同一段对话再来就是新的一轮，照常 claim
    @discardableResult
    mutating func stop(session: String) -> (released: [UInt32], runs: [String]) {
        let mine = holds.filter { $0.value.session == session }
        for id in mine.keys { holds.removeValue(forKey: id) }
        return (mine.keys.sorted(), mine.values.flatMap(\.runs).sorted())
    }

    /// 过了 idle 没动、且上面没有命令在跑（含等用户确认）的窗口让出来；回让出来的窗口
    @discardableResult
    mutating func expire(_ now: Date) -> [UInt32] {
        let gone = holds.filter { $0.value.runs.isEmpty && now.timeIntervalSince($0.value.last) >= idle }.map(\.key).sorted()
        for i in gone { holds.removeValue(forKey: i) }
        return gone
    }
}
