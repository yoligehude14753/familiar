// 选项卡的自由输入（Core 的 data.free_input，docs/design/options.md §3.1）：端上画不画输入框的真值表、
// chat.option.select 第三形态 {presentation_id, text} 的参数，以及跨端 fixture proto/fixtures/option_cards/cards.json
// 逐条对账（Core / web 读同一份，expect 写的就是要画出来的东西，这里只比端上看得见的部分）。
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.ChatLogic
import dev.yoli.pam.ui.Presentation
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class OptionFreeInputContractTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "proto/fixtures/option_cards/cards.json").exists() }
    private val cases = Json.parseToJsonElement(File(root, "proto/fixtures/option_cards/cards.json").readText()).jsonObject.getValue("cases").jsonArray

    private fun card(data: JsonObject, id: String = "p1") = Presentation(id, "option", data)

    /** Core 兜底的两颗按钮：有也能自由输入（没给选项时 Core 才补它俩，但老 Core 存的卡可能是 options 空 + free_input） */
    private val fallback = jsonOf("options" to JsonArray(listOf(
        jsonOf("text" to "继续", "option_id" to "p1:1"), jsonOf("text" to "取消", "option_id" to "p1:2"))), "free_input" to true)

    @Test fun showsFreeInputTruthTable() {
        assertTrue("Core 开了自由输入就画", ChatLogic.showsFreeInput(card(fallback)))
        assertTrue("一个选项都没有也照画（这是唯一来由）", ChatLogic.showsFreeInput(card(jsonOf("prompt" to "去哪儿吃", "free_input" to true))))
        assertFalse("老 Core 没这个字段就不画", ChatLogic.showsFreeInput(card(jsonOf("options" to JsonArray(listOf(jsonOf("text" to "好")))))))
        assertFalse("显式 false 不画", ChatLogic.showsFreeInput(card(jsonOf("free_input" to false))))
        assertFalse("只认布尔 true，字符串 \"true\" 不算（同 web）", ChatLogic.showsFreeInput(card(jsonOf("free_input" to "true"))))
        assertFalse("手机任务卡不参与：按钮是把动作送进任务，自由回答走聊天框",
            ChatLogic.showsFreeInput(card(jsonOf("free_input" to true, "phone" to jsonOf("run_id" to "prun_1", "kind" to "choose")))))
        assertTrue("phone 不是对象就不算手机任务卡", ChatLogic.showsFreeInput(card(jsonOf("free_input" to true, "phone" to "prun_1"))))
    }

    @Test fun optionTextParamsShape() {
        val p = card(fallback, id = "p_free")
        val q = ChatLogic.optionTextParams("s1", p, "改成 120 元")
        assertEquals("就是 chat.option.select 的第三形态，不多不少三个键", setOf("session_id", "presentation_id", "text"), q.keys)
        assertEquals("s1", q.str("session_id"))
        assertEquals("p_free", q.str("presentation_id"))
        assertEquals("改成 120 元", q.str("text"))
        assertFalse("自由输入不带 index（Core 按 text 分岔）", q.containsKey("index"))
        // 会话 id 还没解析出来（新旁聊）：照样发，Core 用卡自己的会话（同 optionParams）
        val noSid = ChatLogic.optionTextParams(null, p, "对")
        assertNull(noSid.str("session_id"))
        assertEquals("对", noSid.str("text"))
    }

    @Test fun fixtureCasesMatchWhatWeDraw() {
        assertEquals("4 个形状：兜底按钮 + 自由输入 / 普通选项 / 自由输入无选项 / 手机任务卡", 4, cases.size)
        cases.forEach { el ->
            val c = el.jsonObject
            val name = c.getValue("name").jsonPrimitive.content
            val p = card(c.getValue("data").jsonObject, name)
            val expect = c.getValue("expect").jsonObject
            val buttons = expect.getValue("buttons").jsonArray.map { it.jsonPrimitive.content }
            val visible = p.options.filter { it.isNotBlank() }
            assertEquals("$name：按钮文字按原顺序", buttons, visible)
            val free = ChatLogic.showsFreeInput(p)
            assertEquals("$name：画不画输入框", expect.getValue("free_input_box").jsonPrimitive.boolean, free)
            // 与 ChatCards.PresentationCard 的 option 分支同一条判据：没有可点的选项、也不收自由输入，整张卡就不画
            val drawn = visible.isNotEmpty() || free
            assertEquals("$name：整张卡画不画", expect.getValue("card").jsonPrimitive.boolean, drawn)
        }
    }
}
