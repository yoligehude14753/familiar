// net/MediaPrefetch.kt 的纯逻辑：什么样的文件值得在 Wi-Fi 下后台预取、从哪些卡里取文件对象、最近几条消息的卡怎么展开。
package dev.yoli.pam.net

import dev.yoli.pam.net.MediaPrefetch.Logic
import dev.yoli.pam.net.MediaPrefetch.Logic.Decision
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaPrefetchTest {
    private fun file(id: String = "art_1", name: String = "a.mp4", size: Long = 30L shl 20, type: String? = null) = buildJsonObject {
        put("artifact_id", id); put("name", name); put("mime", "application/octet-stream"); // mime 给了就不查 MimeTypeMap（单测里没有 Android 框架）
         put("size", size); put("mtime", 5); if (type != null) put("type", type)
    }
    private fun info(f: JsonObject = file()) = FileTransfer.Info.of(f)!!

    @Test fun decideOrder() {
        assertEquals(Decision.Go, Logic.decide(info(), 200.0, off = false, wifiUnmetered = true, cached = false))
        assertEquals(Decision.Off, Logic.decide(info(), 200.0, off = true, wifiUnmetered = true, cached = false))
        assertEquals(Decision.NotVideo, Logic.decide(info(file(name = "a.pdf")), 200.0, false, true, false))
        assertEquals(Decision.NoSize, Logic.decide(info(file(size = 0)), 200.0, false, true, false))
        assertEquals(Decision.TooBig, Logic.decide(info(file(size = 201L shl 20)), 200.0, false, true, false))
        assertEquals(Decision.Go, Logic.decide(info(file(size = 200L shl 20)), 200.0, false, true, false)) // 正好等于上限算够
        assertEquals(Decision.NotWifi, Logic.decide(info(), 200.0, false, wifiUnmetered = false, cached = false))
        assertEquals(Decision.Cached, Logic.decide(info(), 200.0, false, true, cached = true))
    }

    @Test fun capFollowsConfig() {
        assertEquals(Decision.TooBig, Logic.decide(info(), 20.0, false, true, false)) // 30 MB 超过下发的 20 MB
        assertEquals(Decision.Go, Logic.decide(info(), 50.0, false, true, false))
    }

    @Test fun videoByTypeOrExt() {
        assertTrue(Logic.isVideo(info(file(name = "clip.MOV"))))
        assertTrue(Logic.isVideo(info(file(name = "noext", type = "video"))))
        assertFalse(Logic.isVideo(info(file(name = "song.mp3", type = "audio"))))
    }

    @Test fun fileObjectsFromCards() {
        assertEquals(listOf(file("a")), Logic.fileObjects("file", file("a")))
        val items = buildJsonObject { put("items", JsonArray(listOf(buildJsonObject { put("file", file("x")) }, buildJsonObject { put("title", "无文件") }, buildJsonObject { put("file", file("y")) }))) }
        assertEquals(listOf("x", "y"), Logic.fileObjects("proactive_card", items).map { (it["artifact_id"] as kotlinx.serialization.json.JsonPrimitive).content })
        assertTrue(Logic.fileObjects("proactive_work", buildJsonObject { put("file", file("w")) }).isEmpty()) // 旧卡种已删：当普通文本
        assertTrue(Logic.fileObjects("letter", file("a")).isEmpty())
        assertTrue(Logic.fileObjects("file", null).isEmpty())
        assertTrue(Logic.fileObjects("file", buildJsonObject { put("name", "没有产物 id") }).isEmpty())
    }

    @Test fun recentPresentationsTakesLastN() {
        fun msg(id: String) = buildJsonObject { put("presentations", JsonArray(listOf(buildJsonObject { put("kind", "file"); put("data", file(id)) }))) }
        val got = Logic.recentPresentations(listOf(msg("1"), msg("2"), msg("3")), 2)
        assertEquals(listOf("2", "3"), got.map { (it.second!!["artifact_id"] as kotlinx.serialization.json.JsonPrimitive).content })
    }
}
