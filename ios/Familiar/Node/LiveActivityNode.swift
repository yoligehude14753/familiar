// 审批的实时活动（锁屏 / 灵动岛上只提醒、不带按钮，点开 Familiar 在卡上批；规矩《审批卡》）：App 这边的两件事——
// ①把「推送开始实时活动」用的 token（Activity.pushToStartTokenUpdates，iOS 17.2 起）随 push.apns.register 交给 Core，Core 有待批的审批时推一条开始；
// ②审批在别处处理掉了（Core 发静默推送 dismiss apr:<id>）时收起对应的活动。
// 付款和危险命令不开实时活动（Core 不推）：付款要先解锁、危险命令要点开看全文。用户在设置里关了 Familiar 的实时活动时什么都不做。
import ActivityKit
import UIKit

@MainActor
final class LiveActivityNode {
    static let shared = LiveActivityNode()
    /// 最近拿到的 push-to-start token（十六进制），PushNode 登记时一起带上
    private(set) var startToken: String?

    private var supported: Bool { Bundle.main.object(forInfoDictionaryKey: "NSSupportsLiveActivities") as? Bool == true }

    func setup() {
        guard supported else { return }
        if #available(iOS 17.2, *) {
            Task {
                for await data in Activity<ApprovalAttributes>.pushToStartTokenUpdates {
                    startToken = PushPayload.tokenHex(data)
                    PushNode.shared.reregister()
                }
            }
        }
    }

    private func activities(_ id: String) -> [Activity<ApprovalAttributes>] {
        Activity<ApprovalAttributes>.activities.filter { $0.attributes.approvalId == id }
    }

    /// 静默推送 dismiss 的 key（apr:<id>）：审批在别处处理掉了
    func dismiss(_ keys: [String]) {
        let ids = keys.compactMap { $0.hasPrefix("apr:") ? String($0.dropFirst(4)) : nil }
        guard !ids.isEmpty else { return }
        Task {
            for id in ids {
                for a in activities(id) { await a.end(nil, dismissalPolicy: .immediate) }
            }
        }
    }
}
