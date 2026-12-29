package dev.yoli.pam.hands.vision

import dev.yoli.pam.hands.NO_SESSION

import dev.yoli.pam.hands.PhoneApproval
import dev.yoli.pam.hands.PhoneCoreLink
import dev.yoli.pam.hands.PhoneEngines
import dev.yoli.pam.hands.PhoneTaskRequest
import dev.yoli.pam.hands.StopSignal
import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.MikaPrompt
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiWindowTree
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private const val PDD = "com.xunmeng.pinduoduo"

private fun grid(v: Int) = IntArray(18 * 32) { v }
private fun shot(v: Int, w: Int = 1080, h: Int = 2400) = Shot("ZmFrZQ==", 720, 1600, w, h, grid(v))
private fun el(name: String, x: Int = 500, y: Int = 500) = UiElement("@e1", "TextView", name, x, y, listOf(x - 20, y - 20, x + 20, y + 20), null, false, false, false)
private fun snap(pkg: String? = PDD, vararg els: UiElement, w: Int = 1080, h: Int = 2400) = ScreenSnapshot("s", pkg, els.toList(), w, h)
private fun req(max: Int = 0) = PhoneTaskRequest(goal = "打开拼多多看待收货里每一单的状态，只读", runId = "prun_v", appHint = "拼多多", constraints = listOf("不付款"), maxSteps = max, sessionId = NO_SESSION)

/** 假屏：每次 capture 依次给 [shots]（用完重复最后一张）；动作记下来。 */
private class FakePort(private val shots: List<Shot>, private val snap: ScreenSnapshot = snap(), private val nodeChanged: Boolean = false) : VisionPort {
    val acts = mutableListOf<MikaAction>()
    var captures = 0
    override suspend fun capture(): Shot = shots[minOf(captures++, shots.size - 1)]
    override suspend fun observe() = snap
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { acts += a; return ActResult(true, nodeChanged) }
}

private class FakeBrain(vararg replies: VisionReply) : VisionBrain {
    private val queue = ArrayDeque(replies.toList())
    val asks = mutableListOf<VisionAsk>()
    override suspend fun step(req: PhoneTaskRequest, ask: VisionAsk): VisionReply {
        asks += ask
        return queue.removeFirstOrNull() ?: VisionReply("""{"countdown":null,"action":"infeasible","reason":"没词了"}""")
    }
}

private fun r(json: String, risk: String? = null) = VisionReply(json, risk = risk)

private class Approvals(private val allow: Boolean = true) {
    val seen = mutableListOf<Pair<RiskClass, String>>()
    val details = mutableListOf<String?>()
    val fn: suspend (RiskClass, String, String?, String, String?, String) -> PhoneApproval = { risk, label, _, _, detail, _ ->
        seen += risk to label
        details += detail
        PhoneApproval(allow, if (allow) "" else "用户没有批准，没有点")
    }
}

private fun loop(port: VisionPort, brain: VisionBrain, ap: Approvals = Approvals()) = VisionLoop(port, brain, ap.fn, pause = {})

class VisionLoopTest {
    @get:org.junit.Rule val strings = dev.yoli.pam.hands.PhoneTextRule()

    @Test fun staleOrWrongDisplayCaptureIsNeverSentToTheModel() = runBlocking {
        for (identity in listOf(CaptureIdentity(3, 1, 99), CaptureIdentity(0, 1, 101))) {
            val port = object : VisionPort by FakePort(listOf(shot(110))) {
                override val requiresObservationStamp = true
                override suspend fun observationStamp() = ObservationStamp(3, 7, PDD, 1080, 2400, 0, 100)
                override suspend fun capture() = Shot("image", 720, 1600, 1080, 2400, grid(110), captureIdentity = identity)
            }
            val brain = FakeBrain()
            assertEquals("failed", loop(port, brain).run(req(), StopSignal()).outcome)
            assertTrue(brain.asks.isEmpty())
        }
    }

    @Test fun freshCaptureFromTheObservedDisplayReachesTheModel() = runBlocking {
        val port = object : VisionPort by FakePort(listOf(shot(110))) {
            override val requiresObservationStamp = true
            override suspend fun observationStamp() = ObservationStamp(3, 7, PDD, 1080, 2400, 0, 100)
            override suspend fun capture() = Shot("fresh", 720, 1600, 1080, 2400, grid(110),
                captureIdentity = CaptureIdentity(3, 1, 101))
        }
        val brain = FakeBrain(r("""{"countdown":null,"action":"done","answer":"read"}"""))
        assertEquals("done", loop(port, brain).run(req(max = 1), StopSignal()).outcome)
        assertEquals("fresh", brain.asks.single().shot.b64)
    }

