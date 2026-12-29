// 普通动作的统一落定、显式 Wait，以及保留的截图路由。
// 全用假帧和假时钟，不碰真时间。
package dev.yoli.pam.hands.vision

import dev.yoli.pam.hands.NO_CONSTRAINTS
import dev.yoli.pam.hands.NO_SESSION
import dev.yoli.pam.hands.Settle
import dev.yoli.pam.hands.PhoneApproval
import dev.yoli.pam.hands.PhoneCoreLink
import dev.yoli.pam.hands.PhoneEngines
import dev.yoli.pam.hands.PhoneTaskRequest
import dev.yoli.pam.hands.StopSignal
import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** 有内容的一屏（各格亮度不一样）；[k] 不同就是另一屏 */
private fun page(k: Int) = IntArray(18 * 32) { (it * 37 + k * 101) % 200 + 20 }
/** 标题栏有字、内容区一片白：加载中的内嵌网页 */
private fun loadingPage() = IntArray(18 * 32) { if (it < 18 * 5) (it * 37) % 200 else 245 }

private class Clock { var t = 0L; val now = { t }; val pause: suspend (Long) -> Unit = { t += it } }

private fun frames(vararg gs: IntArray?): suspend () -> IntArray? {
    val q = ArrayDeque(gs.toList())
    var last: IntArray? = null
    return { if (q.isEmpty()) last else q.removeFirst().also { last = it } }
}

class SettleTest {
    @Test fun plainBodyIsLoading() {
        assertTrue(ScreenDiff.plain(loadingPage()))
        assertFalse(ScreenDiff.plain(page(1)))
    }

    @Test fun returnsOnceTheNewPageHoldsStill() = runBlocking {
        val c = Clock()
        val o = Settle.await(null, page(1), frames(page(2), page(2)), c.now, c.pause)
        assertTrue(o.by == "pixel" && o.changed && !o.loading)
        assertEquals(Settle.POLL_MS, o.ms)
    }

    @Test fun unchangedScreenWaitsTheQuietMinimumOnly() = runBlocking {
        val c = Clock()
        val o = Settle.await(null, page(1), frames(page(1)), c.now, c.pause)
        assertFalse(o.changed)
        assertTrue(o.ms >= Settle.QUIET_MS && o.ms < Settle.QUIET_MS + Settle.POLL_MS)
    }

    @Test fun blankAfterActionWaitsForContent() = runBlocking {
        val c = Clock()
        val o = Settle.await(null, page(1), frames(loadingPage(), loadingPage(), loadingPage(), loadingPage(), page(3), page(3)), c.now, c.pause)
        assertFalse(o.loading)
        assertTrue(o.changed)
        assertEquals(5 * Settle.POLL_MS, o.ms)

        val k = Clock()
        val stuck = Settle.await(null, page(1), frames(loadingPage()), k.now, k.pause)
        assertTrue(stuck.loading)
        assertTrue(stuck.ms >= Settle.LOAD_CAP_MS)
    }

    @Test fun treeWinsBeforeTheNextPixelSample() = runBlocking {
        val c = Clock()
        val o = Settle.await(Settle.Tree({ c.t }, { true }), page(1),
            { page((c.t / 100).toInt()) }, c.now, c.pause)
        assertEquals("tree", o.by)
        assertTrue(o.ms in 400L..550L)
    }

    @Test fun pixelWinsWhileTheTreeKeepsItsOldHash() = runBlocking {
        val c = Clock()
        val o = Settle.await(Settle.Tree({ c.t }, { false }), page(1), frames(page(2)), c.now, c.pause)
        assertEquals("pixel", o.by)
        assertEquals(350L, o.ms)
    }

    @Test fun neitherSignalArrivesBeforeTheSingleCap() = runBlocking {
        val c = Clock()
        var n = 0
        val o = Settle.await(Settle.Tree({ c.t }, { false }), page(1), { page(++n) }, c.now, c.pause)
        assertEquals("cap", o.by)
        assertEquals(2500L, o.ms)
    }

    @Test fun thresholdsComeFromCoreWithSaneFallback() = runBlocking {
        assertEquals(Settle.Config(), Settle.Config.parse(null))
        val c = Settle.Config.parse(dev.yoli.pam.proto.jsonOf("poll_ms" to 500, "load_cap_ms" to 999_999, "quiet_ms" to "x"))
        assertEquals(500L, c.pollMs)
        assertEquals(Settle.LOAD_CAP_MS, c.loadCapMs)
        assertEquals(Settle.QUIET_MS, c.quietMs)
        val k = Clock()
        val o = Settle.await(null, page(1), frames(page(2), page(2)), k.now, k.pause, cfg = c)
        assertEquals(500L, o.ms)
    }

