// 同一份录音的两条投递路（后台同步 MediaTextReader.round / 主动取回 MediaCommands.fetch）必须算出同一个原件指纹
// （meta.origin.content_ver）：不一致会各成一个 origin，Core 侧 media_origins 里同一场录音拆成两份、覆盖永远算不满（CORE-088 / CORE-092）。
// 不碰 Android：只比纯函数与一条反射调用（verOf 是 MediaTextReader 的私有方法，签名只吃 Media，不读文件）。
package dev.yoli.pam.node

import dev.yoli.pam.node.MediaTextRules.Media
import dev.yoli.pam.node.MediaTextRules.RECORDINGS
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaCommandsContentVerTest {
    private fun media(bytes: Long = 20_480_000L, modified: Long = 1_700_000_000_000L, durationMs: Long = 640_000L) =
        Media(id = 101L, source = RECORDINGS, name = "会议.m4a", at = modified, added = modified,
              durationMs = durationMs, modified = modified, mime = "audio/mp4", bytes = bytes, recording = true)

    @Test fun `fetch uses the same content version as the background sync`() {
        val m = media()
        val expected = MediaTextParts.cheapVer(m.bytes, m.modified, m.durationMs)
        assertEquals(expected, MediaCommands.contentVer(m))
        // 后台那条路的 verOf 是同一个算法：反射调一次，两边钉在一起，谁改了都能红
        val method = MediaTextReader::class.java.getDeclaredMethod("verOf", Media::class.java)
        method.isAccessible = true
        assertEquals(MediaCommands.contentVer(m), method.invoke(MediaTextReader, m))
    }

    @Test fun `content version is no longer a constant and tracks the file`() {
        assertNotEquals("1", MediaCommands.contentVer(media()))
        // 字节数 / 修改时间 / 时长任一变，就是另一份原件（Core 按 origin 聚合，指纹必须跟着变）
        val base = MediaCommands.contentVer(media())
        assertNotEquals(base, MediaCommands.contentVer(media(bytes = 20_480_001L)))
        assertNotEquals(base, MediaCommands.contentVer(media(modified = 1_700_000_001_000L)))
        assertNotEquals(base, MediaCommands.contentVer(media(durationMs = 641_000L)))
        assertEquals(MediaCommands.contentVer(media()), MediaCommands.contentVer(media()))
    }

    @Test fun `content version fits Core's ORIGIN_VER_RE`() {
        // core/src/pam/ingest/recognition.py 的 ^[A-Za-z0-9_.-]{0,64}$：不合规会被当成没报版本（CORE-092 的告警那条路）
        val ver = MediaCommands.contentVer(media())
        assertTrue(Regex("^[A-Za-z0-9_.-]{0,64}$").matches(ver))
        assertEquals("s20480000m1700000000000d640000", ver)
    }
}
