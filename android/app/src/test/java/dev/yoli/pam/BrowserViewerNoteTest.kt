// 云浏览器查看器提示行（Browser.kt viewerNote）：vnc 页 conn / reason → 显示哪句话。
// 0.3.7 A7：公网慢链路上握手完成后很久没有画面，以前 conn 一到 connected 提示就消失、画面纯黑；现在 connected 以第一帧为准，
// 中间有 slow（垫截图）和 failed/no_frame（明说「实时画面一直没传过来」）两档可见提示。
package dev.yoli.pam

import dev.yoli.pam.ui.viewerNote
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class BrowserViewerNoteTest {
    private fun note(conn: String, reason: String? = null, gone: Boolean = false, controlling: Boolean = false, ended: Boolean = false, live: Boolean? = null) =
        viewerNote(conn, reason, gone, controlling, ended, live)

    @Test fun connectingStaysUntilFirstFrame() {
        assertEquals(R.string.br_connecting, note("connecting"))
        assertEquals(R.string.br_reconnecting, note("reconnecting"))
        // 握手完成但还没画面：vnc 页仍报 connecting，提示不消失
        assertEquals(R.string.br_connecting, note("connecting", live = true))
    }

    @Test fun slowShowsScreenshotHint() {
        assertEquals(R.string.br_slow, note("slow"))
        assertEquals(R.string.br_slow, note("slow", live = true, ended = false))
    }

    @Test fun failedDistinguishesNoFrameFromDisconnect() {
        assertEquals(R.string.br_no_frame, note("failed", reason = "no_frame"))
        assertEquals(R.string.br_disconnected, note("failed"))
        assertEquals(R.string.br_disconnected, note("failed", reason = ""))
        assertEquals(R.string.br_disconnected, note("failed", reason = "something_else"))
    }

    @Test fun connectedFallsThroughToTaskState() {
        assertNull(note("connected"))
        assertEquals(R.string.br_gone, note("gone", gone = true))
        assertEquals(R.string.br_controlling, note("connected", controlling = true))
        assertEquals(R.string.br_ended, note("connected", ended = true))
        assertEquals(R.string.br_no_live, note("connected", live = false))
        // 连接状态优先于任务状态
        assertEquals(R.string.br_slow, note("slow", controlling = true))
        assertEquals(R.string.br_no_frame, note("failed", reason = "no_frame", ended = true))
    }

    // 0.3.9.1 A3-5：接管着但实时画面断了，只剩截图，要明说操作不了
    @Test fun controllingWithoutLiveViewSaysScreenshotOnly() {
        assertEquals(R.string.br_shot_only, note("failed", controlling = true))
        assertEquals(R.string.br_shot_only, note("connected", controlling = true, live = false))
        assertEquals(R.string.br_controlling, note("connected", controlling = true, live = true))
        assertEquals(R.string.br_gone, note("gone", gone = true, controlling = true))
    }
}
