package dev.yoli.pam

import dev.yoli.pam.ui.ProDont
import dev.yoli.pam.ui.ProDontRow
import dev.yoli.pam.ui.Txt
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.io.File
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import javax.xml.parsers.DocumentBuilderFactory

/** 「主动消息」设置页 T-205：和 web test/proactiveDont.test.ts 同一组断言——六个来源、你说过不要的事每行的灰字、撤回提示。
 *  单测里读不到资源值：按 R.string 的名字去 src/main/res/values 取中文原文（cn 渠道就是这些字）。 */
class ProactiveDontTest {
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
    private fun res(id: Int) = strings.getValue(names.getValue(id))

    private val zh = Locale.SIMPLIFIED_CHINESE
    private val zone = ZoneId.systemDefault()
    private val year = LocalDate.now(zone).year
    private fun ms(m: Int, d: Int, y: Int = year) = LocalDate.of(y, m, d).atTime(9, 0).atZone(zone).toInstant().toEpochMilli()
    private val now = ms(11, 12)
    private fun meta(r: ProDontRow) = ProDont.meta(r, zh, zone, now).let { (a, b) -> a.joinToString(" · ") { text(it) } to b?.let { text(it) } }

    @Test fun sixSourcesInOrderWithNames() {
        val j = Json.parseToJsonElement("""{"sources":[{"key":"message","enabled":true},{"key":"order","enabled":false},{"key":"file","enabled":true},
            {"key":"photo","enabled":true},{"key":"calendar","enabled":true},{"key":"outside","enabled":true},{"key":"weather","enabled":true}]}""").jsonObject
        val s = ProDont.sources(j)
        assertEquals(listOf("别人发来的消息", "订单", "新文件", "相册", "日程", "外部信息"), s.map { res(ProDont.SOURCES.getValue(it.key)) })
        assertEquals(false, s[1].enabled)
    }

    @Test fun oldCoreWithoutDontHidesSection() {
        assertNull(ProDont.rows(Json.parseToJsonElement("{}").jsonObject))
        assertEquals(emptyList<ProDontRow>(), ProDont.rows(Json.parseToJsonElement("""{"dont":[]}""").jsonObject))
        assertEquals("还没有。你在卡上点「不要」，或在聊天里说的，都会记在这里。", res(R.string.pnt_empty))
    }

    @Test fun kindRowWithoutExpiry() {
        val r = ProDont.rows(Json.parseToJsonElement("""{"dont":[{"id":"a","what":"快递催单","scope":"kind","said":"快递的事别管了","type":"said","at":${ms(11, 2)},"until":null}]}""").jsonObject)!![0]
        assertEquals("这一类 · 11月2日" to "「快递的事别管了」", meta(r))
    }

    @Test fun oneThingAndThumbsShowUntil() {
        val one = ProDontRow("b", "周末菜单", "one", "这个不用", "declined", ms(11, 8), ms(12, 8))
        assertEquals("只这一件 · 11月8日 · 到 12月8日" to "「这个不用」", meta(one))
        val thumbs = ProDontRow("c", "订单和快递", "kind", "👎", "thumbs", ms(11, 10), ms(11, 24))
        assertEquals("这一类 · 11月10日 · 到 11月24日" to "点了 👎", meta(thumbs))
        assertNull(meta(one.copy(said = "")).second)
    }

    @Test fun lastYearHasYear() {
        assertEquals("这一类 · ${year - 1}年12月30日", meta(ProDontRow("d", "旧事", "kind", "", "never", ms(12, 30, year - 1), null)).first)
    }

    @Test fun userTurnedOffOldCategoryIsListedAndMasterRowFollowsPrototype() {
        val s = dev.yoli.pam.ui.ProSettings.of(Json.parseToJsonElement("""{"enabled":true,"off_categories":[{"key":"goal","label":"目标进展"}]}""").jsonObject)
        assertEquals(listOf(dev.yoli.pam.ui.ProOffCat("goal", "目标进展")), s.offCats)
        assertEquals(emptyList<dev.yoli.pam.ui.ProOffCat>(), dev.yoli.pam.ui.ProSettings.of(Json.parseToJsonElement("""{"enabled":true}""").jsonObject).offCats)
        assertEquals("你关掉了这一类，不会主动发。", res(R.string.pnt_cat_off))
        assertEquals("允许主动消息" to "所有设备共用", res(R.string.pro_master) to res(R.string.pro_master_on))
    }

    @Test fun withdrawnToast() {
        assertEquals("已撤回「快递催单」，以后可以再提这类事。", text(ProDont.withdrawn(ProDontRow("a", "快递催单", "kind", "", "said", null, null))))
    }
}
