// 系统通知授权什么时候申请、页面怎么说（bugs-0.3.9.1 M13 / M22）：
// - 首次打开、升级后首次打开各申请一次（按 CFBundleVersion 记），只在系统还没决定过时申请；同一个构建申请过就不再申请，
//   用户在弹框里没点、点了不允许都不追着问，之后只在设置 › 通知里打开开关时再申请。
// - 申请会被系统直接拒掉、根本不弹框（UNErrorDomain 1「Notifications are not allowed for this application」：从 /tmp、下载里没挪走的
//   包、或同一个 bundle id 登记了多份副本时，通知服务认不出这个 App）。这时状态一直是「没决定」，单独记成 request_failed，页面给对应说法。
// 纯逻辑，只依赖 Foundation。测试：bash macos/scripts/test_notify_auth.sh
import Foundation

enum NotifyAuth {
    static let askedBuildKey = "notify.auth.asked_build"
    static let failedKey = "notify.auth.request_failed"

    /// 这次启动要不要主动申请：系统还没决定过（status = not_determined），且这个构建还没申请过
    static func shouldAsk(status: String, askedBuild: String?, build: String) -> Bool {
        status == "not_determined" && askedBuild != build
    }

    /// 给页面的细分状态：granted 已允许 / denied 用户没允许（去系统设置开）/ not_determined 还没申请过 / request_failed 申请了但系统没弹框
    static func detail(status: String, failed: Bool) -> String {
        status == "not_determined" && failed ? "request_failed" : status
    }

    /// 申请完记下：这个构建申请过；系统返回错误且状态仍是没决定 = 没弹出来
    static func record(_ d: UserDefaults, build: String, error: Bool, statusAfter: String) {
        d.set(build, forKey: askedBuildKey)
        d.set(error && statusAfter == "not_determined", forKey: failedKey)
    }

    static func failed(_ d: UserDefaults) -> Bool { d.bool(forKey: failedKey) }
}
