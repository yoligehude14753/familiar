// 照片按图片 + 视频实际授予显示（bugs-0.3.9.2 R-A15）、日历只读不再要写权限（P7）、活动行显示 Core 的 doing（Mac N2）。
package dev.yoli.pam

import android.Manifest
import dev.yoli.pam.node.NodePolicy
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.ChatMsg
import dev.yoli.pam.ui.SysPerms
import dev.yoli.pam.ui.SysPerms.State
import dev.yoli.pam.ui.ToolCall
import dev.yoli.pam.ui.approxText
import dev.yoli.pam.ui.sysRowLabel
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class AndroidSmall0393Test {
    @Test fun photosOnlyOnWhenImagesAndVideoGranted() {
        assertEquals(State.Granted, SysPerms.photosState(34, images = true, video = true, selected = false))
        assertEquals(State.Granted, SysPerms.photosState(33, images = true, video = true, selected = false))
        // R-A15：只给了图片不再写「已开启」
        assertEquals(State.Approximate, SysPerms.photosState(34, images = true, video = false, selected = false))
        assertEquals(State.Approximate, SysPerms.photosState(33, images = false, video = true, selected = false))
        // Android 14 只选了部分照片
        assertEquals(State.Approximate, SysPerms.photosState(34, images = false, video = false, selected = true))
        assertNull(SysPerms.photosState(33, images = false, video = false, selected = true)) // 33 没有部分访问
        assertNull(SysPerms.photosState(34, images = false, video = false, selected = false))
        assertEquals(R.string.nps_photos_partial, approxText("photos"))
        assertEquals(R.string.np_approximate, approxText("location"))
    }

    @Test fun locationOnlyOnWhenFineAndCoarseGranted() {
        assertEquals(State.Granted, SysPerms.locationState(fine = true, coarse = true))
        assertEquals(State.Approximate, SysPerms.locationState(fine = false, coarse = true))
        // 只有精确没有大致：不报 granted（设备页、node.register 都按没开），交给 ShellGrants 补
        assertNull(SysPerms.locationState(fine = true, coarse = false))
        assertNull(SysPerms.locationState(fine = false, coarse = false))
    }

    @Test fun firstOpenAsksVideoWhenOnlyImagesGranted() {
        assertTrue(SysPerms.photosNeedAsk(34, images = true, video = false, selected = false))
        assertTrue(SysPerms.photosNeedAsk(33, images = true, video = false, selected = false))
        assertTrue(SysPerms.photosNeedAsk(34, images = false, video = false, selected = false))
        assertFalse(SysPerms.photosNeedAsk(34, images = true, video = true, selected = false))
        // 用户在系统框里自己选了「部分照片」：不追问
        assertFalse(SysPerms.photosNeedAsk(34, images = false, video = false, selected = true))
    }

    @Test fun calendarReadAsksReadOnlyWriteIsSeparate() {
        assertArrayEquals(arrayOf(Manifest.permission.READ_CALENDAR), SysPerms.runtimePerms("calendar"))
        assertArrayEquals(arrayOf(Manifest.permission.READ_CALENDAR, Manifest.permission.WRITE_CALENDAR), SysPerms.runtimePerms("calendar_write"))
        assertEquals("calendar", NodePolicy.Group.Calendar.sys)
        assertEquals("calendar_write", NodePolicy.Group.CalendarWrite.sys)
        assertEquals(R.string.npg_calendar_write, sysRowLabel("calendar_write"))
        assertEquals(R.string.np_calendar, sysRowLabel("calendar"))
    }

    @Test fun activityRowUsesDoingWhenCoreSendsIt() {
        val doing = "在 Mac 上运行：swiftc …（第 3 次）"
        assertEquals(doing, ChatLogic.doing(jsonOf("name" to "exec.run", "doing" to doing)))
        assertNull(ChatLogic.doing(jsonOf("name" to "exec.run"))) // 旧 Core 不带
        assertNull(ChatLogic.doing(jsonOf("name" to "exec.run", "doing" to "  ")))
        val m = ChatLogic.toolStarted(ChatMsg("a1", "assistant", "", streaming = true), ToolCall("t1", "exec.run", "running", doing = doing))
        assertEquals(doing, ChatLogic.runningTool(m)?.doing)
        val old = ChatLogic.toolStarted(ChatMsg("a2", "assistant", "", streaming = true), ToolCall("t2", "browser.search", "running"))
        assertNull(ChatLogic.runningTool(old)?.doing)
    }

    private fun load(dir: String): Map<String, String> {
        val root = File(dir).takeIf { it.isDirectory } ?: File("app/$dir")
        val re = Regex("""<string name="([^"]+)"[^>]*>(.*?)</string>""", RegexOption.DOT_MATCHES_ALL)
        return root.listFiles { f -> f.name.startsWith("strings") && f.name.endsWith(".xml") }.orEmpty()
            .flatMap { f -> re.findAll(f.readText()).map { it.groupValues[1] to it.groupValues[2] }.toList() }.toMap()
    }

    @Test fun photoAndCalendarStringsExistInBothChannels() {
        val cn = load("src/main/res/values")
        val global = load("src/global/res/values")
        listOf("nps_photos", "nps_photos_desc", "nps_photos_partial", "nps_calendar_write_desc", "npg_calendar_write").forEach {
            assertFalse("cn 缺少或留空 $it", cn[it].isNullOrBlank())
            assertFalse("global 缺少或留空 $it", global[it].isNullOrBlank())
        }
    }
}
