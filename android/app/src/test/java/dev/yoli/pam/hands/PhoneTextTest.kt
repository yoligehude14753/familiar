// 手机任务的 JVM 测试直接加载两套渠道资源，保留真实的按钮和格式参数。
// 运行 PhoneTextTest 或使用 PhoneTextRule 的手机任务测试。
// 依赖 JUnit、Android 生成的 R 和 src 下两份 XML。
package dev.yoli.pam.hands

import dev.yoli.pam.R
import dev.yoli.pam.hands.mika.MikaAction
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Rule
import org.junit.Test
import org.junit.rules.ExternalResource
import org.w3c.dom.Element
import java.io.File
import java.util.Locale
import javax.xml.parsers.DocumentBuilderFactory

class PhoneTextRule(private val channel: String = "main") : ExternalResource() {
    private val original = phoneStrings

    override fun before() {
        val messages = if (channel == "global") global else main
        phoneStrings = { id, args -> String.format(Locale.ROOT, messages.getValue(id), *args) }
    }

    override fun after() { phoneStrings = original }

    companion object {
        private val main by lazy { load("main") }
        private val global by lazy { load("global") }

        private fun load(channel: String): Map<Int, String> {
            val file = File("src/$channel/res/values/strings_phone_handover.xml")
            val entries = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(file).getElementsByTagName("string")
            return (0 until entries.length).associate { i ->
                val item = entries.item(i) as Element
                val id = R.string::class.java.getField(item.getAttribute("name")).getInt(null)
                id to item.textContent
            }
        }
    }
}

class PhoneTextTest {
    @get:Rule val strings = PhoneTextRule("global")

    @Test fun actionsShowLabelsWithoutCoordinatesInputOrLinks() {
        assertEquals("Tap “Next”", MikaAction.Tap("@e12", null, null, "Next").said())
        assertEquals("Enter text", MikaAction.Type("@e1", "sample", false).said())
        assertEquals("Open the link", MikaAction.OpenLink("https://example.org", null).said())
        assertEquals("WeChat", phoneAppName("微信"))
        assertEquals("This app", phoneAppName("com.example.app"))
        assertEquals("Retrying (1 of 2)", StallClock.retrying(1))
    }

    @Test fun historyKeepsTheActualQuestionAndDropsOnlyTheHostInstructions() {
        val question = "Confirm the order in the app. Then tap Done."
        assertEquals(question, handoverQuestion(question))
        assertEquals(question, handoverQuestion("这一步要你自己在手机上做：$question。「App」那一页已经挪到手机主屏。做完点「好了」，我接着做。"))
        assertEquals("确认订单。再点「好了」。", handoverQuestion("这一步要你自己在手机上做：确认订单。再点「好了」。。已经试着把「App」那一页挪到手机主屏。"))
    }

    @Test fun handoverAsksForThePhoneActionOnly() {
        val action = MikaAction.parse("""{"action":"handoff"}""") as MikaAction.HandToUser
        assertEquals("Complete this step on your phone, then tap Done.", action.reason)
        assertFalse(Regex("[一-龥]").containsMatchIn(action.reason))
    }
}
