// App 和小组件扩展（ios/FamiliarWidgets）都编的部分：审批实时活动的数据结构、控制中心的「打开 Familiar」。
// 实时活动由 Core 经 APNs 推送开始（push-to-start，attributes-type=ApprovalAttributes，字段名就是这里的属性名，改名要同步 core/src/pam/initiative/apns.py）；
// 实时活动不带决定按钮：点开 Familiar 在卡上批（规矩《审批卡》）。
import ActivityKit
import AppIntents
import Foundation

struct ApprovalAttributes: ActivityAttributes {
    struct ContentState: Codable, Hashable {
        var title: String
        var body: String
        /// pending / approved / denied / failed
        var status: String
    }

    var approvalId: String
}

/// 控制中心 / 操作按钮 / 锁屏上的「问 Familiar」：只是打开 Familiar
struct OpenFamiliarIntent: AppIntent {
    static let title: LocalizedStringResource = "打开 Familiar"
    static let openAppWhenRun = true
    static let isDiscoverable = false

    func perform() async throws -> some IntentResult { .result() }
}
