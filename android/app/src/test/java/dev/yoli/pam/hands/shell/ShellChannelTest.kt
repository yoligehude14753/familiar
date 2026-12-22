// shell 通道的纯逻辑：配对码规整、自授权命令、配对通知显示什么、副屏划动取点。
package dev.yoli.pam.hands.shell

import dev.yoli.pam.hands.display.AgentScreen
import dev.yoli.pam.hands.shell.PairingFlow.Notice
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ShellChannelTest {
    @Test fun `pairing code keeps six digits only`() {
        assertEquals("482913", ShellChannel.normalizeCode("482913"))
        assertEquals("482913", ShellChannel.normalizeCode(" 482 913 "))
        assertEquals("482913", ShellChannel.normalizeCode("482-913"))
        assertEquals("482913", ShellChannel.normalizeCode("４８２９１３")) // 全角
        assertNull(ShellChannel.normalizeCode("48291"))
        assertNull(ShellChannel.normalizeCode("4829134"))
        assertNull(ShellChannel.normalizeCode("48291a"))
        assertNull(ShellChannel.normalizeCode(""))
    }

    @Test fun `self grant commands name this package and keep other services`() {
        assertEquals("pm grant dev.yoli.pam android.permission.WRITE_SECURE_SETTINGS", ShellChannel.grantCommand("dev.yoli.pam"))
        val own = "dev.yoli.pam/dev.yoli.pam.accessibility.PamAccessibilityService"
        val other = "com.x/com.x.Svc"
        assertEquals(
            listOf("settings put secure enabled_accessibility_services '$other:$own'", "settings put secure accessibility_enabled 1"),
            ShellChannel.accessibilityCommands(other, "dev.yoli.pam"),
        )
        // `settings get` 对没写过的项给 "null"
        assertEquals("settings put secure enabled_accessibility_services '$own'", ShellChannel.accessibilityCommands("null", "dev.yoli.pam").first())
        assertEquals("settings put secure enabled_accessibility_services '$own'", ShellChannel.accessibilityCommands(own, "dev.yoli.pam").first())
    }

    @Test fun `pairing notice follows the state`() {
        // 还没找到配对窗口：静静放进通知栏；找到了才弹出来
        assertEquals(Notice.EnterCode(null, null, quiet = true), PairingFlow.notice(running = false, working = false, port = null, error = null))
        assertEquals(Notice.EnterCode(37145, null, quiet = false), PairingFlow.notice(false, false, 37145, null))
        // 上次没成：带着原因，重新弹出来
        assertEquals(Notice.EnterCode(null, "配对码不对", quiet = false), PairingFlow.notice(false, false, null, "配对码不对"))
        assertEquals(Notice.Working, PairingFlow.notice(false, true, 37145, null))
        assertEquals(Notice.Done, PairingFlow.notice(true, true, 37145, "x"))
    }

    @Test fun `swipe stroke starts at zero and ends on the target at the given time`() {
        val (xs, ys, ts) = AgentScreen.stroke(100, 1800, 100, 600, 400)
        assertEquals(xs.size, ts.size)
        assertEquals(ys.size, ts.size)
        assertEquals(0L, ts.first())
        assertEquals(400L, ts.last())
        assertEquals(1800, ys.first())
        assertEquals(600, ys.last())
        assertTrue(xs.all { it == 100 })
        assertTrue((1 until ts.size).all { ts[it] >= ts[it - 1] && ys[it] <= ys[it - 1] })
        // 时长很短也至少有按下和抬起两个点
        val (x2, _, t2) = AgentScreen.stroke(0, 0, 10, 0, 5)
        assertArrayEquals(intArrayOf(0, 10), x2)
        assertArrayEquals(longArrayOf(0, 5), t2)
    }
}