    @Test fun noSignalsMeansNoExtraWait() = runBlocking {
        val c = Clock()
        val o = Settle.await(null, page(1), { null }, c.now, c.pause)
        assertNull(o.grid)
        assertEquals(0L, c.t)
    }

    @Test fun modelWaitIsNotSentToThePortAndReportsWhatChanged() = runBlocking {
        val c = Clock()
        val shotA = Shot("ZmFrZQ==", 720, 1600, 1080, 2400, page(1))
        val shotB = Shot("ZmFrZQ==", 720, 1600, 1080, 2400, page(4))
        val peeks = frames(page(1), page(1), page(4), page(4))
        val port = object : VisionPort {
            val acts = mutableListOf<MikaAction>()
            var n = 0
            override suspend fun capture() = if (n++ == 0) shotA else shotB
            override suspend fun peek() = peeks()
            override suspend fun observe() = ScreenSnapshot("s", "com.example.web", emptyList(), 1080, 2400)
            override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { acts += a; return ActResult(true, false) }
        }
        val asks = mutableListOf<VisionAsk>()
        val replies = ArrayDeque(listOf("""{"countdown":null,"action":"wait","ms":500}""", """{"countdown":null,"action":"done","answer":"好了"}"""))
        val brain = object : VisionBrain {
            override suspend fun step(req: PhoneTaskRequest, ask: VisionAsk): VisionReply { asks += ask; return VisionReply(replies.removeFirst()) }
        }
        val req = PhoneTaskRequest(goal = "看一下页面", runId = "prun_w", maxSteps = 5, constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)
        val res = VisionLoop(port, brain, { _, _, _, _, _, _ -> PhoneApproval(true, "") }, now = c.now, pause = c.pause).run(req, StopSignal())
        assertEquals("done", res.outcome)
        assertTrue(port.acts.isEmpty())
        assertTrue(asks[1].history.single().contains("界面变了"))
        assertEquals(500L, c.t)
    }
}

class ShotFirstTest {
    @get:org.junit.Rule val strings = dev.yoli.pam.hands.PhoneTextRule()
    private class Port(private val s: ScreenSnapshot) : MikaPort {
        override suspend fun observe() = s
        override suspend fun act(a: MikaAction, s: ScreenSnapshot) = ActResult(true, true)
    }

    private class Link : PhoneCoreLink {
        var calls = 0
        override suspend fun model(system: String, messages: List<Pair<String, String>>): String { calls++; return """{"countdown":null,"action":"wait","ms":500}""" }
        override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
        override suspend fun progress(step: Int, text: String) {}
    }

    private val web = ScreenSnapshot("s", "com.example.tickets", listOf(UiElement("@e1", "View", "", 500, 500, listOf(0, 0, 1080, 2400), null, false, false, false)), 1080, 2400)
    private val req = PhoneTaskRequest(goal = "查一下车次", runId = "prun_s", maxSteps = 10, constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)

    @Test fun appThatNeededScreenshotsGoesStraightThereNextTime() = runBlocking {
        val shots = ShotFirst()
        val first = Link()
        val r1 = MikaLoop(Port(web), first, canLook = true, sleep = {}, shots = shots).run(req, StopSignal())
        assertEquals(PhoneEngines.FALLBACK, r1.outcome)
        assertTrue(first.calls > 0)
        assertTrue(shots.known("com.example.tickets"))

        val again = Link()
        val r2 = MikaLoop(Port(web), again, canLook = true, sleep = {}, shots = shots).run(req, StopSignal())
        assertEquals(PhoneEngines.FALLBACK, r2.outcome)
        assertEquals(0, again.calls)
        assertEquals("这个页面需要通过截图读取。", r2.message)
    }

    @Test fun memoryExpiresAndIgnoresBlankPackages() {
        val s = ShotFirst()
        s.mark("a", now = 0)
        assertTrue(s.known("a", now = ShotFirst.TTL_MS))
        assertFalse(s.known("a", now = ShotFirst.TTL_MS + 1))
        s.mark(null); s.mark("")
        assertFalse(s.known(null))
    }
}
