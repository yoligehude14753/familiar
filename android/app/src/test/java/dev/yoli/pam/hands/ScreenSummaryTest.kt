package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.observe.ObsBox
import dev.yoli.pam.hands.observe.ObsNode
import dev.yoli.pam.hands.observe.ObserveRules
import dev.yoli.pam.hands.observe.ScreenPacing
import dev.yoli.pam.hands.observe.ScreenPlan
import dev.yoli.pam.hands.observe.ScreenSummary
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ScreenSummaryTest {
    private val tree = ObsNode("android.widget.FrameLayout", children = listOf(
        ObsNode("android.widget.ImageButton", desc = "返回", clickable = true),
        ObsNode("android.widget.LinearLayout", children = listOf(
            ObsNode("android.widget.TextView", text = "文件传输助手"),
        )),
        ObsNode("androidx.recyclerview.widget.RecyclerView", scrollable = true, children = listOf(
            ObsNode("android.widget.LinearLayout", children = listOf(ObsNode("android.widget.TextView", text = "明天 9 点开会"))),
        )),
        ObsNode("android.widget.EditText", hint = "输入消息", text = "草稿", editable = true),
        ObsNode("android.widget.EditText", hint = "支付密码", text = "123456", editable = true, secret = true),
        ObsNode("android.widget.CheckBox", text = "记住我", checked = true, enabled = false),
    ))

    @Test fun sparseNumbersIndentAndRedaction() {
        val r = ScreenSummary.render(ScreenSummary.header("微信", "com.tencent.mm", "文件传输助手"), listOf(tree))
        assertEquals(
            """
            [screen] 微信 · com.tencent.mm · 文件传输助手
            2 button "返回"
            4 text "文件传输助手"
            5 list
              7 text "明天 9 点开会"
            8 edit "输入消息" = "草稿"
            9 edit "支付密码" = "[redacted]"
            10 check "记住我" (checked,disabled)
            """.trimIndent(),
            r.text,
        )
        assertEquals(10, r.nodes)
        assertEquals(1, r.redacted)
        assertFalse(r.text.contains("123456"))
    }

    @Test fun truncatesWithFooter() {
        val many = ObsNode("android.widget.ListView", children = (1..400).map { ObsNode("android.widget.TextView", text = "第 $it 条消息内容") })
        val r = ScreenSummary.render("[screen] x", listOf(many), maxChars = 500)
        assertTrue(r.text.length <= 500)
        assertTrue(r.text.lines().last().startsWith("…还有 "))
    }

    @Test fun headerSkipsBlanksAndDuplicates() {
        assertEquals("[screen] com.x", ScreenSummary.header(null, "com.x", " "))
    }
}

class ObserveRulesTest {
    @Test fun blocklist() {
        val own = "dev.yoli.pam"
        assertTrue(ObserveRules.blocked("com.x8bit.bitwarden", null, own))
        assertTrue(ObserveRules.blocked("cmb.pb", null, own))
        assertTrue(ObserveRules.blocked("com.example.mybank", null, own))
        assertTrue(ObserveRules.blocked("com.eg.android.AlipayGphone", "com.alipay.android.msp.ui.views.MspContainerActivity", own))
        assertTrue(ObserveRules.blocked(own, null, own))
        assertTrue(ObserveRules.blocked("com.android.systemui", null, own))
        assertFalse(ObserveRules.blocked("com.tencent.mm", "com.tencent.mm.ui.LauncherUI", own))
        ObserveRules.markSecure("com.secure.app")
        assertTrue(ObserveRules.blocked("com.secure.app", null, own))
    }

    @Test fun pacingStretchesSlowAppsOnly() {
        var t = 0L
        val p = ScreenPacing { t }
        val plan = ScreenPlan(slowReadMs = 150, slowGapFactor = 20.0, maxGapMs = 60_000)
        p.record("fast", 40)
        assertEquals(0L, p.waitFor("fast", plan))
        p.record("slow", 600) // 600 ms × 20 = 12 s
        assertEquals(12_000L, p.waitFor("slow", plan))
        t = 5_000; assertEquals(7_000L, p.waitFor("slow", plan))
        t = 20_000; assertEquals(0L, p.waitFor("slow", plan))
        p.record("slow", 30_000) // 均值上去了，间隔封顶
        t = 20_000; assertEquals(60_000L, p.waitFor("slow", plan))
        assertEquals(0L, p.waitFor(null, plan))
    }

    @Test fun planParsesWithDefaults() {
        assertEquals(ScreenPlan(), ScreenPlan.of(null))
        val o = kotlinx.serialization.json.Json.parseToJsonElement("""{"debounce_ms":1000,"slow_gap_factor":5,"ocr":false,"max_gap_ms":1}""").jsonObject
        val p = ScreenPlan.of(o)
        assertEquals(1000L, p.debounceMs); assertEquals(5.0, p.slowGapFactor, 0.0); assertFalse(p.ocr); assertEquals(1_000L, p.maxGapMs)
        assertEquals(ScreenPlan().maxWaitMs, p.maxWaitMs)
    }

    @Test fun textCharsSkipsSecretAndShapeSeesMoves() {
        val a = ObsNode("FrameLayout", box = ObsBox(0, 0, 100, 100), children = listOf(
            ObsNode("TextView", text = "你好", box = ObsBox(0, 0, 50, 10)), ObsNode("EditText", text = "123456", secret = true, box = ObsBox(0, 20, 50, 30))))
        assertEquals(2, ScreenSummary.textChars(a))
        val moved = a.copy(children = listOf(a.children[0].copy(box = ObsBox(0, 5, 50, 15)), a.children[1]))
        assertTrue(ScreenSummary.shape(a) != ScreenSummary.shape(moved))
        assertEquals(ScreenSummary.shape(a), ScreenSummary.shape(a.copy()))
    }
}

class MikaActionTest {
    @Test fun parsesFencedAndAliases() {
        assertEquals(MikaAction.Tap("@e3", null, null, "搜索"), MikaAction.parse("好的\n```json\n{\"action\":\"tap\",\"ref\":\"e3\",\"label\":\"搜索\"}\n```"))
        assertEquals(MikaAction.Tap(null, 10, 999, ""), MikaAction.parse("""{"action":"click","x":10,"y":999}"""))
        assertEquals(MikaAction.Type(null, "  测试 ", true), MikaAction.parse("""{"action":"type","text":"  测试 ","enter":true}"""))
        assertEquals(MikaAction.Scroll("down", null), MikaAction.parse("""{"action":"scroll"}"""))
        assertEquals(MikaAction.OpenApp("微信"), MikaAction.parse("""{"thought":"{先开微信}","action":"open_app","app":"微信"}"""))
        assertEquals(MikaAction.Wait(5_000), MikaAction.parse("""{"action":"wait","seconds":30}"""))
        assertEquals(MikaAction.Done("好了"), MikaAction.parse("""{"action":"done","answer":"好了"}"""))
    }

    @Test fun rejectsInvalid() {
        assertNull(MikaAction.parse("点一下搜索"))
        assertNull(MikaAction.parse("""{"action":"tap"}"""))
        assertNull(MikaAction.parse("""{"action":"tap","x":1200,"y":3}"""))
        assertNull(MikaAction.parse("""{"action":"scroll","direction":"sideways"}"""))
        assertNull(MikaAction.parse("""{"action":"teleport"}"""))
    }
}
