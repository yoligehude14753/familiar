// 令牌失效后的出路（docs/design/identity-system.md）：纯逻辑，只依赖 Foundation，scripts/test_login_recovery.sh 直接编进测试可执行文件跑。
// 背景：免口令登录只在 Core 本机成立。Mac 连的是别处的 Core（公网 / 局域网 / 中继）时，钥匙串里的刷新令牌被 Core 拒绝（unknown / revoked / expired /
// node_mismatch，Core 日志「刷新令牌被拒」会记原因）后，再用空口令登录只会 401，原来的主循环就这样无限重试、界面永远「暂时连不上」。
// 这里只决定一件事：刷新被拒到什么程度算「令牌确实作废了」（清掉它、转入重新验证）。重新验证的界面和流程在 AppState.awaitApproval / WebView 兜底页。
import Foundation

/// 一次刷新尝试（对名册里的一个入口）的结果
enum RefreshOutcome: Equatable {
    case rejected     // 401 / 403：Core 明确说这枚令牌不行
    case unreachable  // 连不上、超时、5xx 等：不能证明令牌作废
    case other        // lan_only / too_many：Core 在，但没给出令牌的结论
}

struct RefreshTry: Equatable {
    /// 这个入口是不是本机回环（127.0.0.1 / localhost）：本机核认不出别处签发的令牌，它的拒绝不能说明令牌作废
    let loopback: Bool
    let outcome: RefreshOutcome
}

enum LoginRecovery {
    enum Verdict: Equatable {
        case keep       // 没证据证明令牌作废（断网、只有本机核拒绝而真正的 Core 没连上）：留着令牌，照常退避重试
        case tokenDead  // 令牌确实作废：清掉它，转入重新验证
    }

    /// 全部入口都试过、没有一个换到新令牌之后：
    /// - 有非回环入口明确拒绝（401 / 403）→ 作废；
    /// - 名册里根本没有非回环入口（只连本机核）而本机核拒绝 → 作废；
    /// - 只有本机核拒绝、别处的入口都连不上 → 不算（云端挂了时本机核认不得云端签发的令牌，是正常的）；
    /// - 没有任何拒绝 → 不算。
    static func verdict(_ tries: [RefreshTry]) -> Verdict {
        let remote = tries.filter { !$0.loopback }
        if remote.contains(where: { $0.outcome == .rejected }) { return .tokenDead }
        if remote.isEmpty, tries.contains(where: { $0.outcome == .rejected }) { return .tokenDead }
        return .keep
    }

    /// 任一入口明确拒绝过（含本机核）：沿用原有行为，接着试免口令登录（本机核免口令照旧）
    static func anyRejected(_ tries: [RefreshTry]) -> Bool { tries.contains { $0.outcome == .rejected } }
}
