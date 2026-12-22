package dev.yoli.pam.ui

import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 视频原地播放：哪些文件算视频、一条消息里哪些文件卡折成「过程文件 N 个」（web 同规则：lib/inlineVideo.ts） */
class InlineVideoLogicTest {
    private fun file(id: String, name: String, vararg extra: Pair<String, Any?>) =
        Presentation(id, "file", jsonOf("artifact_id" to "art_$id", "name" to name, *extra))

    @Test fun playableExtensions() {
        for (n in listOf("a.mp4", "a.MP4", "a.m4v", "a.mov", "a.webm")) assertTrue(n, InlineVideoLogic.isInline(jsonOf("artifact_id" to "x", "name" to n)))
        for (n in listOf("a.mkv", "a.avi", "a.json", "a.jpg", "a.mp3")) assertFalse(n, InlineVideoLogic.isInline(jsonOf("artifact_id" to "x", "name" to n)))
        assertFalse("没有可取流的出处", InlineVideoLogic.isInline(jsonOf("name" to "a.mp4")))
        assertTrue("ext 字段优先", InlineVideoLogic.isInline(jsonOf("artifact_id" to "x", "name" to "cut", "ext" to "mp4")))
    }

    @Test fun foldsEveryOtherFileCardWhenThereIsAVideo() {
        val ps = listOf(file("1", "scan.json"), file("2", "plan.md"), file("3", "成片.mp4"), file("4", "接触表.jpg"),
            Presentation("5", "option", jsonOf("options" to listOf("好"))), Presentation("6", "image", jsonOf("images" to emptyList<String>())))
        val (keep, fold) = InlineVideoLogic.splitProcess(ps)
        assertEquals(listOf("3", "5", "6"), keep.map { it.id })
        assertEquals(listOf("1", "2", "4"), fold.map { it.id })
        assertEquals(3, InlineVideoLogic.foldCount(fold))
    }

    @Test fun noVideoNoFold() {
        val ps = listOf(file("1", "a.docx"), file("2", "b.md"))
        val (keep, fold) = InlineVideoLogic.splitProcess(ps)
        assertEquals(2, keep.size); assertTrue(fold.isEmpty())
    }

    @Test fun bundleCountsItsOwnFiles() {
        val bundle = Presentation("b", "file", jsonOf("viewer" to "bundle", "count" to 7))
        val (_, fold) = InlineVideoLogic.splitProcess(listOf(file("v", "x.mp4"), bundle, file("d", "a.md")))
        assertEquals(8, InlineVideoLogic.foldCount(fold))
        assertEquals(1, InlineVideoLogic.foldCount(listOf(Presentation("e", "file", jsonOf("viewer" to "bundle")))))
    }
}