    @Test fun samePackageWindowChangeWhileModelRunsDiscardsItsAction() = runBlocking {
        var window = 7
        val inner = FakePort(listOf(shot(110)))
        val port = object : VisionPort by inner {
            override suspend fun observationStamp() = ObservationStamp(3, window, PDD, 1080, 2400, 0)
        }
        val brain = object : VisionBrain {
            var calls = 0
            override suspend fun step(req: PhoneTaskRequest, ask: VisionAsk): VisionReply {
                if (++calls == 1) {
                    window = 8
                    return r("""{"countdown":null,"action":"tap","x":500,"y":500,"label":"详情"}""", "none")
                }
                return r("""{"countdown":null,"action":"done","answer":"新窗口"}""")
            }
        }
        assertEquals("done", loop(port, brain).run(req(max = 2), StopSignal()).outcome)
        assertTrue(inner.acts.isEmpty())
    }

    /** 开屏倒计时 / 轮播图在模型思考期间改了节点树，但窗口没换：动作照样执行，不能每步都判过期。 */
    @Test fun ordinaryDynamicContentInTheSameWindowStillActs() = runBlocking {
        var tick = 1L
        val inner = FakePort(listOf(shot(110)))
        val port = object : VisionPort by inner {
            override suspend fun observationStamp() = ObservationStamp(3, 7, PDD, 1080, 2400, tick)
            override suspend fun observe() = snap().copy(hash = tick)
        }
        val brain = object : VisionBrain {
            var calls = 0
            override suspend fun step(req: PhoneTaskRequest, ask: VisionAsk): VisionReply {
                tick++
                if (++calls == 1) return r("""{"countdown":null,"action":"tap","x":900,"y":80,"label":"播放列表"}""", "none")
                return r("""{"countdown":null,"action":"done","answer":"读到播放列表"}""")
            }
        }
        assertEquals("done", loop(port, brain).run(req(max = 2), StopSignal()).outcome)
        assertEquals(1, inner.acts.size)
        assertTrue(inner.acts.single() is MikaAction.Tap)
    }

    @Test fun nodeChangeDuringCaptureDiscardsTheOldPair() = runBlocking {
        var hash = 1L
        val port = object : VisionPort by FakePort(listOf(shot(110))) {
            override suspend fun observationStamp() = ObservationStamp(3, 7, PDD, 1080, 2400, hash)
            override suspend fun capture(): Shot { hash++; return shot(110) }
            override suspend fun observe() = snap().copy(hash = hash)
        }
        val brain = FakeBrain()
        assertEquals("failed", loop(port, brain).run(req(), StopSignal()).outcome)
        assertTrue(brain.asks.isEmpty())
    }
    @Test fun windowSwitchDuringCaptureDiscardsTheImageIncludingAfterABlackFrame() = runBlocking {
        for (startsBlack in listOf(false, true)) {
            var window = 4
            var captures = 0
            val calls = mutableListOf<String>()
            val port = object : VisionPort by FakePort(listOf(shot(100))) {
                override suspend fun observationStamp(): ObservationStamp {
                    calls += "stamp:$window"
                    return ObservationStamp(2, window, PDD, 1080, 2400, 0)
                }
                override suspend fun capture(): Shot {
                    calls += "capture:$window"
                    if (startsBlack && captures++ == 0) return shot(0)
                    val old = window
                    window = 5
                    return shot(old * 30)
                }
                override suspend fun observe(): ScreenSnapshot {
                    calls += "observe:$window"
                    return snap(PDD)
                }
            }
            val brain = FakeBrain(r("""{"countdown":null,"action":"done","answer":"read"}"""))
            assertEquals("done", loop(port, brain).run(req(max = 1), StopSignal()).outcome)
            assertEquals(150, brain.asks.single().shot.grid.first())
            val firstBlack = if (startsBlack) listOf("stamp:4", "capture:4") else emptyList()
            assertEquals(firstBlack + listOf("stamp:4", "capture:4", "observe:5", "stamp:5",
                "stamp:5", "capture:5", "observe:5", "stamp:5"), calls)
        }
    }

