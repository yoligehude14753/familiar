// 测试意图：手机操作每步提速的几条行为：动作后等界面落定（Settle）、不看指纹的连点检测、发给模型的历史只追加（前缀缓存）、
// 每步进展带 App 名、trace 带分段计时。
package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.MikaTrace
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

private class Clock {
    var t = 0L
    var lastEvent = 0L
    suspend fun sleep(ms: Long) { t += ms }
}

private fun big(ref: String, n: Int) = UiElement(ref, "TextView", "商品".repeat(n), 500, 500, listOf(480, 480, 520, 520), null, false, false, false)

private class SpeedPort(private val pkg: String = "com.sankuai.meituan", private val wide: Int = 1) : MikaPort {
    private var i = 0L
    override suspend fun observe() = ScreenSnapshot("s$i", pkg, (1..wide).map { big("@e$it", 40) }, 1000, 2000, hash = i)
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { i++; return ActResult(true, true) }
    override fun appLabel(pkg: String) = if (pkg == "com.sankuai.meituan") "美团" else null
}

private class SpeedLink(private val replies: List<String>) : PhoneCoreLink {
    private var n = 0
    val prompts = mutableListOf<List<Pair<String, String>>>()
    val progress = mutableListOf<Triple<Int, String, String?>>()
    override suspend fun model(system: String, messages: List<Pair<String, String>>): String { prompts += messages; return replies[minOf(n++, replies.size - 1)] }
    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
    override suspend fun progress(step: Int, text: String) { progress += Triple(step, text, null) }
    override suspend fun progress(step: Int, text: String, app: String?) { progress += Triple(step, text, app) }
    override val lastTiming: Map<String, Long> get() = mapOf("model_ms" to 900L, "ttft_ms" to 300L)
}

private fun req() = PhoneTaskRequest(goal = "看美团订单", runId = "prun_s", appHint = "美团", constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)

class PhoneSpeedTest {
    @get:org.junit.Rule val strings = PhoneTextRule()

    @Test fun settleReturnsOnceEventsGoQuietAndTreeChanged() = runBlocking {
        val c = Clock()
        var walks = 0
        // 动作后 300 ms 内一直有事件，之后安静：最后一个事件后 QUIET_MS 判变了
        val changed = Settle.await(Settle.Tree({ c.t - c.lastEvent }, { walks++; true }), null, { null }, { c.t }, { c.sleep(it); if (c.t <= 300) c.lastEvent = c.t }).changed
        assertTrue(changed)
        assertTrue("应在最后一个事件后约 400 ms 返回，实际 ${c.t}", c.t in 650..900)
        assertTrue("事件没停时不走控件树", walks <= 2)
    }

    @Test fun settleDoesNotWaitForeverOnBusyPages() = runBlocking {
        val c = Clock()
        // 轮播图：事件一直不停，树也变了 → BUSY_MS 判变了，不等满上限
        val changed = Settle.await(Settle.Tree({ c.t - c.lastEvent }, { true }), null, { null }, { c.t }, { c.sleep(it); c.lastEvent = c.t }).changed
        assertTrue(changed)
        assertTrue(c.t in 1_000L..1_150L)
    }

    @Test fun settleGivesUpAtCapWhenNothingChanged() = runBlocking {
        val c = Clock()
        val changed = Settle.await(Settle.Tree({ c.t - c.lastEvent }, { false }), null, { null }, { c.t }, { c.sleep(it) }).changed
        assertFalse(changed)
        assertTrue(c.t in Settle.STABLE_CAP_MS..Settle.STABLE_CAP_MS + Settle.POLL_MS)
    }

    /** 11-11 美团：同一个坐标「订单」连点 12 次，轮播图让每次界面指纹都不同，旧的检测拦不住。 */
    @Test fun repeatedCoordinateTapIsStoppedEvenWhenScreenKeepsChanging() {
        val w = MikaLoopWatch()
        val tap = MikaAction.Tap(null, 625, 975, "订单")
        val v = (1..5).map { w.step(100L + it, tap) }
        assertEquals(listOf(MikaLoopWatch.Verdict.FINE, MikaLoopWatch.Verdict.FINE, MikaLoopWatch.Verdict.NOTE, MikaLoopWatch.Verdict.NOTE, MikaLoopWatch.Verdict.STOP), v)
        assertTrue(w.note.contains("连着 4 次"))
    }

    @Test fun repeatedLabelledTapOnlyNotesAndUnlabelledRefTapIsIgnored() {
        val w = MikaLoopWatch()
        val plus = MikaAction.Tap("@e7", null, null, "+")
        assertTrue((1..8).map { w.step(it.toLong(), plus) }.none { it == MikaLoopWatch.Verdict.STOP }) // 加数量本来就要连点
        val w2 = MikaLoopWatch()
        assertTrue((1..8).map { w2.step(it.toLong(), MikaAction.Tap("@e1", null, null, "")) }.all { it == MikaLoopWatch.Verdict.FINE })
    }

    @Test fun longScrollRunGetsANote() {
        val w = MikaLoopWatch()
        val v = (1..6).map { w.step(it.toLong(), MikaAction.Scroll("down", "@e11")) }
        assertEquals(MikaLoopWatch.Verdict.FINE, v[4])
        assertEquals(MikaLoopWatch.Verdict.NOTE, v[5])
        assertTrue(w.note.contains("滚了 6 屏"))
    }

    /** 每步发给模型的历史只往后追加（上一步发过的原样是这一步的前缀），超过 VIEW_BUDGET 才压一次。 */
    @Test fun historyIsAppendOnlyUntilBudget() = runBlocking {
        val replies = (1..9).map { """{"countdown":null,"action":"scroll","direction":"down","ref":"@e$it"}""" } + """{"countdown":null,"action":"done","answer":"好了"}"""
        val link = SpeedLink(replies)
        MikaLoop(SpeedPort(wide = 40), link).run(req(), StopSignal())
        var compactions = 0
        for (i in 1 until link.prompts.size) {
            val prev = link.prompts[i - 1]
            val cur = link.prompts[i]
            if (cur.size > prev.size && cur.subList(0, prev.size) == prev) continue
            compactions++
            assertTrue(cur.any { it.second.contains("（这一屏已省略）") })
        }
        assertTrue("一屏约 4000 字，10 步里该压过但不是每步都压，实际 $compactions 次", compactions in 1..3)
        assertTrue(link.prompts.all { p -> p.sumOf { it.second.length } <= MikaLoop.VIEW_BUDGET + 2_000 })
    }

    @Test fun progressCarriesAppNameAndTraceCarriesPhases() = runBlocking {
        val link = SpeedLink(listOf("""{"countdown":null,"action":"tap","ref":"@e1","label":"我的"}""", """{"countdown":null,"action":"done","answer":"好了"}"""))
        val phases = mutableListOf<Map<String, Any>>()
        val trace = object : MikaTrace {
            override fun step(step: Int, screenHash: Long, action: String, risk: String?, result: String, ms: Long) {}
            override fun timed(step: Int, screenHash: Long, action: String, risk: String?, result: String, ms: Long, t: Map<String, Any>) { phases += t }
        }
        MikaLoop(SpeedPort(), link, trace).run(req(), StopSignal())
        assertEquals(Triple(1, "点「我的」", "美团"), link.progress.single())
        val t = phases.single()
        assertEquals(0L, t["settle"])
        assertEquals("cap", t["settle_by"])
        assertEquals(900L, t["core_model_ms"])
        assertTrue(t.keys.containsAll(listOf("read", "model", "approve", "act", "chars")))
    }
}
