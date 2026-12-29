// 长连接为什么断开（CoreClient.onClose → AppState 选路循环）：用枚举，不再传中文句子让调用方 contains / 等号去猜。
// 文案（text）只用于日志和给用户看的报错；是不是入口故障、要不要重拉名册都问这里的属性（unify-structured-fields，rules-clients 第 4 行）。
// 纯逻辑，测试：macos/scripts/test_disconnect_reason.sh
import Foundation

enum DisconnectReason: Equatable {
    /// hello 被拒绝。按稳定码判断是否需要重新登录，显示时不拼接远端消息。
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

    var text: String {
        switch self {
        case .helloRejected:
            return isUnauthorizedHello ? L("请重新登录 Familiar。") : L("Agent Computer 拒绝了连接。")
        case .removed: return L("这台 Mac 已被移除，请从已登录的设备上重新添加")
        case .notPrimary: return L("Agent Computer 正在切换，请稍后重试。")
        case .pinMismatch: return L("无法确认服务器身份，请重新连接")
        case .wrongCore: return L("连接的 Agent Computer 与预期不符，请核对后重试。")
        case .clientTooOld: return L("请先更新这台 Mac 上的 Familiar 再登录")
        case .coreTooOld: return L("请先更新 Agent Computer 上的 Familiar。")
        case .dataReplaced: return L("Agent Computer 的数据已更换，请重新连接。")
        case .lanOnly: return L("请连接到 Agent Computer 所在的局域网。")
        case .closedByUs: return L("连接已关闭")
        case .wake: return L("这台 Mac 唤醒后连接已断开。")
        case .cloudRecovered: return L("已恢复云端连接。")
        case .localStandby: return L("这台 Mac 上的 Familiar 正在待命。")
        case .localHybridReady: return L("这台 Mac 上的 Familiar 已就绪。")
        case .heartbeatTimeout: return L("Agent Computer 长时间没有回应。")
        case .helloTimeout: return L("连接超时，请稍后重试。")
        case .failure(let detail):
            let messages = [L("地址不对"), L("未能建立安全连接，请重试。"), L("发送失败"),
                            L("无法安全发送数据。"), L("无法读取收到的数据。"), L("收到的数据太大。")]
            return messages.first { $0 == detail } ?? L("连接已断开")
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
