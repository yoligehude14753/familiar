// 读图的纯规则（docs/design/portrait.md A.2–A.4）：截图 / 照片怎么分、哪些不读、这一轮读哪几张、什么条件下才读、上报条目与 [meta] 行、水位、解码和缩图尺寸。
package dev.yoli.pam.node

import dev.yoli.pam.node.ImageRules.Img
import dev.yoli.pam.node.ImageRules.Stats
import dev.yoli.pam.node.ImageRules.Sys
import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlinx.serialization.json.JsonArray

class ImageRulesTest {
    private val day = 86_400_000L
    private val t0 = 1_794_300_000_000L
    private val screens = listOf(1080 to 2400)
    private val never: (Long) -> Boolean = { error("不该去读 EXIF") }

    private fun img(
        id: Long, name: String = "IMG_$id.jpg", path: String? = "DCIM/Camera/", bucket: String? = "Camera",
        w: Int = 4000, h: Int = 3000, taken: Long = t0, added: Long = taken, mime: String? = "image/jpeg",
    ) = Img(id, name, mime, path, bucket, w, h, taken, added)

    // ---------------- 截图 / 照片 ----------------

    @Test fun screenshotByFolder() {
        assertTrue(ImageRules.isScreenshot(img(1, "a.jpg", "DCIM/Screenshots/", "Screenshots"), screens, never))
        assertTrue(ImageRules.isScreenshot(img(2, "a.jpg", "Pictures/Screenshots/", null), screens, never))
        assertTrue(ImageRules.isScreenshot(img(3, "a.jpg", "Pictures/截屏/", "截屏"), screens, never))
        assertTrue(ImageRules.isScreenshot(img(4, "a.jpg", null, "screenshots"), screens, never))
    }

    @Test fun screenshotByFileName() {
        for (n in listOf("Screenshot_2026-11-10-21-03-11_com.tencent.mm.jpg", "screenshot_1.png", "截屏 2026-11-10 21.03.11.png", "Screen Shot 2026-11-10 at 21.03.11.png", "CleanShot 2026-11-10.png"))
            assertTrue(n, ImageRules.isScreenshot(img(1, n, "Pictures/WeiXin/", "WeiXin", 800, 600), screens, never))
        assertFalse(ImageRules.isScreenshot(img(1, "my_screenshot_copy.jpg", "Download/", "Download", 800, 600), screens, never)) // 只认开头
    }

    @Test fun screenshotByScreenSizeWithoutCameraInfo() {
        val saved = img(1, "mmexport1794300000000.jpg", "Pictures/WeiXin/", "WeiXin", 1080, 2400)
        assertTrue(ImageRules.isScreenshot(saved, screens) { false })
        assertFalse(ImageRules.isScreenshot(saved, screens) { true }) // 尺寸对得上但有相机厂商 / 机型：是照片
        assertTrue(ImageRules.isScreenshot(saved.copy(width = 2400, height = 1080), screens) { false }) // 竖横互换
        assertTrue(ImageRules.isScreenshot(saved.copy(width = 2160, height = 4800), screens) { false }) // 整数倍
        assertFalse(ImageRules.isScreenshot(saved.copy(width = 1080, height = 2340), screens, never)) // 尺寸对不上：不用读 EXIF 就是照片
        assertFalse(ImageRules.isScreenshot(saved.copy(width = 2160, height = 2400), screens, never)) // 两边倍数不一样
        assertFalse(ImageRules.isScreenshot(saved.copy(width = 0, height = 0), screens, never))
        assertFalse(ImageRules.isScreenshot(saved, emptyList(), never)) // 读不到屏幕尺寸
        assertTrue(ImageRules.isScreenshot(saved.copy(width = 1440, height = 3200), listOf(1080 to 2400, 1440 to 3200)) { false }) // 能切分辨率的手机
    }

    @Test fun cameraAndSavedPicturesArePhotos() {
        assertFalse(ImageRules.isScreenshot(img(1), screens, never))
        assertFalse(ImageRules.isScreenshot(img(2, "mmexport1.jpg", "Pictures/WeiXin/", "WeiXin", 1280, 960), screens, never))
    }

