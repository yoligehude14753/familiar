package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// 手机任务在原来那一页等用户（Mika RunInbox 落到手机：ask_user 带选项、hand_to_user 交还、做完待续），以及同时几件、让路、接回（PhoneTaskRunner）。

private fun snap(hash: Long) = ScreenSnapshot("s$hash", "com.sankuai.meituan",
    listOf(UiElement("@e1", "Button", "去结算", 500, 500, listOf(230, 230, 270, 270), null, true, false, false)), 1000, 2000, hash = hash)

private class Port : MikaPort {
    val acts = mutableListOf<MikaAction>()
    var handed = 0
    var takenBack = 0
    private var i = 0L
    override suspend fun observe() = snap(i)
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { acts += a; i++; return ActResult(true, true) }
    override suspend fun handToUser(): Boolean { handed++; return true }
    override suspend fun takeBack() { takenBack++ }
}

/** 假 Core：模型按顺序回；phone.task.ask 按顺序答（不给 = 不认 phone.task.ask 的旧 Core）。 */
private class Link(replies: List<String>, answers: List<PhoneAsk>? = null) : PhoneCoreLink {
    private val queue = ArrayDeque(replies)
    private val asks = answers?.let { ArrayDeque(it) }
    val prompts = mutableListOf<List<Pair<String, String>>>()
    val asked = mutableListOf<Triple<AskKind, String, List<String>>>()
    val foreground = mutableListOf<Boolean>()
    override suspend fun model(system: String, messages: List<Pair<String, String>>): String {
        prompts += messages
        return queue.removeFirstOrNull() ?: """{"countdown":null,"action":"infeasible","reason":"没词了"}"""
    }
    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
    override suspend fun progress(step: Int, text: String) {}
    override suspend fun ask(kind: AskKind, question: String, options: List<String>, foreground: Boolean): PhoneAsk {
        val q = asks ?: return PhoneAsk.Unsupported
        asked += Triple(kind, question, options)
        this.foreground += foreground
        return q.removeFirstOrNull() ?: PhoneAsk.Close
    }
}

private fun req() = PhoneTaskRequest(goal = "美团买一桶水，停在确认订单页", runId = "prun_1", appHint = "美团", constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)

class PhoneAskTest {
    @Test fun askUserOptionsAreParsedTwoToFive() {
        val a = MikaAction.parse("""{"countdown":null,"action":"ask_user","question":"要哪个？","options":["18.9L 桶装","5L × 4","18.9L 桶装"," "]}""") as MikaAction.AskUser
        assertEquals(listOf("18.9L 桶装", "5L × 4"), a.options)
        val one = MikaAction.parse("""{"countdown":null,"action":"ask_user","question":"送到哪？","options":["家"]}""") as MikaAction.AskUser
        assertEquals(emptyList<String>(), one.options) // 少于 2 个当自由回答
        val many = MikaAction.parse("""{"countdown":null,"action":"ask_user","question":"哪家？","options":["a","b","c","d","e","f","g"]}""") as MikaAction.AskUser
        assertEquals(5, many.options.size)
    }

    @Test fun askUserWaitsOnThePageAndTheAnswerComesBackAsFeedback() = runBlocking {
        val link = Link(listOf(
            """{"countdown":null,"action":"ask_user","question":"要哪个规格？","options":["18.9L","5L"]}""",
            """{"countdown":null,"action":"tap","ref":"@e1","label":"去结算"}""",
            """{"countdown":null,"action":"done","answer":"停在确认订单页"}""",
        ), listOf(PhoneAsk.Reply("18.9L")))
        val port = Port()
        val r = MikaLoop(port, link).run(req(), StopSignal())
        assertEquals("done", r.outcome)
        assertEquals(Triple(AskKind.ASK, "要哪个规格？", listOf("18.9L", "5L")), link.asked[0])
        assertTrue(link.prompts[1].last().second.contains("用户回答：「18.9L」"))
        assertEquals(1, port.acts.size) // 没从头来：接着点了「去结算」
        assertEquals(AskKind.DONE, link.asked[1].first) // 做完了也挂着等下一句，闲置收尾（Close）才结束
    }