    @Test fun requiredWindowStampUnavailableOrChangingBlocksTheModel() = runBlocking {
        val a = ObservationStamp(3, 7, PDD, 1080, 2400, 0)
        for (end in listOf(null, a.copy(displayId = 0), a.copy(activeWindowId = 9), a.copy(width = 2400))) {
            var stamps = 0
            val port = object : VisionPort by FakePort(listOf(shot(100))) {
                override val requiresObservationStamp = true
                override suspend fun observationStamp(): ObservationStamp? = if (stamps++ % 2 == 0) a else end
            }
            val brain = FakeBrain()
            assertEquals("failed", loop(port, brain).run(req(), StopSignal()).outcome)
            assertTrue(brain.asks.isEmpty())
        }
        val port = object : VisionPort by FakePort(listOf(shot(100))) {
            override val requiresObservationStamp = true
        }
        val brain = FakeBrain()
        assertEquals("failed", loop(port, brain).run(req(), StopSignal()).outcome)
        assertTrue(brain.asks.isEmpty())
    }

    @Test fun rejectsAnotherWindowOfTheSamePackageInTheNodeSnapshot() = runBlocking {
        val nodeWindow = UiWindowTree(4, "application", 1, null, PDD, true, true, emptyList())
        val port = object : VisionPort by FakePort(listOf(shot(110)), snap().copy(windows = listOf(nodeWindow))) {
            override suspend fun observationStamp() = ObservationStamp(3, 7, PDD, 1080, 2400, 0)
        }
        val brain = FakeBrain()
        assertEquals("failed", loop(port, brain).run(req(), StopSignal()).outcome)
        assertTrue(brain.asks.isEmpty())
    }

    @Test fun wrapUpDoesNotSendAnUnmatchedLastFrame() = runBlocking {
        var stamps = 0
        val port = object : VisionPort by FakePort(listOf(shot(110))) {
            override suspend fun observationStamp() = ObservationStamp(3, if (++stamps <= 2) 1 else stamps, PDD, 1080, 2400, 0)
        }
        val brain = FakeBrain(r("""{"countdown":null,"action":"wait","ms":100}"""))
        assertEquals("failed", loop(port, brain).run(req(max = 1), StopSignal()).outcome)
        assertEquals(1, brain.asks.size)
        assertFalse(brain.asks.single().wrapUp)
    }

    @Test fun tapsByScreenshotThenReadsTargetPage() = runBlocking {
        val port = FakePort(listOf(shot(10 + 100), shot(200)))
        val brain = FakeBrain(
            r("""{"countdown":null,"action":"tap","x":620,"y":930,"label":"个人中心"}"""),
            r("""{"countdown":null,"action":"done","answer":"待收货：派件中 0 · 运输中 0 · 已签收 2"}"""),
        )
        val res = loop(port, brain).run(req(), StopSignal())
        assertEquals("done", res.outcome)
        assertEquals(PhoneEngines.S1, res.engine)
        assertEquals("待收货：派件中 0 · 运输中 0 · 已签收 2", res.answer)
        assertEquals(MikaAction.Tap(null, 620, 930, "个人中心"), port.acts.single())
        assertTrue(brain.asks[1].history.single().endsWith("→ 界面变了"))
        assertEquals("ZmFrZQ==", brain.asks[0].shot.b64)
        assertEquals(PDD, brain.asks[0].packageName)
    }

