package dev.yoli.pam

import dev.yoli.pam.ui.Approval
import dev.yoli.pam.ui.PayCardView
import dev.yoli.pam.ui.Txt
import dev.yoli.pam.ui.approvalCardOf
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.Locale
import javax.xml.parsers.DocumentBuilderFactory

/** 付款卡跨端契约（MEITUAN-RUN-1824 第 6 条）：同一组 card JSON（proto/fixtures/approval_cards/cards.json），Android 渲染出的卡名、顶上提示、逐行（标签 / 值 / 提醒色 / 小字）、
 *  逐样商品、批后状态和样例里的 expect 一样；web 的 payCard.test.ts 断言同一份 expect，所以两端一致。
 *  单测里读不到资源值：按 R.string 的名字去 src/main/res/values 里取中文原文（cn 渠道就是这些字）。 */
class PayCardContractTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "proto/fixtures/approval_cards/cards.json").exists() }
    private val fixture = Json.parseToJsonElement(File(root, "proto/fixtures/approval_cards/cards.json").readText()).jsonObject

    private val strings: Map<String, String> by lazy {
        val out = mutableMapOf<String, String>()
        File(root, "android/app/src/main/res/values").listFiles { f -> f.name.endsWith(".xml") }!!.forEach { f ->
            val doc = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(f)
            val nodes = doc.getElementsByTagName("string")
            for (i in 0 until nodes.length) {
                val n = nodes.item(i)
                out[n.attributes.getNamedItem("name").nodeValue] = n.textContent.replace("\\'", "'").replace("\\\"", "\"")
            }
        }
        out
    }
    private val names: Map<Int, String> by lazy { R.string::class.java.fields.associate { it.getInt(null) to it.name } }

    private fun text(t: Txt): String = t.raw ?: String.format(Locale.ROOT, strings.getValue(names.getValue(t.res!!)), *t.args.toTypedArray())

    private fun approval(o: JsonObject): Approval {
        val s = { k: String -> (o[k] as? kotlinx.serialization.json.JsonPrimitive)?.takeIf { it.isString }?.content }
        return Approval(s("approval_id")!!, approvalCardOf(o["card"]!!.jsonObject), s("status") ?: "pending", s("decision"), false, "chat", "", null, null, 0L)
    }

    @Test fun fixtureHasTheCasesBothClientsCheck() {
        val names = fixture["cases"]!!.jsonArray.map { it.jsonObject["name"]!!.jsonPrimitive.content }
        assertTrue(names.size >= 6)
        assertTrue(names.containsAll(listOf("web_checkout", "order_four_items_lines", "legacy_amount_missing")))
    }

    @Test fun androidRendersWhatTheContractSays() {
        for (c in fixture["cases"]!!.jsonArray.map { it.jsonObject }) {
            val name = c["name"]!!.jsonPrimitive.content
            val exp = c["expect"]!!.jsonObject
            val m = PayCardView.of(approval(c["approval"]!!.jsonObject), "mili")
            assertEquals(name, exp["title"]!!.jsonPrimitive.content, "${text(m.cat)} · ${text(m.head)}")
            // 商户页已有核对入口，商品不全时只在商品行提示一次。
            val card = c["approval"]!!.jsonObject["card"]!!.jsonObject
            val notice = if (card["review_on"]?.jsonPrimitive?.content == "phone" &&
                card["items_partial"]?.jsonPrimitive?.content != "true") exp["notice"]!!.jsonPrimitive.content else null
            assertEquals(name, notice, m.notice?.let(::text))
            val want = exp["rows"]!!.jsonArray.map { r ->
                val o = r.jsonObject
                listOf(o["key"]!!.jsonPrimitive.content, o["label"]!!.jsonPrimitive.content, o["value"]!!.jsonPrimitive.content,
                    (o["tone"]?.jsonPrimitive?.content == "warn").toString(), o["note"]?.jsonPrimitive?.content.orEmpty())
            }
            val got = m.rows.map { listOf(it.key, text(it.label), it.value, it.warn.toString(), it.note.orEmpty()) }
            assertEquals(name, want, got)
            assertEquals(name, exp["lines"]!!.jsonArray.map { it.jsonPrimitive.content }, m.lines)
            assertEquals(name, exp["status"]!!.jsonPrimitive.content, m.status?.let(::text).orEmpty())
        }
    }

    @Test fun globalHasEnglishForEveryNewRowLabel() {
        val en = File(root, "android/app/src/global/res/values/strings_pay_rows.xml").readText()
        val zh = File(root, "android/app/src/main/res/values/strings_pay_rows.xml").readText()
        val ids = Regex("name=\"(\\w+)\"").findAll(zh).map { it.groupValues[1] }.toList()
        assertTrue(ids.size >= 8)
        ids.forEach { assertTrue(it, en.contains("name=\"$it\"")) }
    }
}
