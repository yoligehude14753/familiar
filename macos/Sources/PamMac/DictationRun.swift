// 语音输入一次听写的轮次（Dictation.swift 用；纯逻辑，scripts/test_dictation_run.sh 测）。
// 启动途中（等麦克风 / 语音识别权限框）被取消或被新的一次顶掉：等完权限框不再开录音。
// 停止后最终结果最多等 finalWait 秒，到点按已推过的中间结果收尾（同 Android VoiceInput.FINAL_WAIT_MS）。
// 离开就停（照系统听写）：App 切走、锁屏、屏幕睡眠、系统睡眠、切换用户，已识别的字留在输入框。
import Foundation

struct DictationRun {
    static let finalWait: TimeInterval = 2

    /// 这些事件到了就停：NSWorkspace 通知中心的几项 + 分布式通知的锁屏 + App 失去前台
    static let workspaceLeave = ["NSWorkspaceScreensDidSleepNotification", "NSWorkspaceWillSleepNotification", "NSWorkspaceSessionDidResignActiveNotification"]
    static let distributedLeave = ["com.apple.screenIsLocked"]
    static let appLeave = "NSApplicationDidResignActiveNotification"

    private(set) var epoch = 0

    /// 开始一次：返回这次的号
    mutating func begin() -> Int { epoch += 1; return epoch }
    /// 作废正在启动或进行中的这一次
    mutating func cancel() { epoch += 1 }
    /// 等完权限框后还该不该开录音
    func isCurrent(_ e: Int) -> Bool { e == epoch }
}

extension DictationRun {
    /// 系统识别出错 → 推给页面的 error 事件字段（nil = 不报）。1110 = 没听到话；216 / 301 = 被取消；
    /// 其它错误（已出最终结果的除外）一律 failed，并带系统给的整数错误码 os_code（只进日志 / 诊断，不显示）
    static func errorEvent(code: Int?, isFinal: Bool) -> (reason: String, osCode: Int?)? {
        if code == 1110 { return ("no_speech", nil) }
        if isFinal { return nil }
        if let code, [216, 301].contains(code) { return nil }
        return ("failed", code)
    }
}

/// 网页视图的录音授权（WKUIDelegate.requestMediaCapturePermissionFor）：与 Windows 壳同一口径——
/// 请求来自当前页面的源（协议、主机、端口都一致）且只要麦克风才放行；摄像头、麦克风 + 摄像头、跨源一律拒绝
enum MediaCapture {
    static func allowed(originScheme: String, originHost: String, originPort: Int, pageURL: URL?, microphoneOnly: Bool) -> Bool {
        guard microphoneOnly, let u = pageURL, let scheme = u.scheme?.lowercased(), let host = u.host?.lowercased() else { return false }
        func port(_ p: Int?, _ s: String) -> Int { (p ?? 0) > 0 ? p! : (s == "https" ? 443 : s == "http" ? 80 : 0) }
        let os = originScheme.lowercased()
        return os == scheme && originHost.lowercased() == host && port(originPort, os) == port(u.port, scheme)
    }
}
