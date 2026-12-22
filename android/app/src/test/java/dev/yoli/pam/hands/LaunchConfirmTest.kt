// 「Familiar 想要打开 X」之后用户点了什么（hands/mika/LaunchConfirm.kt）。
package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.LaunchConfirm
import dev.yoli.pam.hands.mika.LaunchConfirm.Confirm
import org.junit.Assert.assertEquals
import org.junit.Test

class LaunchConfirmTest {
    @Test fun `confirm dialog outcome follows the foreground package`() {
        val confirm = "com.miui.securitycenter"
        assertEquals(Confirm.Waiting, LaunchConfirm.confirm(confirm, "com.xunmeng.pinduoduo", confirm)) // 还在确认框
        assertEquals(Confirm.Waiting, LaunchConfirm.confirm(null, "com.xunmeng.pinduoduo", confirm))
        assertEquals(Confirm.Allowed, LaunchConfirm.confirm("com.xunmeng.pinduoduo", "com.xunmeng.pinduoduo", confirm)) // 点了始终允许 / 允许
        assertEquals(Confirm.Refused, LaunchConfirm.confirm("com.miui.home", "com.xunmeng.pinduoduo", confirm)) // 点了拒绝，回到桌面
    }
}
