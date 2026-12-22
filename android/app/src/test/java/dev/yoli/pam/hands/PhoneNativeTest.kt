package dev.yoli.pam.hands

import dev.yoli.pam.node.NodePolicy
import dev.yoli.pam.node.hands.RiskClass
import dev.yoli.pam.node.hands.TapWords
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** 手机操作器是 Familiar 自己的：自己的无障碍服务、读屏 / 操作屏默认允许、付款 / 发送类点按走审批，不依赖另装的 Mika App。 */
class PhoneNativeTest {
    private val main = File("src/main")

    @Test fun manifestDeclaresFamiliarOwnAccessibilityService() {
        val m = File(main, "AndroidManifest.xml").readText()
        val svc = Regex("<service\\s[^>]*android:name=\"\\.accessibility\\.PamAccessibilityService\"[^>]*>", RegexOption.DOT_MATCHES_ALL).find(m)
        assertTrue("Manifest 里要有 .accessibility.PamAccessibilityService", svc != null)
        assertTrue(svc!!.value.contains("android.permission.BIND_ACCESSIBILITY_SERVICE"))
        assertTrue(m.contains("@xml/pam_accessibility_service"))
        assertTrue(File(main, "res/xml/pam_accessibility_service.xml").readText().contains("canPerformGestures=\"true\""))
    }

    @Test fun noDependencyOnStandaloneMikaApp() {
        val hits = main.walkTopDown().filter { it.isFile && (it.extension == "kt" || it.extension == "xml") }
            .filter { it.readText().contains("com.wangzan101.mika") }.map { it.path }.toList()
        assertEquals(emptyList<String>(), hits)
    }

    @Test fun screenReadAndControlDefaultToAllow() {
        assertEquals(NodePolicy.Mode.Allow, NodePolicy.Group.ScreenRead.defaultMode)
        assertEquals(NodePolicy.Mode.Allow, NodePolicy.Group.ScreenControl.defaultMode)
        assertEquals("accessibility", NodePolicy.Group.ScreenControl.sys)
    }

    @Test fun phoneCommandsUseScreenGroups() {
        val specs = PhoneTaskCommands().specs.associateBy { it.name }
        assertEquals(setOf("phone.task", "phone.task.status", "phone.task.cancel", "phone.task.pause", "phone.task.resume", "phone.task.attach", "phone.observe"), specs.keys)
        assertEquals(NodePolicy.Group.ScreenControl, specs.getValue("phone.task").hitl)
        assertEquals(NodePolicy.Group.ScreenRead, specs.getValue("phone.observe").hitl)
        assertTrue(specs.getValue("phone.task").timeoutOverrideMs!! >= PhoneTaskCommands.MAX_RUN_MS)
        assertTrue(specs.getValue("phone.task.attach").timeoutOverrideMs!! >= PhoneTaskCommands.MAX_RUN_MS) // Core 重启后接回：等到它做完
    }

    @Test fun enterToSendOnlyInChatApps() {
        assertTrue(TapWords.entersSend("com.tencent.mm", null))
        assertFalse(TapWords.entersSend("com.xunmeng.pinduoduo", "搜索商品"))
    }
}
