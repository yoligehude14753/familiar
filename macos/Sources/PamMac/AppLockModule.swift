// 应用锁和「应用锁」功能模块的关系：模块关掉只是不能再打开；已经开着的锁照常生效，在这台设备上解锁后自己关（别的设备解除不了），设置行也一直在。
// 模块表里没有这一项（旧 Core）或还没收到时照常能开。纯逻辑，不依赖 AppKit，测试：scripts/test_app_lock_module.sh
import Foundation

enum AppLockModule {
    /// 打开要模块没关；关掉随时可以
    static func canTurnOn(want: Bool, moduleOff: Bool) -> Bool { !want || !moduleOff }

    /// hello_ok.modules / modules.updated 的 modules：app_lock 的 enabled 为 false 才算关；没带表返回 nil（不改记下的状态）
    static func off(_ modules: [String: Any]?) -> Bool? {
        guard let modules else { return nil }
        return (modules["app_lock"] as? [String: Any])?["enabled"] as? Bool == false
    }

    /// 何时锁（app-lock §3.9）：离开时选「立即」当场锁；回来时离开满所选时长才锁
    static func lockOnLeave(afterS: Int) -> Bool { afterS == 0 }
    static func lockOnReturn(away: Duration, afterS: Int) -> Bool { away >= .seconds(afterS) }
}
