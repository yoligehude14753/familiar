package dev.yoli.pam

import dev.yoli.pam.ui.approvalCardOf
import dev.yoli.pam.ui.titleOf
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Core 给了标题（定时任务确认卡的 headline / category）时，卡片标题照用，字段分行显示；和 web test/approvalHeadline.test.ts 同一套 */
class ApprovalHeadlineTest {
    private val json = """{"kind":"send","channel":"connector","recipient":"familiar","recipient_display":"Familiar","body":"x",
        "headline":"设一个定时任务「盯订单」：每隔 4 小时一次","category":"定时任务",
        "fields":[{"label":"为什么设","value":"为了帮你盯着目标「北京到三亚」。"},{"label":"取消或修改","value":"同意后可在「目标」页里找到它。"}]}"""

    @Test fun headlineUsedAsTitle() {
        val c = approvalCardOf(Json.parseToJsonElement(json).jsonObject)
        assertEquals("定时任务" to "设一个定时任务「盯订单」：每隔 4 小时一次", titleOf(c, "Familiar"))
        assertEquals(2, c.fields.size)
        assertTrue(c.fields[1].first == "取消或修改")
    }

    @Test fun noHeadlineKeepsChannelTitle() {
        val c = approvalCardOf(Json.parseToJsonElement("""{"kind":"send","channel":"connector","recipient":"familiar","recipient_display":"Familiar"}""").jsonObject)
        assertEquals("", c.headline)
    }
}
