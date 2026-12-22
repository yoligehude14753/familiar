// 「哪些音频算录音」的判定优先级（node/MediaTextRules.kt: isRecording / listed）—— D22 / D23 两条真机缺陷的回归单测：
//   ① MIUI/API 30 形态：is_music=1 + 录音目录 / m4a（K20 上 /storage/emulated/0/Download/Familiar/会议1-首次拜访.m4a）→ 必须认作录音；
//   ② 反例：纯音乐（is_music=1 + /sdcard/Music/）→ 不能认，否则把整个音乐库送去转写；
//   ③ media.list 与 media.fetch 同谓词（同一 scope、同一函数）→ 同一 id 两边都认；
//   ④ 老形态（拿不到 name/path/mime，只看 is_music / IS_RECORDING）不回归。
package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaScopeRulesTest {
    private val sync = MediaTextRules.Scope.SYNC
    private val demand = MediaTextRules.Scope.ON_DEMAND

    /** MediaStore 的一行：id + 判定要的那几列 */
    private class Row(val id: Long, val name: String, val path: String?, val mime: String?,
                      val music: Boolean = false, val isRec: Boolean = false,
                      val ringtone: Boolean = false, val alarm: Boolean = false, val notification: Boolean = false) {
        val rec = MediaTextRules.isRecording(name, path, mime, ringtone, alarm, notification, music, isRec)
        fun listed(s: MediaTextRules.Scope) = MediaTextRules.listed(s, rec, ringtone, alarm, notification)
    }

    // K20 真机那 4 条（adb content query 原样：relative_path=Download/Familiar/、mime_type=audio/mp4、is_music=1、无 IS_RECORDING 列）
    private val miui = Row(1481, "会议1-首次拜访.m4a", "Download/Familiar/", "audio/mp4", music = true)
    // 同一份文件被拷到 /sdcard/Podcasts 后 MediaStore 给 is_music=0 的那条（D13 当时拿它当 fixture）
    private val podcasts = Row(1829, "hy1.m4a", "Podcasts/", "audio/mp4", music = false)
    // 反例：音乐目录里的 mp3，以及被标成音乐、放在音乐目录里的 m4a
    private val mp3 = Row(2001, "young and beautiful.mp3", "Music/", "audio/mpeg", music = true)
    private val musicM4a = Row(2002, "album track 03.m4a", "Music/album/", "audio/mp4", music = true)

    @Test fun `MIUI music-flagged recording in Download is a recording`() {
        assertTrue(miui.rec)                                  // D22 的核心：is_music=1 不再一刀切排除
        assertTrue(miui.listed(sync))                         // 节律 / 立即同步那条路现在就认它
        assertTrue(miui.listed(demand))
        // 目录不是录音目录时，靠 mime/扩展名（audio/mp4 / .m4a）也要认出来
        val bare = Row(1481, "会议1-首次拜访.m4a", "Download/", "audio/mp4", music = true)
        assertTrue(bare.rec)
        val noMime = Row(1481, "会议1-首次拜访.m4a", "Download/Familiar/", null, music = true)
        assertTrue(noMime.rec)                                // mime 列被 provider 吞掉时还有文件名特征兜底
    }

    @Test fun `pure music in Music directory is never a recording`() {
        assertFalse(mp3.rec)
        assertFalse(mp3.listed(sync))
        assertFalse(musicM4a.rec)                             // 目录优先于 mime：Music/ 里的 m4a 也不转
        assertFalse(musicM4a.listed(sync))
        // ON_DEMAND（list include_music=true / fetch）能看见它们，但 is_recording 是 false —— 由调用方决定要不要取
        assertTrue(mp3.listed(demand))
        assertFalse(mp3.rec)
    }

    @Test fun `recorder directories are recognised without any mime or music flag`() {
        val dirs = listOf("MIUI/sound_recorder/app_rec/", "MIUI/sound_recorder/call_rec/", "MIUI/sound_recorder/fm_rec/",
            "Recordings/", "Podcasts/", "Podcast/", "Audio/录音/", "SoundRecorder/")
        for (d in dirs) {
            val r = Row(3000, "unknown.bin", d, null, music = true) // 故意 music=true、mime 也不给：只靠目录
            assertTrue("目录应认：$d", r.rec)
            assertTrue(r.listed(sync))
        }
        // 不带结尾斜杠、带反斜杠、大小写混着给的路径也要认（MediaStore 各厂商给法不一）
        assertTrue(MediaTextRules.isRecording("x.m4a", "Download/Familiar", null, false, false, false, true, false))
        assertTrue(MediaTextRules.isRecording("x.m4a", null, "AUDIO/MP4", false, false, false, true, false))
    }

    @Test fun `ringtone alarm notification never come in, even on demand`() {
        val ring = Row(4000, "ring.m4a", "Ringtones/", "audio/mp4", music = false, ringtone = true)
        val alarm = Row(4001, "闹钟.m4a", "Alarms/", "audio/mp4", alarm = true)
        val notif = Row(4002, "通知.m4a", "Notifications/", "audio/mp4", notification = true)
        for (r in listOf(ring, alarm, notif)) {
            assertFalse(r.rec)
            assertFalse(r.listed(sync))
            assertFalse(r.listed(demand))                     // 连 include_music=true 也不带进来（与改动前一致）
        }
    }

    @Test fun `list and fetch use the same predicate and scope`() {
        // 同一个函数、同一个 scope：media.list(include_music=true) 与 media.fetch 都走 MediaCommands.FETCH_SCOPE
        assertSame(MediaTextRules.Scope.ON_DEMAND, MediaCommands.FETCH_SCOPE)
        assertSame(MediaCommands.FETCH_SCOPE, MediaCommands.scopeOf(includeMusic = true))
        assertSame(MediaTextRules.Scope.SYNC, MediaCommands.scopeOf(includeMusic = false))

        val rows = listOf(miui, podcasts, mp3, musicM4a)
        val listedByList = rows.filter { it.listed(MediaCommands.scopeOf(includeMusic = true)) }.map { it.id }
        val seenByFetch = rows.filter { it.listed(MediaCommands.FETCH_SCOPE) }.map { it.id }
        assertEquals(listedByList, seenByFetch)               // 口径一致：list 有的 fetch 就有（D23）
        assertEquals(listOf(1481L, 1829L, 2001L, 2002L), seenByFetch)
        assertTrue(1481L in seenByFetch)                      // 真机上 fetch 1481 曾经回 not_found
        assertTrue(1829L in seenByFetch)
        // 节律那条路只看录音：音乐不进（但 MIUI 那条录音进）
        assertEquals(listOf(1481L, 1829L), rows.filter { it.listed(MediaTextRules.Scope.SYNC) }.map { it.id })
    }

    @Test fun `old shape still behaves exactly as before`() {
        // 老调用（不认识 name / path / mime）：等价于原来的 `!ringtone && !alarm && !notification && (recording || !music)`
        assertTrue(MediaTextRules.isRecording(ringtone = false, alarm = false, notification = false, music = false, recording = false))
        assertTrue(MediaTextRules.isRecording(ringtone = false, alarm = false, notification = false, music = true, recording = true))
        assertFalse(MediaTextRules.isRecording(ringtone = false, alarm = false, notification = false, music = true, recording = false))
        assertFalse(MediaTextRules.isRecording(ringtone = true, alarm = false, notification = false, music = false, recording = true))
        assertFalse(MediaTextRules.isRecording(ringtone = false, alarm = true, notification = false, music = false, recording = false))
        // 拿不到任何列（旧系统 / 查询失败）的新签名也要落到同一个兜底
        assertEquals(MediaTextRules.isRecording(false, false, false, true, false),
            MediaTextRules.isRecording(null, null, null, false, false, false, true, false))
        // MediaStore 的 id 还是原来那样进 Media（recording 标记跟着判定走，不再一律 true）
        val m = MediaTextRules.Media(7, MediaTextRules.RECORDINGS, "a.m4a", 0, 0, 1000)
        assertFalse(m.recording)                              // 默认值不假装是录音
    }
}
