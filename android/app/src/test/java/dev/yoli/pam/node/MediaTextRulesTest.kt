// 录音和视频转成文字的纯规则（node/MediaTextRules.kt）：哪些音频算录音、新出现的先送且存量可关、声音换成 16 kHz 单声道、视频取帧时间点、几帧的字去重。
package dev.yoli.pam.node

import dev.yoli.pam.node.MediaTextRules.Media
import dev.yoli.pam.node.MediaTextRules.RECORDINGS
import dev.yoli.pam.node.MediaTextRules.VIDEOS
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaTextRulesTest {
    @Test fun `ringtones and music are not recordings`() {
        assertTrue(MediaTextRules.isRecording(ringtone = false, alarm = false, notification = false, music = false, recording = false))
        assertTrue(MediaTextRules.isRecording(ringtone = false, alarm = false, notification = false, music = true, recording = true))
        assertFalse(MediaTextRules.isRecording(ringtone = false, alarm = false, notification = false, music = true, recording = false))
        assertFalse(MediaTextRules.isRecording(ringtone = true, alarm = false, notification = false, music = false, recording = true))
        assertFalse(MediaTextRules.isRecording(ringtone = false, alarm = true, notification = false, music = false, recording = false))
    }

    private fun m(id: Long, src: String, added: Long, at: Long = added) = Media(id, src, "f$id", at, added, 1000)

    @Test fun `new files go first, newest first, then backlog only when allowed`() {
        val base = mapOf(RECORDINGS to 100L, VIDEOS to 100L)
        val all = listOf(m(1, RECORDINGS, 50), m(2, RECORDINGS, 150), m(3, VIDEOS, 200), m(4, VIDEOS, 80), m(5, RECORDINGS, 300))
        val got = MediaTextRules.pick(all, setOf(5L), listOf(RECORDINGS, VIDEOS), base, backfill = true, n = 4)
        assertEquals(listOf(3L to true, 2L to true, 4L to false, 1L to false), got.map { it.first.id to it.second })
        assertEquals(listOf(3L, 2L), MediaTextRules.pick(all, setOf(5L), listOf(RECORDINGS, VIDEOS), base, backfill = false).map { it.first.id })
        assertEquals(listOf(2L, 1L), MediaTextRules.pick(all, setOf(5L), listOf(RECORDINGS), base, backfill = true).map { it.first.id }) // 读取关了的源不送
    }

    @Test fun `stereo 48k becomes mono 16k little endian`() {
        val n = 4800 // 0.1 秒
        val stereo = ShortArray(n * 2) { if (it % 2 == 0) 1000 else 3000 }
        val out = MediaTextRules.toMono16k(stereo, 2, 48_000)
        assertEquals(1600 * 2, out.size)
        assertEquals(2000, (out[0].toInt() and 0xff) or (out[1].toInt() shl 8))
        assertEquals(0, MediaTextRules.toMono16k(ShortArray(0), 1, 16_000).size)
    }

    @Test fun `frames avoid start and end, repeated text is dropped`() {
        assertEquals(listOf(2_500_000L, 5_000_000L, 7_500_000L), MediaTextRules.frameTimes(10_000, 3))
        assertEquals(emptyList<Long>(), MediaTextRules.frameTimes(0, 3))
        assertEquals("甲\n乙", MediaTextRules.joinFrames(listOf("甲", " 甲 ", "", "乙")))
    }
}