    @Test fun doneWaitsForTheNextStepAndContinuesOnTheSamePage() = runBlocking {
        val link = Link(listOf(
            """{"countdown":null,"action":"done","answer":"合计 ¥18"}""",
            """{"countdown":null,"action":"tap","ref":"@e1","label":"去结算"}""",
            """{"countdown":null,"action":"done","answer":"备注已填"}""",
        ), listOf(PhoneAsk.Reply("备注写放门口"), PhoneAsk.Close))
        val r = MikaLoop(Port(), link).run(req(), StopSignal())
        assertEquals("done", r.outcome)
        assertEquals("备注已填", r.answer)
        assertEquals(listOf(AskKind.DONE to "合计 ¥18", AskKind.DONE to "备注已填"), link.asked.map { it.first to it.second })
        assertTrue(link.prompts[1].last().second.contains("用户接着说：「备注写放门口」"))
    }

    @Test fun handToUserMovesThePageAndTakesItBackAfterOk() = runBlocking {
        val link = Link(listOf(
            """{"countdown":null,"action":"hand_to_user","reason":"要输短信验证码"}""",
            """{"countdown":null,"action":"done","answer":"登录好了"}""",
        ), listOf(PhoneAsk.Reply("", handedBack = true), PhoneAsk.Close))
        val port = Port()
        val r = MikaLoop(port, link).run(req(), StopSignal())
        assertEquals("done", r.outcome)
        assertEquals(1, port.handed)
        assertEquals(1, port.takenBack)
        assertEquals(AskKind.HANDOVER, link.asked[0].first)
        assertTrue(link.foreground[0])
        assertTrue(link.prompts[1].last().second.contains("做好了"))
    }

    @Test fun oldCoreEndsAsBefore() = runBlocking {
        val ask = MikaLoop(Port(), Link(listOf("""{"countdown":null,"action":"ask_user","question":"要哪个？","options":["a","b"]}"""))).run(req(), StopSignal())
        assertEquals("needs_user", ask.outcome)
        assertEquals("要哪个？", ask.question)
        val done = MikaLoop(Port(), Link(listOf("""{"countdown":null,"action":"done","answer":"好了"}"""))).run(req(), StopSignal())
        assertEquals("done", done.outcome)
        val hand = MikaLoop(Port(), Link(listOf("""{"countdown":null,"action":"hand_to_user","reason":"验证码"}"""))).run(req(), StopSignal())
        assertTrue(hand.outcome == "needs_user" && hand.handover)
    }

    @Test fun noAnswerInTimeEndsWithTheQuestion() = runBlocking {
        val r = MikaLoop(Port(), Link(listOf("""{"countdown":null,"action":"ask_user","question":"要哪个？"}"""), listOf(PhoneAsk.Timeout))).run(req(), StopSignal())
        assertEquals("needs_user", r.outcome)
        assertEquals("要哪个？", r.question)
    }

    @Test fun stopWhileWaitingForTheUserEndsNow() = runBlocking {
        val stop = StopSignal()
        val asked = CompletableDeferred<Unit>()
        val inner = object : PhoneCoreLink {
            override suspend fun model(system: String, messages: List<Pair<String, String>>) = """{"countdown":null,"action":"ask_user","question":"要哪个？"}"""
            override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
            override suspend fun progress(step: Int, text: String) {}
            override suspend fun ask(kind: AskKind, question: String, options: List<String>, foreground: Boolean): PhoneAsk {
                asked.complete(Unit)
                delay(60_000)
                return PhoneAsk.Close
            }
        }
        val run = async { MikaLoop(Port(), StoppableLink(inner, stop)).run(req(), stop) }
        withTimeout(2_000) { asked.await() }
        stop.request("用户按了停止")
        assertEquals("stopped", withTimeout(2_000) { run.await() }.outcome)
    }

    @Test fun pausedLinkHoldsUntilResumedAndStopStillGetsThrough() = runBlocking {
        val stop = StopSignal()
        val gate = PauseGate()
        val link = StoppableLink(Link(listOf("ok")), stop, gate)
        gate.pause()
        val call = async { link.model("s", listOf("user" to "屏幕")) }
        delay(100)
        assertFalse(call.isCompleted)
        gate.resume()
        assertEquals("ok", withTimeout(2_000) { call.await() })

        gate.pause()
        val held = async { runCatching { link.model("s", listOf("user" to "屏幕")) } }
        delay(50)
        stop.request("停")
        assertTrue(withTimeout(2_000) { held.await() }.isFailure) // 让路中也停得掉
    }

