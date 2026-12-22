// 没有 shell 通道、在主屏上用无障碍打开 App 时：小米「Familiar 想要打开 X」系统确认框出现之后，前台变成什么算用户允许 / 拒绝。
// 纯 Kotlin，测试：android/app/src/test/java/dev/yoli/pam/hands/LaunchConfirmTest.kt
package dev.yoli.pam.hands.mika

object LaunchConfirm {
    enum class Confirm { Allowed, Refused, Waiting }

    /** 系统确认框出现后看到的前台包：到了目标 App = 允许；还在确认框（或读不到）= 等；去了别处 = 拒绝 */
    fun confirm(top: String?, target: String, confirmPackage: String): Confirm = when (top) {
        target -> Confirm.Allowed
        confirmPackage, null -> Confirm.Waiting
        else -> Confirm.Refused
    }
}