    /** 真机 0.3.9.28 12306：两步 parse_error 各白耗一步。现在同一张截图就地重问，不算一步、不算没推进。 */
    @Test fun unparsedReplyIsReaskedOnTheSameScreenshot() = runBlocking {
        val port = FakePort(listOf(shot(110), shot(200)))
        val brain = FakeBrain(
            VisionReply(null, error = "回复不是合法的 JSON 动作"),
            r("""{"countdown":null,"action":"tap","x":620,"y":930,"label":"预订"}"""),
            r("""{"countdown":null,"action":"done","answer":"G967 二等座 ¥553"}"""),
        )
        val lines = mutableListOf<Pair<String, Map<String, Any>>>()
        val trace = object : VisionTrace {
            override fun step(step: Int, digest: Long, action: String, risk: String?, result: String, ms: Long) {}
            override fun timed(step: Int, digest: Long, action: String, risk: String?, result: String, ms: Long, t: Map<String, Any>) { lines += result to t }
        }
        var clock = 0L
        val res = VisionLoop(port, brain, Approvals().fn, trace = trace, now = { clock += 10; clock }, pause = {}).run(req(), StopSignal())
        assertEquals("done", res.outcome)
        assertEquals(2, res.steps)
        assertEquals(1, port.acts.size)
        assertEquals(2, port.captures) // 重问用的是同一张截图
        assertEquals(1, brain.asks[0].step); assertEquals(1, brain.asks[1].step)
        assertTrue(brain.asks[1].feedback!!.contains("认不出来"))
        assertEquals(listOf("sent", "done"), lines.map { it.first })
        val t = lines[0].second
        assertEquals(1L, t["reask"])
        assertTrue(listOf("read", "model", "approve", "act", "settle", "chars", "img_kb").all { it in t })

        // 一直认不出：重问 REASK 次后照旧算一步没推进
        val stuck = FakeBrain(*Array(10) { VisionReply(null, error = "回复不是合法的 JSON 动作") })
        val r2 = loop(FakePort(listOf(shot(110))), stuck).run(req(max = 1), StopSignal())
        assertEquals(1 + VisionLoop.REASK, stuck.asks.count { it.step == 1 && !it.wrapUp })
        assertTrue(r2.outcome != "done")
    }

    @Test fun secureWindowIsReportedNotTapped() = runBlocking {
        val brain = FakeBrain()
        val res = loop(FakePort(listOf(Shot(null, secure = true))), brain).run(req(), StopSignal())
        assertEquals("needs_user", res.outcome)
        assertEquals(VisionSafety.SECURE, res.question)
        assertTrue(brain.asks.isEmpty())
    }

    @Test fun allBlackScreenshotCountsAsSecure() = runBlocking {
        val port = FakePort(listOf(shot(0)))
        val res = loop(port, FakeBrain()).run(req(), StopSignal())
        assertEquals("needs_user", res.outcome)
        assertEquals(2, port.captures) // 先等一下再截一次
    }

    @Test fun captureFailureIsHonest() = runBlocking {
        val res = loop(FakePort(listOf(Shot(null, error = "takeScreenshot error code=1"))), FakeBrain()).run(req(), StopSignal())
        assertEquals("failed", res.outcome)
        assertTrue(res.message!!.contains("截不到屏"))
    }

    /** 11-18 18:19 真机 12306 确认订单页：截图模式只带 1200 字节点表（状态栏和通知先占满），车次卡上的「¥64」在被截掉的尾部，
     *  审批又没带整页文字，Core 读不到这一单的金额，已批的卡对不上。现在花钱的审批和节点树引擎一样带整页文字（按屏幕从上到下）。 */
    @Test fun moneyApprovalCarriesThePageTextSoCoreCanReadTheAmount() = runBlocking {
        val bar = (1..14).map { el("状态栏通知 $it", 100 + it, 21) }
        val page = listOf(el("确认订单", 500, 65), el("G1063", 250, 240), el("二等", 120, 380), el("¥64", 120, 405), el("提交订单", 500, 975))
        val port = FakePort(listOf(shot(100)), snap("com.MobileTicket", *(bar + page).toTypedArray()))
        val brain = FakeBrain(r("""{"countdown":null,"action":"tap","x":500,"y":975,"label":"提交订单"}""", risk = "money"), r("""{"countdown":null,"action":"infeasible","reason":"停下"}"""))
        val ap = Approvals(allow = false)
        loop(port, brain, ap).run(req(), StopSignal())
        val detail = ap.details.single()!!
        assertTrue(detail.contains("¥64") && detail.contains("二等") && detail.contains("提交订单"))
    }

    /** 11-18 美团酒店填订单页：底栏「¥322 已优惠¥27 极速支付」在 1200 字节点表之外。每一步的请求都带整页文字（不进模型提示），Core 在点按前就读得到底栏金额。 */
    @Test fun everyStepCarriesThePageTextWithTheBottomBarBesideTheTruncatedNodes() = runBlocking {
        val body = (1..60).map { el("入住信息项目第 $it 行的说明文字很长很长很长很长很长", 500, 100 + it * 12) }
        val bar = listOf(el("¥322", 120, 960), el("已优惠¥27", 260, 960), el("极速支付", 850, 960))
        val port = FakePort(listOf(shot(100)), snap("com.sankuai.meituan", *(body + bar).toTypedArray()))
        val brain = FakeBrain(r("""{"countdown":null,"action":"infeasible","reason":"停下"}"""))
        loop(port, brain, Approvals()).run(req(), StopSignal())
        val ask = brain.asks.first()
        assertTrue(!ask.nodes.contains("¥322"))
        assertTrue(ask.pageText.contains("¥322") && ask.pageText.contains("极速支付") && ask.pageText.length <= 1001)
    }

