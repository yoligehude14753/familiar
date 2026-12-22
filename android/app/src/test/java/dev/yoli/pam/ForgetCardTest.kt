package dev.yoli.pam

import dev.yoli.pam.ui.BlockedTopic
import dev.yoli.pam.ui.ForgetCard
import dev.yoli.pam.ui.Txt
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import javax.xml.parsers.DocumentBuilderFactory

/** 「忘掉 X」预览卡和「不再记的话题」（T-097）：和 web test/forgetCard.test.ts 同一组断言——只列有的类、展开行（材料不露正文）、哪一屏、结果句、
 *  别的设备处理、话题行带日期。单测里读不到资源值：按 R.string 的名字去 src/main/res/values 取中文原文（cn 渠道就是这些字）。 */
class ForgetCardTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "android/app/src/main/res/values").exists() }
    private val strings: Map<String, String> by lazy {
        val out = mutableMapOf<String, String>()
        File(root, "android/app/src/main/res/values").listFiles { f -> f.name.endsWith(".xml") }!!.forEach { f ->
            val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(f).getElementsByTagName("string")
            for (i in 0 until nodes.length) nodes.item(i).let { out[it.attributes.getNamedItem("name").nodeValue] = it.textContent.replace("\\'", "'").replace("\\\"", "\"") }
        }
        out
    }
    private val names: Map<Int, String> by lazy { R.string::class.java.fields.associate { it.getInt(null) to it.name } }
    private fun text(t: Txt): String = t.raw ?: String.format(Locale.ROOT, strings.getValue(names.getValue(t.res!!)), *t.args.toTypedArray())

    private val zh = Locale.SIMPLIFIED_CHINESE
    private val zone = ZoneId.systemDefault()
    private fun ms(m: Int, d: Int) = LocalDate.of(LocalDate.now(zone).year, m, d).atTime(10, 0).atZone(zone).toInstant().toEpochMilli()
    private fun data(status: String = "pending", exp: Long = System.currentTimeMillis() + 60_000, cats: String = CATS) = ForgetCard.parse(Json.parseToJsonElement(
        """{"plan_id":"p1","topic":"换工作","status":"$status","categories":$cats,"followups":true,"block":true,"expires_at":$exp}""").jsonObject)!!
    private val CATS = """[{"key":"memory","count":3,"items":[{"text":"他在准备换工作","sensitive":false}]},
        {"key":"chat","count":5,"items":[{"text":"帮我想想换工作的事","sensitive":false,"at":${ms(11, 3)}}]},
        {"key":"material","count":12,"items":[{"text":"短信","at":${ms(11, 3)}}]},{"key":"x","count":0,"items":[]}]"""

    @Test fun summaryListsOnlyPresentKinds() {
        val d = data()
        assertEquals(3, d.cats.size)
        assertTrue(d.followups)
        assertEquals("记忆条目 3 条；聊天原话 5 条；读到的材料 12 份。", text(ForgetCard.summary(d.cats, ::text)))
        assertEquals("记忆条目 3 条。", text(ForgetCard.summary(d.cats.take(1), ::text)))
    }

    @Test fun expandedLines() {
        val d = data()
        assertEquals("他在准备换工作", ForgetCard.item("memory", d.cats[0].items[0], ::text, zh))
        assertEquals("「帮我想想换工作的事」 · 11月3日", ForgetCard.item("chat", d.cats[1].items[0], ::text, zh))
        assertEquals("短信 · 11月3日", ForgetCard.item("material", d.cats[2].items[0], ::text, zh))
    }

    @Test fun phases() {
        assertEquals("pending", ForgetCard.phase(data(), null))
        assertEquals("expired", ForgetCard.phase(data(exp = 1), null))
        assertEquals("not_found", ForgetCard.phase(data("not_found", cats = "[]"), null))
        assertEquals("forgotten", ForgetCard.phase(data(), Json.parseToJsonElement("""{"status":"forgotten"}""").jsonObject))
    }

    @Test fun resultAndStatusLines() {
        val d = data()
        assertEquals("已忘掉：记忆条目 3 条、聊天原话 5 条、读到的材料 12 份。", text(ForgetCard.forgotten(d.cats, ::text)))
        assertEquals("每日冷备最晚 11月26日 后不再保留。", text(ForgetCard.cold(ms(11, 26), zh)))
        assertEquals("以后也不再记关于「换工作」的。", text(ForgetCard.block("换工作", false)))
        assertEquals("已经忘掉，以后也不再记关于「换工作」的。", text(ForgetCard.block("换工作", true)))
        assertEquals("没找到和「装修」有关的内容。", text(ForgetCard.status("not_found", "装修")!!))
        assertEquals("已过期，要忘掉的话，请重新说一次。", text(ForgetCard.status("expired", "x")!!))
        assertEquals("没有忘", text(ForgetCard.status("cancelled", "x")!!))
        assertNull(ForgetCard.status("pending", "x"))
    }

    @Test fun handledElsewhereOnlyForOtherNodes() {
        val st = Json.parseToJsonElement("""{"status":"forgotten","node_id":"mac-1"}""").jsonObject
        assertTrue(ForgetCard.elsewhere(st, "android-2"))
        assertFalse(ForgetCard.elsewhere(st, "mac-1"))
        assertFalse(ForgetCard.elsewhere(Json.parseToJsonElement("""{"status":"forgotten"}""").jsonObject, "android-2"))
    }

    @Test fun blockedTopicLines() {
        val r = Json.parseToJsonElement("""{"terms":["换工作"],"topics":[{"label":"换工作","terms":["换工作"],"at":${ms(11, 12)}},{"label":"体检报告","terms":["体检报告"],"at":null}]}""").jsonObject
        val rows = ForgetCard.topics(r)
        assertEquals(listOf("换工作", "体检报告"), rows.map { it.label })
        assertEquals("换工作 · 11月12日说的", text(ForgetCard.topicLine(rows[0], zh)))
        assertEquals("体检报告", text(ForgetCard.topicLine(BlockedTopic("体检报告", null), zh)))
    }
}
