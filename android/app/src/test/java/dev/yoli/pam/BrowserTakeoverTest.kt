// 云浏览器「接管」入口的显示条件（Browser.kt BrowserTask.canTakeover）和查看器状态日志（BrowserViewerLog）。
// bugs-0.3.9 A2：任务做完、窗口还开着时，查看器顶栏和「更多」里都没有接管入口（以前 completed 不在可接管的显示态里）。
package dev.yoli.pam

import dev.yoli.pam.ui.BrowserTask
import dev.yoli.pam.ui.BrowserViewerLog
import dev.yoli.pam.ui.canTakeover
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BrowserTakeoverTest {
    private fun obj(s: String) = Json.parseToJsonElement(s).jsonObject
    private fun task(ds: String = "completed", preview: Boolean = true, allowed: Boolean = true, vnc: Boolean = true, owner: String = "agent", kind: String = "main_agent") =
        BrowserTask(obj("""{"browser_task_id":"browser-task:x","session_id":"s","title":"t","display_status":"$ds","preview_available":$preview,
            "takeover_allowed":$allowed,"vnc_available":$vnc,"control_owner":"$owner","owner_kind":"$kind"}"""))

    @Test fun completedTaskWithOpenWindowCanBeTakenOver() {
        assertTrue(task().canTakeover())
        for (ds in listOf("working", "waiting", "needs_you", "paused", "failed")) assertTrue(ds, task(ds).canTakeover())
    }

    @Test fun notOfferedWhenItCannotWork() {
        for (ds in listOf("queued", "starting", "stopped")) assertFalse(ds, task(ds).canTakeover())
        assertFalse(task(allowed = false).canTakeover())  // 老 Core / 后台任务：Core 说不行
        assertFalse(task(preview = false).canTakeover())  // 窗口已关
        assertFalse(task(vnc = false).canTakeover())      // 没有实时画面就没有输入通道
        assertFalse(task(owner = "user").canTakeover())   // 已经在控制中（这时显示「交还给 Familiar」）
        assertTrue(task(ds = "", kind = "user").canTakeover())  // 手动窗口不看显示态
    }

    @Test fun viewerLogLineHasSizesAndNoSecrets() {
        val line = BrowserViewerLog.line(obj("""{"type":"pam-browser","conn":"failed","reason":"no_frame","live":true,"ended":false,"display_status":"completed",
            "view":"387x0","title":"我的银行","domain":"bank.example"}"""), "387x700")
        assertEquals("conn=failed reason=no_frame live=true ended=false ds=completed view=387x0 host=387x700", line)
        assertEquals("conn=- reason=- live=null ended=false ds=- view=- host=0x0", BrowserViewerLog.line(obj("{}"), "0x0"))
    }
}