    @Test fun paymentTapGoesThroughApprovalAndDenialIsRespected() = runBlocking {
        val port = FakePort(listOf(shot(100)))
        val brain = FakeBrain(r("""{"countdown":null,"action":"tap","x":800,"y":950,"label":"去支付"}""", risk = "money"), r("""{"countdown":null,"action":"infeasible","reason":"用户没批准付款"}"""))
        val ap = Approvals(allow = false)
        val res = loop(port, brain, ap).run(req(), StopSignal())
        assertEquals(listOf(RiskClass.MONEY to "去支付"), ap.seen)
        assertTrue(port.acts.isEmpty())
        assertEquals("infeasible", res.outcome)
        assertTrue(brain.asks[1].feedback!!.contains("用户没有批准「去支付」"))
    }

    @Test fun coreRiskAppliesEvenWhenWordListMisses() = runBlocking {
        val port = FakePort(listOf(shot(100), shot(200)))
        val brain = FakeBrain(r("""{"countdown":null,"action":"tap","x":800,"y":950,"label":"下一步"}""", risk = "outbound"), r("""{"countdown":null,"action":"done","answer":"好了"}"""))
        val ap = Approvals()
        val res = loop(port, brain, ap).run(req(), StopSignal())
        assertEquals(listOf(RiskClass.OUTBOUND to "下一步"), ap.seen)
        assertEquals(1, port.acts.size)
        assertEquals("done", res.outcome)
        assertEquals("已批准「下一步」。", res.notices.single())
    }

    @Test fun systemPermissionDialogIsHandedToUser() = runBlocking {
        val port = FakePort(listOf(shot(100)), snap("com.miui.securitycenter"))
        val res = loop(port, FakeBrain(r("""{"countdown":null,"action":"tap","x":700,"y":900,"label":"始终允许"}"""))).run(req(), StopSignal())
        assertEquals("needs_user", res.outcome)
        assertEquals("请在手机上选择是否授权，完成后点「好了」。", res.question)
        assertTrue(port.acts.isEmpty())
    }

    @Test fun noEffectStreakWrapsUpWithWhatWasRead() = runBlocking {
        val port = FakePort(listOf(shot(100))) // 截图一直不变、节点树也没变
        val taps = (1..VisionLoop.MAX_FAILURES).map { r("""{"countdown":null,"action":"tap","x":${100 + it},"y":500,"label":"运输中"}""") }
        val brain = FakeBrain(*taps.toTypedArray(), r("""{"countdown":null,"action":"done","answer":"运输中 0 · 已签收 2"}"""))
        val res = loop(port, brain).run(req(), StopSignal())
        assertEquals("done", res.outcome)
        assertEquals("运输中 0 · 已签收 2", res.answer)
        assertTrue(brain.asks.last().wrapUp)
        assertTrue(res.message!!.contains("没能推进"))
        assertTrue(brain.asks.any { it.feedback?.contains(VisionLoop.RETRY_NOTE) == true })
        assertTrue(brain.asks.take(VisionLoop.RETRY_AT).none { it.feedback?.contains(VisionLoop.RETRY_NOTE) == true })
    }

    @Test fun sameActionOnSameScreenStops() = runBlocking {
        val port = FakePort(listOf(shot(100)), nodeChanged = true) // 节点树说变了，截图却没变：原地打转
        val same = (1..VisionLoop.STOP_AT).map { r("""{"countdown":null,"action":"tap","x":300,"y":300,"label":"刷新"}""") }
        val brain = FakeBrain(*same.toTypedArray(), r("""{"countdown":null,"action":"infeasible","reason":"页面一直在转圈"}"""))
        val res = loop(port, brain).run(req(), StopSignal())
        assertEquals("infeasible", res.outcome)
        assertEquals(VisionLoop.STOP_AT - 1, port.acts.size)
        assertTrue(brain.asks.any { it.feedback?.contains(VisionLoop.NOTE) == true })
    }

