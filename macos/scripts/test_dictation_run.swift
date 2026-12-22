// 语音输入听写轮次的纯逻辑测试（DictationRun.swift）。跑法：bash macos/scripts/test_dictation_run.sh
import AppKit
import Foundation

var fails = 0
func check(_ name: String, _ ok: Bool) {
    if !ok { fails += 1 }
    print(ok ? "ok  " : "FAIL", name)
}

// 启动途中取消：等完权限框后不再开录音
var run = DictationRun()
let a = run.begin()
check("刚开始是当前这一次", run.isCurrent(a))
run.cancel()
check("等权限框时取消：这一次作废", !run.isCurrent(a))

// 新的一次顶掉还在等权限框的旧一次
let b = run.begin()
let c = run.begin()
check("被新的一次顶掉的旧一次作废", !run.isCurrent(b))
check("新的一次照常", run.isCurrent(c))

// 停止后等最终结果的上限和 Android、网页一致
check("停止后最多等 2 秒", DictationRun.finalWait == 2)

// 离开即停：通知名和系统常量一致（写错一个字就收不到）
check("App 切走", DictationRun.appLeave == NSApplication.didResignActiveNotification.rawValue)
check("屏幕睡眠", DictationRun.workspaceLeave.contains(NSWorkspace.screensDidSleepNotification.rawValue))
check("系统睡眠", DictationRun.workspaceLeave.contains(NSWorkspace.willSleepNotification.rawValue))
check("切换用户", DictationRun.workspaceLeave.contains(NSWorkspace.sessionDidResignActiveNotification.rawValue))
check("锁屏", DictationRun.distributedLeave == ["com.apple.screenIsLocked"])


// 系统识别出错码（F4）：1110 没听到话；216 / 301 被取消；其它报 failed 并带 os_code
check("1110 → no_speech", DictationRun.errorEvent(code: 1110, isFinal: false)?.reason == "no_speech")
check("216 / 301 不报", DictationRun.errorEvent(code: 216, isFinal: false) == nil && DictationRun.errorEvent(code: 301, isFinal: false) == nil)
let f = DictationRun.errorEvent(code: 203, isFinal: false)
check("未识别的码 → failed + os_code", f?.reason == "failed" && f?.osCode == 203)
check("没有错误码 → failed 不带 os_code", DictationRun.errorEvent(code: nil, isFinal: false)?.reason == "failed" && DictationRun.errorEvent(code: nil, isFinal: false)?.osCode == nil)
check("已出最终结果的其它错误不报", DictationRun.errorEvent(code: 203, isFinal: true) == nil)

// 录音授权判断（F2）：同源 + 只要麦克风放行；跨源、摄像头、麦克风 + 摄像头拒绝
let page = URL(string: "https://familiar.example.com/#/chat")
check("同源 + 麦克风放行", MediaCapture.allowed(originScheme: "https", originHost: "familiar.example.com", originPort: 0, pageURL: page, microphoneOnly: true))
check("默认端口写明也算同源", MediaCapture.allowed(originScheme: "https", originHost: "familiar.example.com", originPort: 443, pageURL: page, microphoneOnly: true))
check("摄像头 / 麦克风加摄像头拒绝", !MediaCapture.allowed(originScheme: "https", originHost: "familiar.example.com", originPort: 0, pageURL: page, microphoneOnly: false))
check("跨主机拒绝", !MediaCapture.allowed(originScheme: "https", originHost: "evil.example", originPort: 0, pageURL: page, microphoneOnly: true))
check("降级到 http 拒绝", !MediaCapture.allowed(originScheme: "http", originHost: "familiar.example.com", originPort: 0, pageURL: page, microphoneOnly: true))
check("端口不同拒绝", !MediaCapture.allowed(originScheme: "https", originHost: "familiar.example.com", originPort: 8443, pageURL: page, microphoneOnly: true))
let local = URL(string: "http://127.0.0.1:38421/?token=x")
check("本机核端口同源放行", MediaCapture.allowed(originScheme: "http", originHost: "127.0.0.1", originPort: 38421, pageURL: local, microphoneOnly: true))
check("没有当前页面拒绝", !MediaCapture.allowed(originScheme: "https", originHost: "familiar.example.com", originPort: 0, pageURL: nil, microphoneOnly: true))

print(fails == 0 ? "全部通过" : "\(fails) 项失败")
exit(fails == 0 ? 0 : 1)
