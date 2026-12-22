// 「立即同步」的两件事一起测（node/SyncKick.kt）：
//   ① 按源点名时跑哪套 reader、以及 60 s 节流：录音 / 视频落到 MediaTextReader，图片和回填类不归它，空、垃圾 id、只有前缀都算没有；
//      节流的边界（从没跑过 / 刚好到点 / 差一毫秒 / 时钟倒着走）。
//   ② 这一下到底踢到哪（D13）：录音源（android.recordings）现在会被 kick 到；踢不动时返回 skipped + 原因（没登记 / 读取关着 /
//      录音转文字关着），不静默当成同步成功；图片源行为与改动前一致，回填类的源照旧说「不走 kick」。
// 不碰 Android，纯 JVM 跑：./gradlew :app:testDebugUnitTest --tests '*SyncKickTest*'
package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SyncKickTest {
    private val all = setOf(ImageRules.SHOTS, ImageRules.PICS, MediaTextRules.RECORDINGS, MediaTextRules.VIDEOS)

    // ---------------- ① 映射与节流 ----------------
    @Test fun `recordings and videos both go to media_text`() {
        assertEquals("media_text", SyncKick.readerOf("android.recordings"))
        assertEquals("media_text", SyncKick.readerOf("android.videos"))
        // 去掉前缀的裸 id 也认（resync 那一路就是这么传的）
        assertEquals("media_text", SyncKick.readerOf("recordings"))
        assertEquals("media_text", SyncKick.readerOf("videos"))
    }

    @Test fun `image sources are not ours`() {
        // 图片两个源归 ImageReader（ImageRules.SOURCES 自己判），这里不能抢
        assertNull(SyncKick.readerOf("android.screenshots"))
        assertNull(SyncKick.readerOf("android.pictures"))
    }

    @Test fun `backfill sources and unknown ids have no reader`() {
        for (s in listOf("android.sms", "android.call_log", "android.contacts", "android.calendar", "android.photos", "android.whatever")) {
            assertNull(s, SyncKick.readerOf(s))
        }
    }

    @Test fun `empty and garbage sources have no reader`() {
        assertNull(SyncKick.readerOf(null))
        assertNull(SyncKick.readerOf(""))
        assertNull(SyncKick.readerOf("android."))
        assertNull(SyncKick.readerOf("recording")) // 少个 s 就是另一个 id，不猜
        // 前后空白不算不同的源（Core 拼 id 时偶尔带空格）
        assertEquals("media_text", SyncKick.readerOf(" android.recordings "))
    }

    @Test fun `first kick always runs`() {
        // last = 0：这个进程里还没跑过
        assertTrue(SyncKick.due(1_000L, 0L))
        assertTrue(SyncKick.due(0L, 0L))
    }

    @Test fun `a second kick inside 60 s is skipped, at 60 s it runs`() {
        val t = 5_000_000L
        assertFalse(SyncKick.due(t + 1L, t))
        assertFalse(SyncKick.due(t + SyncKick.GAP_MS - 1L, t))
        assertTrue(SyncKick.due(t + SyncKick.GAP_MS, t))
        assertTrue(SyncKick.due(t + SyncKick.GAP_MS * 3L, t))
    }

    @Test fun `clock going backwards does not wedge the throttle`() {
        // elapsedRealtime 正常只往前走；真回退了就当作到点，别把「立即同步」永久卡住
        assertTrue(SyncKick.due(100L, 5_000L))
    }

    @Test fun `gap can be overridden for other callers`() {
        assertTrue(SyncKick.due(now = 10_000L, last = 9_500L, gap = 500L))
        assertFalse(SyncKick.due(now = 10_000L, last = 9_600L, gap = 500L))
    }

    // ---------------- ② 这一下踢到哪 ----------------
    @Test fun `recordings source is kicked now`() {
        val p = SyncKick.plan(MediaTextRules.RECORDINGS, all, { true }, mediaTextOn = true)
        assertEquals(listOf(SyncKick.MEDIA), p.sources)
        assertTrue(p.skipped.isEmpty() && p.ok)
    }

    @Test fun `videos source goes the same media round`() {
        assertEquals(listOf(SyncKick.MEDIA), SyncKick.plan(MediaTextRules.VIDEOS, all, { true }, true).sources)
    }

    @Test fun `image sources behave exactly as before`() {
        for (s in ImageRules.SOURCES) {
            val p = SyncKick.plan(s, all, { true }, mediaTextOn = true)
            assertEquals(listOf(SyncKick.IMAGES), p.sources)
            assertTrue(p.skipped.isEmpty())
        }
    }

    @Test fun `not registered is skipped with a reason, not a silent success`() {
        val p = SyncKick.plan(MediaTextRules.RECORDINGS, setOf(ImageRules.SHOTS), { true }, true)
        assertFalse(p.ok)
        assertEquals(listOf(SyncKick.Skipped(MediaTextRules.RECORDINGS, SyncKick.NOT_REGISTERED)), p.skipped)
        assertTrue(p.line().contains("录音这次没同步"))
        assertTrue(p.line().contains(SyncKick.reason(SyncKick.NOT_REGISTERED)))
    }

    @Test fun `read disabled and media text off are different reasons`() {
        val off = SyncKick.plan(MediaTextRules.RECORDINGS, all, { false }, true)
        assertEquals(SyncKick.READ_DISABLED, off.skipped.single().reason)
        val noText = SyncKick.plan(MediaTextRules.RECORDINGS, all, { true }, mediaTextOn = false)
        assertEquals(SyncKick.MEDIA_TEXT_OFF, noText.skipped.single().reason)
        assertTrue(noText.line().contains("录音和视频转成文字"))
    }

    @Test fun `images that are switched off are skipped too`() {
        val p = SyncKick.plan(ImageRules.PICS, all, { false }, true)
        assertFalse(p.ok)
        assertEquals(SyncKick.Skipped(ImageRules.PICS, SyncKick.READ_DISABLED), p.skipped.single())
    }

    @Test fun `backfill sources keep going through DataBackfill`() {
        val p = SyncKick.plan("android.sms", all, { true }, true)
        assertTrue(p.sources.isEmpty())
        assertEquals(SyncKick.UNSUPPORTED, p.skipped.single().reason)
    }

    @Test fun `no source in the event says so`() {
        val p = SyncKick.plan(null, all, { true }, true)
        assertEquals(SyncKick.NOT_SPECIFIED, p.skipped.single().reason)
        assertFalse(p.ok)
        val empty = SyncKick.plan("", all, { true }, true)
        assertEquals(SyncKick.NOT_SPECIFIED, empty.skipped.single().reason)
        assertTrue(empty.line().contains("没说"))
    }

    @Test fun `offline keeps the source name so the page can say which one`() {
        val p = SyncKick.Plan(MediaTextRules.RECORDINGS, emptyList(), listOf(SyncKick.Skipped(MediaTextRules.RECORDINGS, SyncKick.OFFLINE)))
        assertTrue(p.line().contains("录音") && p.line().contains("没连上 Core"))
    }
}