    @Test fun stepLimitAsksForWrapUpAndModifyingTaskStaysUnfinished() = runBlocking {
        val port = FakePort((1..10).map { shot(it * 20) })
        val brain = FakeBrain(r("""{"countdown":null,"action":"scroll","direction":"down"}"""), r("""{"countdown":null,"action":"scroll","direction":"down"}"""),
            r("""{"countdown":null,"action":"infeasible","reason":"评价还没提交，停在评价页"}"""))
        val res = loop(port, brain).run(req(max = 2), StopSignal())
        assertEquals("infeasible", res.outcome)
        assertEquals("评价还没提交，停在评价页（到了步数上限 2）", res.message) // 先说做到哪、停在哪，再说为什么收了；Core 认「步数上限」接着做不看位置
        assertTrue(brain.asks.last().wrapUp)
    }

    @Test fun mapsScreenshotCoordinatesWhenWindowIsShorter() = runBlocking {
        val port = FakePort(listOf(shot(100, 1080, 2400), shot(200)), snap(PDD, w = 1080, h = 2280))
        loop(port, FakeBrain(r("""{"countdown":null,"action":"tap","x":500,"y":999,"label":"底部"}"""), r("""{"countdown":null,"action":"done","answer":""}"""))).run(req(), StopSignal())
        val tap = port.acts.single() as MikaAction.Tap
        assertEquals(500, tap.x)
        assertEquals(999, tap.y) // 截图底边 2399 px 超出窗口 2279 px，夹到 999
    }

    @Test fun scrollIsAScreenSwipeNotANodeScroll() = runBlocking {
        val port = FakePort(listOf(shot(100), shot(200), shot(300)))
        loop(port, FakeBrain(r("""{"countdown":null,"action":"scroll","direction":"down"}"""), r("""{"countdown":null,"action":"scroll","direction":"up"}"""), r("""{"countdown":null,"action":"done","answer":""}""")))
            .run(req(), StopSignal())
        assertEquals(listOf(MikaAction.Swipe(500, 720, 500, 300), MikaAction.Swipe(500, 300, 500, 720)), port.acts)
    }

    @Test fun notesCarryAcrossScreensAndLongScrollsGetAReminder() = runBlocking {
        val port = FakePort((1..12).map { shot(it * 30) })
        val scrolls = (1..VisionLoop.SCROLL_NOTE_AT).map { VisionReply("""{"countdown":null,"action":"scroll","direction":"down"}""", note = "第 $it 屏：一单待收货") }
        val brain = FakeBrain(*scrolls.toTypedArray(), r("""{"countdown":null,"action":"done","answer":"6 单待收货"}"""))
        val res = loop(port, brain).run(req(), StopSignal())
        assertEquals("done", res.outcome)
        assertEquals((1..VisionLoop.SCROLL_NOTE_AT).map { "第 $it 屏：一单待收货" }, brain.asks.last().notes)
        assertTrue(brain.asks.last().feedback!!.contains(VisionLoop.SCROLL_NOTE))
        assertFalse(brain.asks[VisionLoop.SCROLL_NOTE_AT - 1].feedback.orEmpty().contains(VisionLoop.SCROLL_NOTE))
    }

    @Test fun scrollThatMovesNothingGetsAChangeMethodNoteFromTheSecondTime() = runBlocking {
        val port = FakePort(listOf(shot(100))) // 划了三次画面一点没变（内嵌网页不吃划动）
        val scroll = r("""{"countdown":null,"action":"scroll","direction":"down"}""")
        val brain = FakeBrain(scroll, scroll, r("""{"countdown":null,"action":"done","answer":"只读到早上四趟"}"""))
        val res = loop(port, brain).run(req(), StopSignal())
        assertEquals("done", res.outcome)
        assertFalse(brain.asks[1].feedback.orEmpty().contains(VisionLoop.SCROLL_STUCK_NOTE))
        assertTrue(brain.asks[2].feedback!!.contains(VisionLoop.SCROLL_STUCK_NOTE))
    }

    @Test fun stopSignalEndsBeforeNextStep() = runBlocking {
        val stop = StopSignal().apply { request("用户按了停止") }
        val res = loop(FakePort(listOf(shot(100))), FakeBrain()).run(req(), stop)
        assertEquals("stopped", res.outcome)
    }

    @Test fun screenDiffIgnoresTinyChanges() {
        val a = grid(100)
        val b = a.copyOf().also { it[0] = 200; it[1] = 200 }
        assertFalse(ScreenDiff.changed(a, b))
        b[2] = 200
        assertTrue(ScreenDiff.changed(a, b))
        assertTrue(ScreenDiff.blank(grid(3)))
        assertFalse(ScreenDiff.blank(grid(40)))
    }

