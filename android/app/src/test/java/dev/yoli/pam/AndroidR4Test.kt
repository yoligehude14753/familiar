// 0.3.9.3 真机第四轮（bugs-0.3.9.3 A13、A14、A16、A19）：图片 / 视频分开算的相册权限与工具返回、补问只问一次、
// 权限页照片一行写清缺哪类、付款审批送整页文字、设备页同一台机器只列一条。
package dev.yoli.pam

import dev.yoli.pam.hands.PhoneGuard
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.MediaReask
import dev.yoli.pam.node.MediaRows
import dev.yoli.pam.node.MediaRows.Reach
import dev.yoli.pam.node.Summaries
import dev.yoli.pam.ui.DeviceGroups
import dev.yoli.pam.ui.photosMissing
import dev.yoli.pam.ui.photosPartialText
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AndroidR4Test {
    private val imagesOnly = MediaRows.Access.of(34, images = true, video = false, selected = false)

    @Test fun accessSplitsImagesAndVideos() {
        assertEquals(MediaRows.Access(Reach.ALL, Reach.NONE), imagesOnly)
        assertEquals(MediaRows.Access(Reach.ALL, Reach.ALL), MediaRows.Access.of(34, true, true, false))
        assertEquals(MediaRows.Access(Reach.SELECTED, Reach.SELECTED), MediaRows.Access.of(34, false, false, true))
        assertEquals(MediaRows.Access(Reach.NONE, Reach.NONE), MediaRows.Access.of(33, false, false, true)) // API 33 没有「部分照片」
        assertEquals(MediaRows.Access(Reach.ALL, Reach.ALL), MediaRows.Access.of(32, true, false, false)) // READ_EXTERNAL_STORAGE 管两类
        assertFalse(MediaRows.Access.of(34, false, false, false).any)
    }

    @Test fun videoSearchWithoutVideoPermissionIsBlockedNotEmpty() {
        val g = MediaRows.gate(imagesOnly, "video")
        assertTrue(g.blocked)
        assertEquals(listOf("video"), g.missing)
        val msg = MediaRows.blockedMessage(g, asked = true)
        assertTrue(msg.startsWith("permission_missing: video"))
        assertTrue("不代表相册里没有视频" in msg && "设置 › 权限 › 照片和视频" in msg && "已经弹出补开提示" in msg)
        assertFalse("已经弹出" in MediaRows.blockedMessage(g, asked = false))
    }

    @Test fun allSearchWithoutVideoReturnsImagesAndSaysWhy() {
        val g = MediaRows.gate(imagesOnly, null)
        assertFalse(g.blocked)
        val note = MediaRows.partialNote(g).toMap()
        assertEquals(listOf("video"), note["permission_missing"])
        assertTrue((note["access_note"] as String).contains("不是相册里没有"))
        assertTrue(MediaRows.partialNote(MediaRows.gate(MediaRows.Access(Reach.ALL, Reach.ALL), null)).isEmpty())
        assertFalse(MediaRows.gate(imagesOnly, "image").blocked)
        // 只选了部分：不算缺，但要说结果只含选中的
        val sel = MediaRows.partialNote(MediaRows.gate(MediaRows.Access(Reach.SELECTED, Reach.SELECTED), "video")).toMap()
        assertTrue("permission_missing" !in sel && (sel["access_note"] as String).contains("选中的"))
    }

    @Test fun metaSummaryVideosUnreadableNotZero() {
        val o = Summaries.unreadable(MediaRows.gate(imagesOnly, "all"))
        assertEquals("不可读（没有视频权限）", o["videos"]!!.jsonPrimitive.content)
        assertEquals(JsonArray(listOf(JsonPrimitive("video"))), o["permission_missing"])
        assertTrue(Summaries.unreadable(MediaRows.gate(MediaRows.Access(Reach.ALL, Reach.ALL), "all")).isEmpty())
    }

    @Test fun reaskOncePerBuild() {
        assertTrue(MediaReask.due(null, 451900))
        assertTrue(MediaReask.due(451832, 451900)) // 升级后再问一次
        assertFalse(MediaReask.due(451900, 451900))
    }

    @Test fun reaskOnceEverInRestrictedMode() {
        // 受限模式每项只主动问一次：照片补问改走按需询问，和权限页、首启共用 guided_v.photos。
        // 问过（用户没给）之后，升级、恢复前台都不再弹框也不再发通知；工具结果里不说「已经弹出补开提示」
        val records = mutableSetOf<String>()
        val ledger = object : dev.yoli.pam.node.PermissionAsks.Ledger {
            override fun guided(item: String) = item in records
            override fun markGuided(item: String) { records += item }
            override fun markSystemAsked(item: String) {}
        }
        var dialogs = 0; var notifications = 0
        val phone = object : dev.yoli.pam.node.PermGuide.Asker {
            override fun foreground() = true
            override suspend fun dialog(onShown: () -> Unit): dev.yoli.pam.node.PermissionBroker.Outcome { dialogs++; onShown(); return dev.yoli.pam.node.PermissionBroker.Outcome.Refused }
            override fun dialogOpen() = false
            override fun canNotify() = true
            override fun notifyUser() { notifications++ }
            override fun granted(item: String) = false
        }
        val replies = (1..3).map { kotlinx.coroutines.runBlocking { dev.yoli.pam.node.PermissionAsks.askOnce(MediaReask.ITEM, ledger, phone) } }
        assertEquals(1, dialogs); assertEquals(0, notifications)
        assertTrue(replies.none(MediaReask::prompted))
    }

    @Test fun permissionsRowNamesWhatIsMissing() {
        assertEquals(listOf("video"), photosMissing(imagesOnly))
        assertEquals(R.string.nps_photos_only_images, photosPartialText(imagesOnly))
        assertEquals(R.string.nps_photos_only_videos, photosPartialText(MediaRows.Access(Reach.NONE, Reach.ALL)))
        assertEquals(R.string.nps_photos_partial, photosPartialText(MediaRows.Access(Reach.SELECTED, Reach.SELECTED)))
        assertTrue(photosMissing(MediaRows.Access(Reach.SELECTED, Reach.SELECTED)).isEmpty())
    }

    private fun el(ref: String, name: String, x: Int, y: Int, clickable: Boolean = false) =
        UiElement(ref, if (clickable) "Button" else "TextView", name, x, y, listOf(x - 10, y - 10, x + 10, y + 10), null, clickable, false, false)

    @Test fun checkoutDetailKeepsClickableRowsInScreenOrder() {
        val s = ScreenSnapshot("s", "com.sankuai.meituan", listOf(
            el("@e5", "去结算", 900, 2400, clickable = true),
            el("@e4", "15.5", 200, 2402), el("@e3", "¥", 160, 2398), el("@e2", "合计", 80, 2400),
            el("@e1", "示例好水送到家（示例站）", 300, 300, clickable = true),
            el("@e6", "景田 18.9L 单桶", 300, 800, clickable = true),
        ), 1080, 2712)
        assertEquals("示例好水送到家（示例站）\n景田 18.9L 单桶\n合计 ¥ 15.5 去结算", PhoneGuard.checkoutDetail(s))
        assertEquals("", PhoneGuard.detail(ScreenSnapshot("s", "x", listOf(el("@e1", "去结算", 1, 1, clickable = true)), 10, 10)))
    }

    @Test fun checkoutDetailKeepsTheBottomBarWhenThePageIsLong() {
        val rows = (1..40).map { el("@e$it", "入住信息说明第${it}行，这里是一段比较长的页面文字", 300, 100 + it * 40) }
        val bar = listOf(el("@e90", "¥322", 100, 2600), el("@e91", "已优惠¥27", 220, 2602), el("@e92", "极速支付", 900, 2600, clickable = true))
        val d = PhoneGuard.checkoutDetail(ScreenSnapshot("s", "com.sankuai.meituan", rows + bar, 1080, 2712))
        assertTrue(d.length <= 1001)
        assertTrue(d.startsWith("入住信息说明第1行"))
        assertTrue(d.endsWith("¥322 已优惠¥27 极速支付"))
    }

    private fun dev(id: String, name: String, online: Boolean, seen: Long, family: String = "computer", platform: String = "macos") =
        DeviceGroups.Dev(id, name, family, platform, online, seen)

    @Test fun devicesListedOneByOneAndOldOnesFolded() {
        val day = 24 * 3600_000L
        val now = 100 * day
        val a = DeviceGroups.arrange(listOf(
            dev("me", "Xiaomi 2312DRA50C", true, now, "phone", "android"),
            dev("old-me", "Xiaomi 2312DRA50C", false, now - day, "phone", "android"),
            dev("mac-1", "admin的MacBook Air", true, now - 5_000),
            dev("mac-2", "admin的MacBook Air", true, now - 1_000),
            dev("web-1", "Mac 浏览器", true, now, platform = "web"),
            dev("web-2", "Mac 浏览器", false, now - 29 * day, platform = "web"),
            dev("smoke", "冒烟脚本", false, now - 31 * day, platform = "linux"),
            dev("never", "没有时间", false, 0L, platform = "linux"),
        ), "me", now)
        // 同名的几台各占一行（移除只移那一台），和 web 一样 30 天没在线才收进「以前的设备」，没有时间的不收
        assertEquals(listOf("web-1", "mac-2", "mac-1", "old-me", "web-2", "never"), a.others.map { it.nodeId })
        assertEquals(listOf("smoke"), a.past.map { it.nodeId })
        assertEquals(30, DeviceGroups.PAST_DAYS)
    }
}
