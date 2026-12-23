// 长连接为什么断开（CoreClient.onClose → AppState 选路循环）：用枚举，不再传中文句子让调用方 contains / 等号去猜。
// 文案（text）只用于日志和给用户看的报错；是不是入口故障、要不要重拉名册都问这里的属性（unify-structured-fields，rules-clients 第 4 行）。
// 纯逻辑，测试：macos/scripts/test_disconnect_reason.sh
import Foundation

enum DisconnectReason: Equatable {
    /// hello 被 Core 拒绝（令牌过期等）：code / message 是 Core 回的原话，只作显示
    case helloRejected(code: String, message: String)
    /// 这台设备在设备页被移除了（AppState 据此停止重连）
    case removed
    /// Core 不是主（HA 切主，闭码 4503）：按新名册重登
    case notPrimary
    /// Core 换了密钥（Noise 公钥对不上）：重新登录拿新公钥
    case pinMismatch
    /// 连到的不是这台设备加入的那台 Familiar（4412 / wrong_core / host_id 对不上）
    case wrongCore
    /// Core 嫌这个 App 太旧 / Core 比 App 能连的最低协议还旧：要升级对应那一端
    case clientTooOld, coreTooOld
    /// 别的设备恢复 / 重置了数据（闭码 4409），Core 断开各端重拉
    case dataReplaced
    /// 这台 Familiar 只允许局域网（错误帧 lan_only / 闭码 4403）：AppState 之后选路只试局域网入口，直到切网或用户点重试
    case lanOnly
    /// 我们自己关的（close()）
    case closedByUs
    /// 刚被挂起（合盖 / 主线程被占）后判死：不算入口不好
    case wake
    /// AppState 主动换的：云端恢复了 / 本地核待命 / 本地 hybrid 就绪
    case cloudRecovered, localStandby, localHybridReady
    /// 心跳没回音 / 握手限时内没 hello_ok：算入口的失败
    case heartbeatTimeout, helloTimeout
    /// 其余（收发失败、系统错误等）：只有文案，一律按入口故障记
    case failure(String)

    /// 日志 / 报错文案（原来各处的中文串）
    var text: String {
        switch self {
        case .helloRejected(let code, let message): return "hello 被拒：\(code) \(message)"
        case .removed: return "device_removed"
        case .notPrimary: return "not_primary"
        case .pinMismatch: return "Familiar 的公钥对不上"
        case .wrongCore: return "wrong_core"
        case .clientTooOld: return "client_too_old"
        case .coreTooOld: return "core_too_old"
        case .dataReplaced: return "data_replaced"
        case .lanOnly: return "lan_only"
        case .closedByUs: return "连接已关闭"
        case .wake: return "挂起后连接已断"
        case .cloudRecovered: return "云端已恢复"
        case .localStandby: return "本地核已待命"
        case .localHybridReady: return "本地 hybrid 已就绪"
        case .heartbeatTimeout: return "心跳超时"
        case .helloTimeout: return "握手超时"
        case .failure(let s): return s
        }
    }

    /// 记成这条入口的失败吗：我们自己断的、或跟入口无关的（被移除、版本不对、换主、换密钥、数据被换、hello 被拒）不记；其余（心跳超时、收发失败、握手不通）都记
    var isEntryFault: Bool {
        switch self {
        case .heartbeatTimeout, .helloTimeout, .failure: return true
        case .helloRejected, .removed, .notPrimary, .pinMismatch, .wrongCore, .clientTooOld, .coreTooOld, .dataReplaced, .lanOnly,
             .closedByUs, .wake, .cloudRecovered, .localStandby, .localHybridReady: return false
        }
    }

    /// 断开后要不要重拉名册（hello 被拒多半是令牌过期 / 名册变了）
    var refreshesRoster: Bool {
        if case .helloRejected = self { return true }
        return false
    }

    /// hello 被拒是不是「令牌被拒」（unauthorized / 401 / 4401）：纯中继下要和 HTTP 401 同一口径清令牌、转重新加入
    var isUnauthorizedHello: Bool {
        guard case .helloRejected(let code, _) = self else { return false }
        let c = code.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return c == "unauthorized" || c == "401" || c == "4401" || c == "token_invalid"
    }
}