    @Test fun gateIsHonestAboutWhyThereIsNoScreenshotMode() {
        assertNull(VisionGate(true).why(30, true))
        assertTrue(VisionGate(true).why(29, true)!!.contains("Android 11"))
        assertTrue(VisionGate(true).why(34, false)!!.contains("无障碍"))
        assertEquals("请更新 Agent Computer 上的 Familiar，再试一次。", VisionGate(null).why(34, true))
        assertEquals("当前没有能看图的免费模型。", VisionGate(false, "vision_unavailable").why(34, true))
    }
}

/** Mika 节点树引擎在节点树不够用时交给截图模式。 */
class MikaHandsToVisionTest {
    @get:org.junit.Rule val strings = dev.yoli.pam.hands.PhoneTextRule()
    private class Port(private val s: ScreenSnapshot) : MikaPort {
        val acts = mutableListOf<MikaAction>()
        override suspend fun observe() = s
        override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult { acts += a; return ActResult(true, true) }
    }

    private class Link(vararg replies: String) : PhoneCoreLink {
        private val q = ArrayDeque(replies.toList())
        val systems = mutableListOf<String>()
        override suspend fun model(system: String, messages: List<Pair<String, String>>): String { systems += system; return q.removeFirstOrNull() ?: """{"countdown":null,"action":"wait","ms":500}""" }
        override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
        override suspend fun progress(step: Int, text: String) {}
    }

    @Test fun sparseTreeFallsBackOnlyWhenScreenshotsAreAvailable() = runBlocking {
        val launcher = snap("com.miui.home", el("天气"))
        val r = MikaLoop(Port(launcher), Link(), canLook = true).run(req(), StopSignal())
        assertEquals(PhoneEngines.FALLBACK, r.outcome)
        assertEquals(NodeSparse.STEPS - 1, r.steps)
        assertEquals("连续 ${NodeSparse.STEPS} 个页面只读到少量文字。", r.message)

        val r2 = MikaLoop(Port(launcher), Link(), canLook = false).run(req(max = 5), StopSignal())
        assertTrue(r2.outcome != PhoneEngines.FALLBACK)
    }

    /** 真机（小米 HyperOS）：副屏刚建好、App 还没出窗口的那几屏被算成「读不全」，交给截图引擎后又没有画面可截，整件任务十几秒就失败。 */
    @Test fun emptyDisplayIsNotASparseTreeAndTheModelIsToldToOpenTheApp() = runBlocking {
        val empty = ScreenSnapshot("s", null, emptyList(), 1080, 2400, hasWindow = false, emptyScreen = true)
        assertFalse(NodeSparse.sparse(empty))
        val r = MikaLoop(Port(empty), Link(), canLook = true).run(req(max = NodeSparse.STEPS + 2), StopSignal())
        assertTrue(r.outcome != PhoneEngines.FALLBACK)

        val seen = MikaPrompt.observation(1, empty, null, null)
        assertTrue(seen.contains(MikaPrompt.EMPTY_SCREEN))
        assertFalse(seen.contains("不要重复打开 App"))
        // 主屏上读不到前台窗口（没有 emptyScreen）时照旧：算读不全，提示先等
        val unreadable = ScreenSnapshot("s", null, emptyList(), 1080, 2400, hasWindow = false)
        assertTrue(NodeSparse.sparse(unreadable))
        assertTrue(MikaPrompt.observation(1, unreadable, null, null).contains("不要重复打开 App"))
        // App 的窗口出来了、还在开屏页：照旧算一屏读不全
        assertTrue(NodeSparse.sparse(snap(PDD, el("跳过"))))
    }

