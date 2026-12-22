// 灵感卡片解析与筛选：intro / description / media.icon 来自 Core entry，资产 URL 只认本灵感路径。
// 运行：./gradlew :app:testCnDebugUnitTest --tests dev.yoli.pam.InspirationCardTest
// 依赖：JUnit + kotlinx.serialization，无需设备或 Core。
package dev.yoli.pam

import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.ui.filterInspirations
import dev.yoli.pam.ui.groupInspirations
import dev.yoli.pam.ui.inspirationAssetUrl
import dev.yoli.pam.ui.toInspirationCard
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class InspirationCardTest {
    private fun obj(s: String) = FrameCodec.json.parseToJsonElement(s) as JsonObject
    private val base = "http://10.0.2.2:18999"

    private val full = obj("""{"id":"a-099","name":"会议纪要","summary":"短摘要","intro":"一句话介绍","description":"详细介绍正文",
        "market_category":"知识工作","tags":["会议","纪要"],"media_label":"示意",
        "media":{"icon":"/v1/inspiration/assets/a-099/media/icon.gif","gif":"/v1/inspiration/assets/a-099/media/demo.gif","poster":"/v1/inspiration/assets/a-099/media/poster.png"},
        "adoption":{"enabled":false},"actions":{"add":false,"run_demo":true,"show_demo":true},
        "prerequisites":[{"id":"audio","description":"会议录音","required":true},{"id":"x","required":false}]}""")

    @Test fun parsesCardFields() {
        val c = full.toInspirationCard(base)
        assertEquals("a-099", c.id)
        assertEquals("一句话介绍", c.intro)
        assertEquals("详细介绍正文", c.description)
        assertEquals("$base/v1/inspiration/assets/a-099/media/icon.gif", c.iconUrl)
        assertEquals("$base/v1/inspiration/assets/a-099/media/demo.gif", c.gifUrl)
        assertEquals("$base/v1/inspiration/assets/a-099/media/poster.png", c.posterUrl)
        assertTrue(c.illustrative); assertTrue(c.canShow); assertTrue(c.canRun)
        assertTrue(c.added); assertFalse(c.enabled)
        assertEquals(listOf("会议录音"), c.prerequisites) // 不把缺少说明的内部 id 当作用户材料名称。
    }

    @Test fun fallsBackToSummaryAndNoMedia() {
        val c = obj("""{"id":"b","name":"B","summary":"摘要","media":null,"actions":{"show_demo":true}}""").toInspirationCard(base)
        assertEquals("摘要", c.intro); assertEquals("摘要", c.description)
        assertNull(c.iconUrl); assertNull(c.gifUrl)
        assertFalse(c.canShow) // 没有可加载的 gif 不显示「看演示」
        assertFalse(c.canRun) // actions 里没有 run_demo（设置里的开关关着）：没有运行入口
        assertFalse(c.added)
    }

    @Test fun noBaseMeansNoMediaUrls() {
        val c = full.toInspirationCard(null)
        assertNull(c.iconUrl); assertFalse(c.canShow)
    }

    @Test fun assetPathsAreScoped() {
        assertEquals("/v1/inspiration/assets/a/media/icon.gif", inspirationAssetUrl("a", "media/icon.gif"))
        assertEquals("/v1/inspiration/assets/a/x.gif", inspirationAssetUrl("a", "/v1/inspiration/assets/a/x.gif"))
        assertNull(inspirationAssetUrl("a", "/v1/inspiration/assets/b/x.gif"))
        assertNull(inspirationAssetUrl("a", "https://evil.example/x.gif"))
        assertNull(inspirationAssetUrl("a", "../b/x.gif"))
        assertNull(inspirationAssetUrl("a", "/v1/inspiration/assets/a/../b/x.gif"))
    }

    @Test fun filtersBySearchAndCategory() {
        val a = full.toInspirationCard(base)
        val b = obj("""{"id":"b","name":"视频剪辑","summary":"剪片子","market_category":"多模态","tags":["Video"]}""").toInspirationCard(base)
        val all = listOf(a, b)
        assertEquals(all, filterInspirations(all, "", ""))
        assertEquals(listOf(b), filterInspirations(all, "", "多模态"))
        assertEquals(listOf(a), filterInspirations(all, "一句话", ""))
        assertEquals(listOf(b), filterInspirations(all, "video", "")) // 标签、不分大小写
        assertEquals(listOf(a), filterInspirations(all, " 纪要 ", "知识工作"))
        assertTrue(filterInspirations(all, "纪要", "多模态").isEmpty())
    }

    @Test fun groupsByCategoryInFixedOrder() {
        fun c(id: String, cat: String) = obj("""{"id":"$id","name":"$id","market_category":"$cat"}""").toInspirationCard(base)
        val x = c("x", "娱乐"); val y = c("y", "生产力"); val z = c("z", "其他"); val w = c("w", "生产力")
        val g = groupInspirations(listOf(x, y, z, w), listOf("生产力", "娱乐"))
        assertEquals(listOf("生产力", "娱乐", "其他"), g.map { it.first })
        assertEquals(listOf(y, w), g[0].second) // 区内保持原顺序
        assertTrue(groupInspirations(emptyList(), listOf("生产力")).isEmpty())
    }
}
