// 自动化层里不碰私有库的判断：方法签名对不对、60 秒空闲关会话、开会话的闸门、开会话失败归哪一类、
// 按系统版本选哪条路。私有类名和方法名不在这里（在 ios/FamiliarControl/Automation），这里只有判定。
import Foundation

/// 一个私有方法该有的签名：返回值和每个参数的 Objective-C 类型编码（NSMethodSignature 给的那种），
/// 每一位可以有几种写法（整数的有无符号、BOOL 在不同架构上是 B 或 c）。
struct ABISignature: Equatable, Sendable {
    var returns: Set<String>
    var arguments: [Set<String>]

    init(_ returns: String, _ arguments: [String]) {
        self.returns = [returns]
        self.arguments = arguments.map { [$0] }
    }

    init(returns: Set<String>, arguments: [Set<String>]) {
        self.returns = returns
        self.arguments = arguments
    }

    enum Verdict: Equatable, Sendable {
        case ok
        /// 没有这个方法（类不在、或者不响应）
        case missing
        /// 有，但签名不一样：不能调
        case mismatch(expected: String, actual: String)
    }

    /// `returnType` / `actual`：运行时拿到的编码；方法不存在时传 nil。参数不含 self 和 _cmd。
    func check(returnType: String?, arguments actual: [String]?) -> Verdict {
        guard let returnType, let actual else { return .missing }
        let ok = returns.contains(returnType) && actual.count == arguments.count
            && zip(actual, arguments).allSatisfy { $1.contains($0) }
        return ok ? .ok : .mismatch(expected: described, actual: "\(returnType)(\(actual.joined(separator: ",")))")
    }

    var described: String {
        func one(_ s: Set<String>) -> String { s.count == 1 ? s.first! : s.sorted().joined(separator: "|") }
        return "\(one(returns))(\(arguments.map(one).joined(separator: ",")))"
    }
}

/// 60 秒没有调用就让会话歇下（关会话或只关自动化模式），横幅跟着没；下一次调用再开。
/// 正在跑的调用不算空闲；只查状态不算调用。
struct IdleClock: Equatable, Sendable {
    var idleSeconds: Double
    private(set) var lastCall: Double?
    private(set) var inFlight = 0

    init(idleSeconds: Double = 60) { self.idleSeconds = idleSeconds }

    mutating func began(at now: Double) { inFlight += 1; lastCall = now }
    mutating func ended(at now: Double) { inFlight = max(0, inFlight - 1); lastCall = now }

    /// 现在该不该歇：会话开着、没有在跑的调用、离上一次调用够久了。
    func shouldStandBy(now: Double, sessionOpen: Bool) -> Bool {
        guard idleSeconds > 0, sessionOpen, inFlight == 0, let lastCall else { return false }
        return now - lastCall >= idleSeconds
    }
}

enum IdleAction: String, Sendable {
    /// 关会话（自动化模式和横幅一起没）；下一次调用开新会话
    case closeSession
    /// 只关自动化模式，会话留着（Poki 发布版的默认做法）
    case pauseAutomation
}

/// 开会话会不会弹出 iOS 的锁屏密码框：开机后第一次开会话会弹。所以开机后第一次之前：一次只开一个（同时开两个
/// 会弹两个框）、不在后台开（框关不掉）、用户取消过就不再开，等用户自己在 Familiar 里点重新打开。
struct OpenGate: Equatable, Sendable {
    var declined = false
    var inFront = true
    var startedThisBoot = false
    var opening = false

    /// nil：可以开（并记下正在开）；否则是不开的原因。
    mutating func begin() -> String? {
        if startedThisBoot { return nil }
        if declined { return "passcode_declined" }
        if !inFront { return "open_familiar_first" }
        if opening { return "open_under_way" }
        opening = true
        return nil
    }

    mutating func finish(ok: Bool, passcodeMissed: Bool) {
        opening = false
        if ok { startedThisBoot = true }
        if !ok, passcodeMissed { declined = true }
    }

    /// 开会话失败是不是因为没输密码：等过密码框（开了 5 秒以上），或者 iOS 一分钟后只说开自动化超时了。
    static func passcodeMissed(waitedForPasscode: Bool, detail: String) -> Bool {
        waitedForPasscode || detail.range(of: "enabling automation mode", options: .caseInsensitive) != nil
    }