    @Test fun appFromScreenshotName() {
        assertEquals("com.tencent.mm", ImageRules.appOf("Screenshot_2026-11-10-21-03-11_com.tencent.mm.jpg"))
        assertEquals("com.tencent.mm", ImageRules.appOf("Screenshot_2026-11-10-21-03-11-123_com.tencent.mm.jpg"))
        assertEquals("com.eg.android.AlipayGphone", ImageRules.appOf("Screenshot_20261110_210311_com.eg.android.AlipayGphone.png"))
        assertEquals("com.foo_bar.app", ImageRules.appOf("Screenshot_20261110_210311_com.foo_bar.app.jpg"))
        assertNull(ImageRules.appOf("Screenshot_20261110_210311.jpg"))
        assertNull(ImageRules.appOf("Screenshot_20261110_210311_WeChat.jpg")) // 三星写的是 App 名，不是包名
        assertNull(ImageRules.appOf("Screenshot_2026.11.10_21.03.11.jpg")) // 带点的时间不是包名
    }

    // ---------------- 不读的 ----------------

    @Test fun skipsGifOwnSavedAndTiny() {
        assertTrue(ImageRules.eligible(img(1)))
        assertFalse(ImageRules.eligible(img(2, mime = "image/gif")))
        assertFalse(ImageRules.eligible(img(3, "sticker.GIF", mime = null)))
        assertFalse(ImageRules.eligible(img(4, "out.png", "Pictures/Familiar/", "Familiar"))) // Familiar 自己存进去的
        assertFalse(ImageRules.eligible(img(5, w = 319, h = 200))) // 图标、表情
        // 截自 Familiar 自己界面的：内容本来就在会话里
        assertFalse(ImageRules.eligible(img(6, "Screenshot_2026-11-09-12-28-45-966_dev.yoli.pam.jpg", "DCIM/Screenshots/", "Screenshots")))
        assertTrue(ImageRules.eligible(img(7, "Screenshot_2026-11-09-12-28-45-966_com.tencent.mm.jpg", "DCIM/Screenshots/", "Screenshots")))
        // 长图不传图（只报文字）：长边超过短边 4 倍
        assertTrue(ImageRules.tooLong(1220, 9800))
        assertFalse(ImageRules.tooLong(1220, 2712))
        assertFalse(ImageRules.tooLong(0, 0))
        assertTrue(ImageRules.eligible(img(6, w = 320, h = 100)))
        assertTrue(ImageRules.eligible(img(7, w = 0, h = 0))) // 尺寸未知：留到解码时再看
    }

    // ---------------- 这一轮读哪几张 ----------------

    @Test fun pickScreenshotsFirstNewestFirst() {
        val shots = listOf(img(1, taken = t0 - 3 * day), img(2, taken = t0 - 1 * day), img(3, taken = t0 - 2 * day))
        val pics = listOf(img(10, taken = t0), img(11, taken = t0 - 5 * day))
        val got = ImageRules.pick(shots, pics, baseShots = t0 + day, basePics = t0 + day)
        assertEquals(listOf(2L, 3L, 1L, 10L, 11L), got.map { it.first.id }) // 照片比截图新也排在截图后面
        assertEquals(listOf(ImageRules.SHOTS, ImageRules.SHOTS, ImageRules.SHOTS, ImageRules.PICS, ImageRules.PICS), got.map { it.second })
    }

    @Test fun pickAtMostEightPerRound() {
        val shots = (1..20L).map { img(it, taken = t0 - it * day) }
        val pics = (100..120L).map { img(it, taken = t0 - it) }
        val got = ImageRules.pick(shots, pics, t0 + day, t0 + day)
        assertEquals(ImageRules.BATCH, got.size)
        assertEquals((1..8L).toList(), got.map { it.first.id }) // 截图没读到底，照片不出现
        // 截图只剩 3 张：读完接着读照片，凑满一轮
        val tail = ImageRules.pick(shots.take(3), pics, t0 + day, t0 + day)
        assertEquals(listOf(1L, 2L, 3L, 100L, 101L, 102L, 103L, 104L), tail.map { it.first.id })
        assertEquals(2, ImageRules.pick(shots, pics, t0 + day, t0 + day, limit = 2).size)
    }

    @Test fun pickNewArrivalsJumpTheQueue() {
        val base = t0
        val shots = listOf(img(1, taken = t0 - 9 * day), img(2, taken = t0 - 8 * day), img(3, taken = t0 + 60_000)) // 3 是开始读之后新截的
        val pics = listOf(img(10, taken = t0 - day), img(11, taken = t0 + 120_000), img(12, taken = t0 - 30 * day, added = t0 + 180_000)) // 11 新拍的；12 老照片刚存进来
        val got = ImageRules.pick(shots, pics, base, base)
        // 新增的截图 → 新增的照片（按拍摄时间先近后远）→ 存量截图 → 存量照片
        assertEquals(listOf(3L, 11L, 12L, 2L, 1L, 10L), got.map { it.first.id })
    }

