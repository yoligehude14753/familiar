// 文件的原始信息（Core ingest/file_origin.py 的端上一头）：截图 / 照片上报条目里可选的 `file` 对象——创建 / 拍摄时间、EXIF 时间、进相册时间、修改时间、
// 字节数、格式、所在文件夹；拿不到的键不写；没传 file 时条目和以前一模一样（旧 Core 不认这个键，当没有）。
package dev.yoli.pam.node

import dev.yoli.pam.node.ImageRules.Img
import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.TimeZone

class ImageFileOriginTest {
    // 2024-12-02 12:18:18 +08:00 = 1733113098
    private val shotAt = 1_733_113_098_000L
    private fun img(takenRaw: Long = shotAt, added: Long = shotAt + 5_000, modified: Long = shotAt + 5_000, bytes: Long = 356_000, mime: String? = "image/png") =
        Img(7, "Screenshot_2024-12-02-12-18-18-123_com.tencent.mm.png", mime, "Pictures/Screenshots/", "Screenshots", 1080, 2400,
            if (takenRaw > 0) takenRaw else added, added, takenRaw = takenRaw, modified = modified, bytes = bytes)

    @Test fun fileObjectCarriesEverythingTheSystemKnows() {
        val f = ImageRules.file(img(), exifAt = shotAt - 1_000)
        assertEquals(jsonOf(
            "created_at" to 1_733_113_098L, "taken_at" to 1_733_113_098L, "exif_at" to 1_733_113_097L, "added_at" to 1_733_113_103L, "modified_at" to 1_733_113_103L,
            "size_bytes" to 356_000L, "mime" to "image/png", "path" to "Pictures/Screenshots/",
        ), f)
    }

    @Test fun createdFallsBackFromSystemTakenToExifToAdded() {
        // 系统记了拍摄时间：用它；没记（微信保存的图）：EXIF 的拍摄时间；都没有：进相册时间
        assertEquals(1_733_113_098L, ImageRules.file(img(takenRaw = shotAt), exifAt = shotAt - 99_000).getValue("created_at").toString().toLong())
        val noTaken = ImageRules.file(img(takenRaw = 0), exifAt = shotAt - 99_000)
        assertEquals(1_733_112_999L, noTaken.getValue("created_at").toString().toLong())
        assertFalse("taken_at" in noTaken) // 系统没记的不假装记了
        val onlyAdded = ImageRules.file(img(takenRaw = 0), exifAt = null)
        assertEquals(1_733_113_103L, onlyAdded.getValue("created_at").toString().toLong())
        assertFalse("exif_at" in onlyAdded)
    }

    @Test fun missingFieldsAreLeftOut() {
        val f = ImageRules.file(Img(1, "a.jpg", null, null, null, 0, 0, 0L, 0L))
        assertTrue(f.isEmpty()) // 一点原始信息都没有：空对象，item 里不带 file
        val got = ImageRules.item(Img(1, "a.jpg", null, null, null, 0, 0, 5_000L, 5_000L), ImageRules.SHOTS, "字", null, 10, 10, null, f)
        assertFalse("file" in got)
    }

    @Test fun itemWithoutFileIsExactlyAsBefore_andWithFileAddsOnlyThatKey() {
        val i = img()
        val old = ImageRules.item(i, ImageRules.SHOTS, "王姐：周六见", "raw:android.screenshots/7.jpg", 1080, 2400, null)
        assertEquals(listOf("kind", "observed_at", "raw_ref", "dedup_key", "text"), old.keys.toList()) // 旧样子：没有 file
        val f = ImageRules.file(i, null)
        val new = ImageRules.item(i, ImageRules.SHOTS, "王姐：周六见", "raw:android.screenshots/7.jpg", 1080, 2400, null, f)
        assertEquals(old.keys.toList() + "file", new.keys.toList())
        assertEquals(old["text"], new["text"]) // 正文和 [meta] 行一个字没动：文件信息走结构化的 file，Core 入库时再折进去
        assertEquals(f, new["file"])
        assertEquals(shotAt, new.getValue("observed_at").toString().toLong()) // observed_at 仍是毫秒的拍摄时间
    }

    @Test fun exifTimeParsedWithOrWithoutOffset() {
        val cst = TimeZone.getTimeZone("GMT+08:00")
        assertEquals(shotAt, ImageRules.exifMillis("2024:12:02 12:18:18", null, cst))
        // 带 OffsetTimeOriginal：按它的偏移算，不看手机现在的时区
        assertEquals(shotAt, ImageRules.exifMillis("2024:12:02 04:18:18", "+00:00", TimeZone.getTimeZone("GMT-05:00")))
        assertEquals(shotAt, ImageRules.exifMillis("2024:12:02 12:18:18", "+08:00", TimeZone.getTimeZone("GMT-05:00")))
        // 没写 / 全零 / 格式不对 / 日期不存在：null，不抛
        assertNull(ImageRules.exifMillis(null, null, cst))
        assertNull(ImageRules.exifMillis("0000:00:00 00:00:00", null, cst))
        assertNull(ImageRules.exifMillis("2024-12-02 12:18:18", null, cst))
        assertNull(ImageRules.exifMillis("2024:13:45 12:18:18", null, cst))
        // 偏移写坏了：退回传进来的时区
        assertEquals(shotAt, ImageRules.exifMillis("2024:12:02 12:18:18", "garbage", cst))
    }

    @Test fun mediaCarriesFileInfoWithDefaultsForOldCallers() {
        val old = MediaTextRules.Media(1, MediaTextRules.RECORDINGS, "REC_1.m4a", shotAt, shotAt + 1000, 61_500)
        assertEquals(0L, old.modified)
        assertNull(old.mime)
        assertEquals(0L, old.bytes)
        val m = MediaTextRules.Media(2, MediaTextRules.VIDEOS, "VID_1.mp4", shotAt, shotAt + 1000, 22_000, modified = shotAt + 60_000, mime = "video/mp4", bytes = 5_000_000)
        assertEquals("video/mp4", m.mime)
        assertEquals(5_000_000L, m.bytes)
    }
}