    @Test fun runnerHoldsSeveralBackgroundRunsButOnlyOneOnTheMainScreen() = runBlocking {
        val a = PhoneTaskRunner.Current("prun_a", PhoneEngines.MIKA, 0, StopSignal())
        val b = PhoneTaskRunner.Current("prun_b", PhoneEngines.MIKA, 1, StopSignal())
        val c = PhoneTaskRunner.Current("prun_c", PhoneEngines.MIKA, 2, StopSignal()).apply { foreground = true }
        try {
            assertTrue(PhoneTaskRunner.claim(a))
            assertTrue(PhoneTaskRunner.claim(b)) // 两件各占一块后台屏
            assertFalse(PhoneTaskRunner.claim(c)) // 主屏上的不和别的同时
            assertFalse(PhoneTaskRunner.toForeground(b)) // 第二块屏没建出来：不能改去主屏
            assertTrue(PhoneTaskRunner.secondDisplayFailed)
            assertTrue(PhoneTaskRunner.pause("prun_a") && a.gate.paused)
            assertTrue(PhoneTaskRunner.resume("prun_a") && !a.gate.paused)
            assertTrue(PhoneTaskRunner.cancel("prun_b", "停"))
            assertNull(a.stop.requested)
        } finally {
            PhoneTaskRunner.release(a)
            PhoneTaskRunner.release(b)
            PhoneTaskRunner.secondDisplayFailed = false
        }
    }

    @Test fun attachWaitsForTheResultOrReturnsTheKeptOne() = runBlocking {
        val a = PhoneTaskRunner.Current("prun_att", PhoneEngines.MIKA, 0, StopSignal())
        assertTrue(PhoneTaskRunner.claim(a))
        val waiting = async { PhoneTaskRunner.attach("prun_att") }
        delay(50)
        val out = kotlinx.serialization.json.JsonObject(mapOf("outcome" to kotlinx.serialization.json.JsonPrimitive("done")))
        assertFalse(waiting.isCompleted)
        assertTrue(runCatching { PhoneTaskRunner.finished(a, out) }.isFailure)
        assertFalse(waiting.isCompleted)
        PhoneTaskRunner.release(a)
        PhoneTaskRunner.finished(a, out)
        assertEquals(out, withTimeout(2_000) { waiting.await() })
        assertEquals(out, PhoneTaskRunner.attach("prun_att")) // 做完之后来取（Core 重启晚了一点）
        assertNull(PhoneTaskRunner.attach("prun_none"))
    }

    // 同一个 run_id 被重发：第二次不能占，登记表里还是原来那件，喊停 / 暂停仍作用在它身上
    @Test fun sameRunIdCannotBeClaimedTwice() {
        val old = PhoneTaskRunner.Current("prun_dup", PhoneEngines.MIKA, 0, StopSignal())
        val again = PhoneTaskRunner.Current("prun_dup", PhoneEngines.MIKA, 5, StopSignal())
        try {
            assertTrue(PhoneTaskRunner.claim(old))
            assertFalse(PhoneTaskRunner.claim(again))
            assertTrue(PhoneTaskRunner.get("prun_dup") === old)
            assertTrue(PhoneTaskRunner.cancel("prun_dup", "停"))
            assertEquals("停", old.stop.requested)
            assertNull(again.stop.requested)
        } finally {
            PhoneTaskRunner.release(old)
        }
    }

    @Test fun differentRunIdsAndReclaimAfterReleaseStillWork() {
        val a = PhoneTaskRunner.Current("prun_x1", PhoneEngines.MIKA, 0, StopSignal())
        val b = PhoneTaskRunner.Current("prun_x2", PhoneEngines.MIKA, 1, StopSignal())
        val a2 = PhoneTaskRunner.Current("prun_x1", PhoneEngines.MIKA, 2, StopSignal())
        try {
            assertTrue(PhoneTaskRunner.claim(a))
            assertTrue(PhoneTaskRunner.claim(b))
            PhoneTaskRunner.release(a)
            assertTrue("做完释放之后同一个 id 可以再占（续做 / 重试）", PhoneTaskRunner.claim(a2))
        } finally {
            PhoneTaskRunner.release(a); PhoneTaskRunner.release(b); PhoneTaskRunner.release(a2)
        }
    }
}