    @Test fun pickSameTimeNewerIdFirstAndDisabledSourceEmpty() {
        assertEquals(listOf(6L, 5L), ImageRules.pick(listOf(img(5), img(6)), emptyList(), t0 + day, t0 + day).map { it.first.id })
        // 截图的读取关着（传空表）：照片直接读
        assertEquals(listOf(10L), ImageRules.pick(emptyList(), listOf(img(10)), t0 + day, t0 + day).map { it.first.id })
        assertTrue(ImageRules.pick(emptyList(), emptyList(), t0, t0).isEmpty())
    }

    // ---------------- 什么时候才读 ----------------

    @Test fun readsOnlyOnWifiWhileChargingOrScreenOff() {
        assertNull(ImageRules.waitFor(true, Sys(wifi = true, charging = true, screenOff = false, battery = 80)))
        assertNull(ImageRules.waitFor(true, Sys(wifi = true, charging = false, screenOff = true, battery = 50)))
        assertNull(ImageRules.waitFor(true, Sys(wifi = true, charging = true, screenOff = true, battery = 20))) // 正好 20% 可以读
        assertNull(ImageRules.waitFor(true, Sys(wifi = true, charging = true, screenOff = false, battery = -1))) // 电量读不到不拦
        assertEquals("charging", ImageRules.waitFor(true, Sys(wifi = true, charging = false, screenOff = false, battery = 90))) // 亮着屏又没充电
        assertEquals("charging", ImageRules.waitFor(true, Sys(wifi = true, charging = true, screenOff = true, battery = 19))) // 电量低于 20%，充着电也不读
        assertEquals("charging", ImageRules.waitFor(true, Sys(wifi = true, charging = false, screenOff = true, battery = 5)))
        assertEquals("wifi", ImageRules.waitFor(true, Sys(wifi = false, charging = true, screenOff = true, battery = 100))) // 流量 / 计费的 Wi-Fi
        assertEquals("wifi", ImageRules.waitFor(true, Sys(wifi = false, charging = false, screenOff = false, battery = 10))) // 先报 Wi-Fi
        assertEquals("permission", ImageRules.waitFor(false, Sys(wifi = false, charging = false, screenOff = false, battery = 10))) // 没授权排最前
        assertEquals("permission", ImageRules.waitFor(false, Sys(wifi = true, charging = true, screenOff = true, battery = 100)))
    }

    // ---------------- 上报的一条 ----------------

    @Test fun metaLineKeysSortedAndValuesCleaned() {
        assertEquals("[meta] album=Screenshots; app=com.tencent.mm; name=Screenshot_1_com.tencent.mm.jpg; size=1080x2400; type=screenshot",
            ImageRules.metaLine("screenshot", "Screenshot_1_com.tencent.mm.jpg", "Screenshots", 1080, 2400, "com.tencent.mm", null, noText = false))
        assertEquals("[meta] album=Camera; name=IMG_1.jpg; ocr=none; place=31.2304,121.4737; size=4000x3000; type=photo",
            ImageRules.metaLine("photo", "IMG_1.jpg", "Camera", 4000, 3000, null, ImageRules.place(31.23041, 121.47372), noText = true))
        // 没有的不写；值里的分号、换行不能把这一行拆坏
        assertEquals("[meta] name=a b.jpg; type=photo", ImageRules.metaLine("photo", "a;\nb.jpg", null, 0, 0, null, null, noText = false))
        assertEquals("[meta] type=photo", ImageRules.metaLine("photo", " ", "", 0, 0, "", "", noText = false))
    }