    /** 真机 0.3.9.28（prun_1ac5ef9345e7）：拼多多在后台屏上打开后读树一直全空，3 步就交给用户，没先试截图。 */
    @Test fun blankTreeAfterOpeningTheAppSwitchesToScreenshots() = runBlocking {
        val empty = ScreenSnapshot("s", null, emptyList(), 1080, 2400, hasWindow = false, emptyScreen = true)
        val port = Port(empty)
        val r = MikaLoop(port, Link("""{"countdown":null,"action":"open_app","app":"拼多多"}"""), canLook = true, sleep = {}).run(req(), StopSignal())
        assertEquals(PhoneEngines.FALLBACK, r.outcome)
        assertEquals("打开应用后连续 ${NodeSparse.EMPTY_AFTER_OPEN} 次没读到文字。", r.message)
        assertEquals(MikaAction.OpenApp("拼多多"), port.acts.first())
        assertEquals(NodeSparse.EMPTY_AFTER_OPEN, r.steps)

        val r2 = MikaLoop(Port(empty), Link("""{"countdown":null,"action":"open_app","app":"拼多多"}"""), canLook = false, sleep = {}).run(req(max = 5), StopSignal())
        assertTrue(r2.outcome != PhoneEngines.FALLBACK)
    }

    @Test fun blankSplashUsesScreenshotsWithoutAutomaticBackOrRelaunch() = runBlocking {
        val empty = ScreenSnapshot("s", null, emptyList(), 1080, 2400, hasWindow = false, emptyScreen = true)
        val port = Port(empty)
        val r = MikaLoop(port, Link("""{"countdown":null,"action":"open_app","app":"铁路12306"}"""), canLook = true, sleep = {}).run(req(), StopSignal())
        assertEquals(PhoneEngines.FALLBACK, r.outcome)
        assertEquals(listOf<MikaAction>(MikaAction.OpenApp("铁路12306")), port.acts)
    }

    @Test fun handoverOnABlankScreenTriesScreenshotsFirst() = runBlocking {
        val blank = snap(PDD)
        val handover = """{"countdown":null,"action":"hand_to_user","reason":"读不到页面，请你来看"}"""
        val r = MikaLoop(Port(blank), Link(handover), canLook = true).run(req(), StopSignal())
        assertEquals(PhoneEngines.FALLBACK, r.outcome)
        assertEquals("未读到页面内容，先查看截图。", r.message)
        // 屏上有字时照旧交给用户
        val page = snap(PDD, el("请完成安全验证"), el("向右滑动滑块"), el("刷新"))
        val r2 = MikaLoop(Port(page), Link(handover), canLook = true).run(req(), StopSignal())
        assertEquals("needs_user", r2.outcome)
    }

    @Test fun lookActionHandsOverAndIsOnlyOfferedWithScreenshots() = runBlocking {
        val page = snap(PDD, el("我的订单"), el("待收货"), el("待评价"), el("全部"))
        val link = Link("""{"countdown":null,"action":"look","reason":"商品卡片是自绘的，元素表里没有"}""")
        val r = MikaLoop(Port(page), link, canLook = true).run(req(), StopSignal())
        assertEquals(PhoneEngines.FALLBACK, r.outcome)
        assertEquals("未找到要操作的位置，先查看截图。", r.message)
        assertTrue(r.log.any { "自绘" in it })
        assertTrue(link.systems.first().contains("- look："))
        assertFalse(MikaPrompt.system(req()).contains("- look："))
    }
}

class GlobalPhoneLoopTest {
    @get:org.junit.Rule val strings = dev.yoli.pam.hands.PhoneTextRule("global")

    @Test fun stepLimitIsLocalizedAndStillRecognizedByTheHost() = runBlocking {
        val brain = FakeBrain(r("""{"action":"scroll","direction":"down"}"""), r("""{"action":"infeasible","reason":"Order not submitted"}"""))
        val result = loop(FakePort(listOf(shot(80), shot(140))), brain).run(req(max = 1), StopSignal())
        assertEquals("infeasible", result.outcome)
        assertEquals("Order not submitted (Reached the step limit of 1)", result.message)
        assertEquals("Reached the step limit of 1", brain.asks.last().wrapReason)
    }

    @Test fun failedActionDoesNotExposeTheException() = runBlocking {
        val port = object : VisionPort by FakePort(listOf(shot(100))) {
            override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult = error("private-test-path")
        }
        val taps = (1..VisionLoop.MAX_FAILURES + 1).map { r("""{"action":"tap","x":$it,"y":500,"label":"Next"}""", risk = "none") }
        val result = loop(port, FakeBrain(*taps.toTypedArray())).run(req(), StopSignal())
        assertEquals("failed", result.outcome)
        assertEquals("No progress after ${VisionLoop.MAX_FAILURES} attempts. Stopped at step ${VisionLoop.MAX_FAILURES}.", result.message)
        assertTrue(result.log.any { "private-test-path" in it })
    }
}