    /// 开了多久还没好就当是在等密码
    static let passcodeAfter: Double = 5
}

enum PrepareFailure {
    /// RecoveredNative.m / InProcess.m 给的失败码归到给 Node 看的状态。`domainKnown`：码是我们自己起的（RecoveredNative 域），
    /// 否则是 iOS 拒开自动化模式时给的错误（多半是「启用 UI 自动化」没开或者没输密码）。
    static func classify(code: String, detail: String, domainKnown: Bool) -> AutomationUnavailable {
        switch code {
        case "developer_framework_unavailable": return .developerImageMissing
        case "session_api_unavailable", "promise_api_unavailable", "automation_api_unavailable", "session_reopen_api_unavailable":
            return .apiMismatch([code])
        case "passcode_declined": return .passcodeDeclined
        case "open_familiar_first": return .openFamiliarFirst
        default:
            if domainKnown || code == "exception" { return .failed(code: code, detail: detail) }
            return .automationRefused(code: code, detail: detail)
        }
    }

    /// 这些码说明这台手机、这个系统上自动化用不了，不是一时的：不要每次调用都重试。
    static func isLasting(_ reason: AutomationUnavailable) -> Bool {
        switch reason {
        case .unsupportedOS, .notImplemented, .apiMismatch: return true
        default: return false
        }
    }
}

extension AutomationUnavailable {
    /// 动作因此没发时 ActionOutcome 的 code / detail（README 的 code 表）
    var code: String {
        switch self {
        case .unsupportedOS: return "unsupported_os"
        case .notImplemented: return "not_implemented"
        case .developerImageMissing: return "developer_framework_unavailable"
        case .automationRefused(let code, _), .failed(let code, _): return code
        case .passcodeDeclined: return "passcode_declined"
        case .openFamiliarFirst: return "open_familiar_first"
        case .apiMismatch: return "api_mismatch"
        }
    }

    var detail: String? {
        switch self {
        case .unsupportedOS(let s), .notImplemented(let s): return s
        case .automationRefused(_, let d), .failed(_, let d): return d.isEmpty ? nil : d
        case .apiMismatch(let items): return items.joined(separator: "; ")
        default: return nil
        }
    }
}

/// press / app 回的失败字符串（InProcess.m）归成 ActionOutcome：哪些是没发、哪些是发了没回音。
enum NativeFailure {
    static let notSentCodes: Set<String> = [
        "unknown_button", "unknown_action", "lock_unavailable", "no_session", "exception", "invalid_text", "invalid_touch",
        "native_session_invalidated", "native_action_superseded", "session_timeout", "passcode_declined", "open_familiar_first", "open_under_way",
    ]

    static func outcome(_ failure: String?, ms: Int) -> ActionOutcome {
        guard let failure else { return ActionOutcome(delivery: .sent, code: nil, detail: nil, ms: ms) }
        if failure == "no_reply" { return ActionOutcome(delivery: .unknown, code: "reply_timeout", detail: "no reply from testmanagerd", ms: ms) }
        if failure == "not_in_front" { return ActionOutcome(delivery: .unknown, code: failure, detail: nil, ms: ms) }
        if notSentCodes.contains(failure) || failure.hasSuffix("_unavailable") || failure.hasSuffix("_abi_mismatch") || failure.hasPrefix("NS") && failure.contains(": ") {
            return ActionOutcome(delivery: .notSent, code: failure.contains(": ") ? "exception" : failure, detail: failure.contains(": ") ? failure : nil, ms: ms)
        }
        return ActionOutcome(delivery: .unknown, code: "reply_error", detail: failure, ms: ms)
    }
}

enum BackendChoice: Equatable, Sendable {
    case xctest
    case nativeServices
    case unsupported

    /// iOS 18–26 走 XCTest 会话；27 起默认走原生服务（还没做）；17 及以下不支持。
    static func pick(osMajor: Int, preferXCTest: Bool = false) -> BackendChoice {
        if osMajor < 18 { return .unsupported }
        if osMajor >= 27, !preferXCTest { return .nativeServices }
        return .xctest
    }
}