    @Test fun itemForScreenshot() {
        val i = img(88231, "Screenshot_2026-11-10-21-03-11_com.tencent.mm.jpg", "DCIM/Screenshots/", "Screenshots", 1080, 2400, taken = t0)
        val got = ImageRules.item(i, ImageRules.SHOTS, " 王姐：周六见\n好的 \n", "raw:android.screenshots/88231.jpg", 1080, 2400, null)
        assertEquals(jsonOf(
            "kind" to "image", "observed_at" to 1_794_300_000_000L, "raw_ref" to "raw:android.screenshots/88231.jpg", "dedup_key" to "image:88231",
            "text" to "王姐：周六见\n好的\n[meta] album=Screenshots; app=com.tencent.mm; name=Screenshot_2026-11-10-21-03-11_com.tencent.mm.jpg; size=1080x2400; type=screenshot",
        ), got)
        assertEquals(listOf("kind", "observed_at", "raw_ref", "dedup_key", "text"), got.keys.toList())
    }

    @Test fun itemForPhotoWithoutTextOrUpload() {
        // 照片：不写 app，带拍摄地点；没取出字写 ocr=none，正文只剩 [meta] 行（前面的换行留着，Core 按 "\n[meta] " 找这一行）；没传图（Core 回 413）不带 raw_ref
        val got = ImageRules.item(img(7, "IMG_7_com.fake.pkg.jpg"), ImageRules.PICS, "", null, 3000, 4000, "31.2304,121.4737")
        assertEquals(jsonOf(
            "kind" to "image", "observed_at" to t0, "dedup_key" to "image:7",
            "text" to "\n[meta] album=Camera; name=IMG_7_com.fake.pkg.jpg; ocr=none; place=31.2304,121.4737; size=3000x4000; type=photo",
        ), got)
        assertFalse("raw_ref" in got)
    }

    @Test fun textJoinedClippedAndRicherWins() {
        assertEquals("第一行\n第二行", ImageRules.joinLines(listOf(" 第一行 ", "", "  ", "第二行")))
        assertEquals("", ImageRules.joinLines(emptyList()))
        assertEquals(ImageRules.TEXT_MAX, ImageRules.clip("字".repeat(7000)).length)
        assertEquals("短", ImageRules.clip("  短\n"))
        assertEquals("周六下午三点朝阳公园", ImageRules.richer("周六下午三点朝阳公园", "3 2")) // 中文那份字多
        assertEquals("Meeting at 3pm Saturday", ImageRules.richer("3", "Meeting at 3pm Saturday")) // 拉丁那份字多
        assertEquals("ab", ImageRules.richer("ab", "c d")) // 一样多取前一份（空白不算字）
        assertEquals("", ImageRules.richer("", ""))
        val item = ImageRules.item(img(1), ImageRules.PICS, "字".repeat(7000), null, 1, 1, null)
        assertTrue(item.getValue("text").toString().length < 6200)
    }

    // ---------------- 水位 ----------------

    @Test fun statsCountDoneSkippedAndOldest() {
        val all = listOf(img(1, taken = t0), img(2, taken = t0 - day), img(3, taken = t0 - 2 * day), img(4, taken = t0 - 3 * day))
        val states = mapOf(1L to ImageRules.READ, 2L to ImageRules.SENSITIVE, 3L to ImageRules.UNREADABLE, 99L to ImageRules.READ) // 99 已经从相册删了，不算
        assertEquals(Stats(done = 3, total = 4, skipped = 1, oldest = t0 - 2 * day), ImageRules.stats(all, states))
        assertEquals(Stats(0, 4, 0, null), ImageRules.stats(all, emptyMap()))
        assertEquals(Stats(0, 0, 0, null), ImageRules.stats(emptyList(), states))
        assertEquals("reading", ImageRules.readState(Stats(3, 4, 1, null)))
        assertEquals("done", ImageRules.readState(Stats(4, 4, 1, null)))
        assertEquals("done", ImageRules.readState(Stats(0, 0, 0, null))) // 这个源一张图都没有
    }

    @Test fun cursorValuesAreAllStrings() {
        assertEquals("""{"done":"12","total":"340","skipped":"2","oldest":"1794000000000","state":"reading","at":"1794300000000"}""",
            ImageRules.cursor(Stats(12, 340, 2, 1_794_000_000_000L), "reading", null, t0).toString())
        assertEquals("""{"done":"0","total":"340","skipped":"0","state":"waiting","wait":"wifi","at":"1794300000000"}""",
            ImageRules.cursor(Stats(0, 340, 0, null), "waiting", "wifi", t0).toString())
        assertEquals("""{"done":"340","total":"340","skipped":"5","oldest":"1700000000000","state":"done","at":"1794300000000"}""",
            ImageRules.cursor(Stats(340, 340, 5, 1_700_000_000_000L), "done", null, t0).toString())
    }

    @Test fun cursorRoundTripAndSameProgress() {
        val st = Stats(12, 340, 2, 1_794_000_000_000L)
        val cur = ImageRules.cursor(st, "reading", null, t0)
        assertEquals(st, ImageRules.statsOf(cur)) // 没授权时沿用 Core 上一份水位里的数
        assertEquals(Stats(0, 0, 0, null), ImageRules.statsOf(null))
        assertTrue(ImageRules.sameProgress(cur, ImageRules.cursor(st, "reading", null, t0 + 999))) // 只有上报时间不同：不用再报
        assertFalse(ImageRules.sameProgress(cur, ImageRules.cursor(st.copy(total = 341), "reading", null, t0)))
        assertFalse(ImageRules.sameProgress(cur, ImageRules.cursor(st, "waiting", "charging", t0)))
        assertFalse(ImageRules.sameProgress(ImageRules.cursor(st, "waiting", "wifi", t0), ImageRules.cursor(st, "waiting", "charging", t0)))
        assertFalse(ImageRules.sameProgress(null, cur)) // Core 那边还没有水位：要报
    }

    // ---------------- 解码与缩图 ----------------

    @Test fun decodeSampleKeepsPixelsUnderCap() {
        assertEquals(1, ImageRules.sampleFor(1080, 2400)) // 普通截图：原图
        assertEquals(1, ImageRules.sampleFor(4000, 3000)) // 1200 万像素：原图
        assertEquals(2, ImageRules.sampleFor(8160, 6120)) // 5000 万像素
        assertEquals(4, ImageRules.sampleFor(12000, 9000)) // 1.08 亿像素
        assertEquals(2, ImageRules.sampleFor(1080, 15000)) // 长截图
        assertEquals(1, ImageRules.sampleFor(0, 0))
    }

    @Test fun thumbnailFitsLongEdge() {
        assertEquals(706 to 1568, ImageRules.fit(1080, 2400))
        assertEquals(1568 to 1176, ImageRules.fit(4000, 3000))
        assertEquals(1568 to 1568, ImageRules.fit(3000, 3000))
        assertEquals(800 to 600, ImageRules.fit(800, 600)) // 不放大
        assertEquals(1568 to 1, ImageRules.fit(20000, 2)) // 极细长的也至少 1 像素
        assertEquals(0, ImageRules.rotationOf(1))
        assertEquals(180, ImageRules.rotationOf(3))
        assertEquals(90, ImageRules.rotationOf(6))
        assertEquals(270, ImageRules.rotationOf(8))
        assertEquals(0, ImageRules.rotationOf(0))
    }

    @Test fun deviceSwitchStopsThisPhoneOnly() {
        val devs = JsonArray(listOf(jsonOf("device_id" to "phone-a", "read_enabled" to false), jsonOf("device_id" to "phone-b", "read_enabled" to true)))
        assertFalse(ImageRules.readOn(jsonOf("read_enabled" to true, "devices" to devs), "phone-a"))
        assertTrue(ImageRules.readOn(jsonOf("read_enabled" to true, "devices" to devs), "phone-b"))
        assertTrue(ImageRules.readOn(jsonOf("read_enabled" to true), "phone-c")) // 这部还没有数据：按整源
        assertFalse(ImageRules.readOn(jsonOf("read_enabled" to false, "devices" to devs), "phone-b"))
        assertFalse(ImageRules.readOn(null, "phone-a"))
    }

    /** 控制视图（control_only:true）的 devices 只列关着的那台，缺行 = 开，和完整行的读取判断一致 */
    @Test fun controlViewDeviceRowsKeepOnWhenAbsent() {
        val onlyOff = JsonArray(listOf(jsonOf("device_id" to "phone-a", "read_enabled" to false)))
        assertFalse(ImageRules.readOn(jsonOf("read_enabled" to true, "devices" to onlyOff), "phone-a"))
        assertTrue(ImageRules.readOn(jsonOf("read_enabled" to true, "devices" to onlyOff), "phone-b"))
        assertTrue(ImageRules.readOn(jsonOf("read_enabled" to true, "cursor" to null, "devices" to JsonArray(emptyList())), "phone-a"))
        assertFalse(ImageRules.readOn(jsonOf("read_enabled" to false, "cursor" to null, "devices" to JsonArray(emptyList())), "phone-b"))
    }
}
