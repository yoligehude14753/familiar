package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.ScrollAxis
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private fun el(ref: String, name: String, role: String = "TextView", clickable: Boolean = false, editable: Boolean = false,
               focused: Boolean = false, secret: Boolean = false, placeholder: String? = null, x: Int = 500, y: Int = 500) =
    UiElement(ref, role, name, x, y, listOf(x / 2 - 20, y / 2 - 20, x / 2 + 20, y / 2 + 20), null, clickable, editable, false,
        focused = focused, secret = secret, placeholder = placeholder)

private fun snap(pkg: String, hash: Long, vararg els: UiElement) = ScreenSnapshot("s$hash", pkg, els.toList(), 1000, 2000, hash = hash)

/** 假屏：按动作切到下一屏；记下做过的动作。 */
private class FakePort(private val screens: MutableList<ScreenSnapshot>, private val changes: Boolean = true) : MikaPort {
    val acts = mutableListOf<MikaAction>()
    private var i = 0
    override suspend fun observe() = screens[minOf(i, screens.size - 1)]
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult {
        acts += a
        if (changes) i++
        return ActResult(true, changes)
    }
}

private class FakeLink(vararg replies: String, private val allow: Boolean = true) : PhoneCoreLink {
    private val queue = ArrayDeque(replies.toList())
    val prompts = mutableListOf<List<Pair<String, String>>>()
    val approvals = mutableListOf<Pair<RiskClass, String>>()
    val progress = mutableListOf<String>()
    override suspend fun model(system: String, messages: List<Pair<String, String>>): String {
        prompts += messages
        return queue.removeFirstOrNull() ?: """{"countdown":null,"action":"infeasible","reason":"没词了"}"""
    }
    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?): PhoneApproval {
        approvals += risk to label
        return PhoneApproval(allow, if (allow) "" else "用户没有批准，没有点")
    }
    override suspend fun progress(step: Int, text: String) { progress += text }
}

private val WECHAT = "com.tencent.mm"
private fun req() = PhoneTaskRequest(goal = "在微信文件传输助手发「测试」再读回最后一条", runId = "prun_1", appHint = "微信", constraints = listOf("不要发给别人"), sessionId = NO_SESSION)

class MikaLoopTest {
    @get:org.junit.Rule val strings = PhoneTextRule()

    /** Core 的 phone_knowledge.py 从每步观察里读前台包名和上一步的效果（按当前 App 接上使用知识、记动作清单）：这几处写法是两边的约定，改这里要同步改 Core。 */
    @Test fun observationFormatCoreReliesOn() = runBlocking {
        val a = snap(WECHAT, 1, el("@e1", "通讯录", "Button", clickable = true))
        val b = snap(WECHAT, 2, el("@e1", "新的朋友"))
        val link = FakeLink("""{"countdown":null,"action":"tap","ref":"@e1","label":"通讯录"}""", """{"countdown":null,"action":"done","answer":"看到了"}""")
        MikaLoop(FakePort(mutableListOf(a, b)), link).run(req(), StopSignal())
        val first = link.prompts[0].last().second
        assertTrue(first.startsWith("第 1 步。前台：com.tencent.mm\n"))
        assertTrue(Regex("(?m)^@e1 \\S+ \"通讯录\"").containsMatchIn(first))
        val second = link.prompts[1].last().second
        assertTrue(second.startsWith("第 2 步。前台：com.tencent.mm\n"))
        assertTrue(second.contains("\n\n上一步结果：done（界面变了）"))
        val link2 = FakeLink("""{"countdown":null,"action":"tap","ref":"@e1","label":"通讯录"}""", """{"countdown":null,"action":"done","answer":"看到了"}""")
        MikaLoop(FakePort(mutableListOf(a), changes = false), link2).run(req(), StopSignal())
        assertTrue(link2.prompts[1].last().second.contains("上一步结果：no_effect：界面没有变化"))
    }

    /** 「往下滚」不能落到横向翻页的控件上（真机：拼多多订单页「待收货」往下滚跳到了「评价」）。 */
    @Test fun scrollByNodeOnlyWhenTheNodeScrollsThatWay() {
        assertTrue(ScrollAxis.fits("down", vertical = true, horizontal = false, className = "androidx.recyclerview.widget.RecyclerView"))
        assertTrue(!ScrollAxis.fits("down", vertical = false, horizontal = true, className = "androidx.recyclerview.widget.RecyclerView")) // 横向列表
        assertTrue(!ScrollAxis.fits("up", vertical = false, horizontal = false, className = "androidx.viewpager.widget.ViewPager"))
        assertTrue(!ScrollAxis.fits("down", vertical = false, horizontal = false, className = "androidx.viewpager2.widget.ViewPager2"))
        assertTrue(!ScrollAxis.fits("down", vertical = false, horizontal = false, className = "android.widget.HorizontalScrollView"))
        assertTrue(ScrollAxis.fits("down", vertical = false, horizontal = false, className = "android.widget.ScrollView")) // 没报方向的老列表：照旧
        assertTrue(ScrollAxis.fits("down", vertical = false, horizontal = false, className = null))
        assertTrue(ScrollAxis.fits("right", vertical = false, horizontal = true, className = "androidx.viewpager.widget.ViewPager"))
        assertTrue(!ScrollAxis.fits("left", vertical = true, horizontal = false, className = "android.widget.ListView"))
        assertTrue(ScrollAxis.fits("right", vertical = false, horizontal = false, className = "androidx.viewpager.widget.ViewPager"))
    }

    @Test fun typeCanLocateAReadableFieldByPoint() {
        assertEquals(MikaAction.Type(null, "beijing", false, 500, 124), MikaAction.parse("""{"countdown":null,"action":"type","text":"beijing","x":500,"y":124}"""))
        assertEquals(MikaAction.Type("@e3", "北京", true), MikaAction.parse("""{"countdown":null,"action":"type","ref":"@e3","text":"北京","enter":true,"x":500,"y":124}"""))
        assertEquals(MikaAction.Type(null, "bj", false), MikaAction.parse("""{"countdown":null,"action":"type","text":"bj","x":500}"""))
    }

    @Test fun openLinkIsParsedAndOnlyListedLinksOpen() {
        assertEquals(MikaAction.OpenLink("xhsdiscover://user/me", null), MikaAction.parse("""{"countdown":null,"action":"open_link","uri":"xhsdiscover://user/me"}"""))
        assertEquals(MikaAction.OpenLink("https://m.jd.com/orders", "com.jingdong.app.mall"),
            MikaAction.parse("""{"countdown":null,"thought":"直达订单","action":"open_link","url":"https://m.jd.com/orders","package":"com.jingdong.app.mall"}"""))
        assertNull(MikaAction.parse("""{"countdown":null,"action":"open_link"}"""))
        val allowed = listOf(PhoneLink("xhsdiscover://user/me", "com.xingin.xhs"), PhoneLink("https://m.jd.com/orders", "com.jingdong.app.mall"),
            PhoneLink("https://example.com/x", null), PhoneLink("intent://x#Intent;end", "com.example"))
        assertEquals(LinkGate.Verdict.Open("xhsdiscover://user/me", "com.xingin.xhs"), LinkGate.check("xhsdiscover://user/me", allowed))
        assertEquals(LinkGate.Verdict.Open("https://m.jd.com/orders", "com.jingdong.app.mall"), LinkGate.check("https://m.jd.com/orders", allowed))
        // 不在单子上的（模型自己编的）、危险协议、没指定 App 的网页链接：都不开
        assertTrue(LinkGate.check("xhsdiscover://user/someone", allowed) is LinkGate.Verdict.Refuse)
        assertTrue(LinkGate.check("xhsdiscover://user/me", emptyList()) is LinkGate.Verdict.Refuse)
        assertTrue(LinkGate.check("intent://x#Intent;end", allowed) is LinkGate.Verdict.Refuse)
        assertTrue(LinkGate.check("https://example.com/x", allowed) is LinkGate.Verdict.Refuse)
    }
    @Test fun writesSendsWithApprovalAndReadsBack() = runBlocking {
        val chat = snap(WECHAT, 1, el("@e1", "文件传输助手"), el("@e2", "", "EditText", editable = true, focused = true, placeholder = "输入消息"))
        val typed = snap(WECHAT, 2, el("@e1", "文件传输助手"), el("@e2", "测试", "EditText", editable = true, focused = true), el("@e3", "发送", "Button", clickable = true))
        val sent = snap(WECHAT, 3, el("@e1", "文件传输助手"), el("@e4", "测试"))
        val port = FakePort(mutableListOf(chat, typed, sent))
        val link = FakeLink(
            """{"countdown":null,"thought":"输入框有焦点","action":"type","ref":"@e2","text":"测试"}""",
            "```json\n{\"countdown\":null,\"action\":\"tap\",\"ref\":\"@e3\",\"label\":\"发送\"}\n```",
            """{"countdown":null,"action":"done","answer":"已发送；最后一条是「测试」"}""",
        )
        val r = MikaLoop(port, link).run(req(), StopSignal())
        assertEquals("done", r.outcome)
        assertEquals("已发送；最后一条是「测试」", r.answer)
        assertEquals(PhoneEngines.MIKA, r.engine)
        assertEquals(listOf(RiskClass.OUTBOUND to "发送"), link.approvals)
        assertEquals(2, port.acts.size)
        assertTrue(link.prompts[0].last().second.contains("@e2"))
        assertTrue(link.prompts[1].last().second.contains("done（界面变了）"))
        assertEquals(1, r.notices.size)
    }

    @Test fun deniedApprovalIsNotTappedAndModelIsTold() = runBlocking {
        val pay = snap("com.taobao.taobao", 1, el("@e1", "立即支付", "Button", clickable = true))
        val port = FakePort(mutableListOf(pay))
        val link = FakeLink("""{"countdown":null,"action":"tap","ref":"@e1","label":"下一步","risk":"money"}""", """{"countdown":null,"action":"infeasible","reason":"用户不让付"}""", allow = false)
        val r = MikaLoop(port, link).run(req(), StopSignal())
        assertEquals("infeasible", r.outcome)
        assertEquals(RiskClass.MONEY, link.approvals.single().first) // 风险只看模型报的 money，不看按钮上写什么
        assertTrue(port.acts.isEmpty())
        assertTrue(link.prompts[1].last().second.contains("用户没有批准"))
    }

    @Test fun paymentApprovalExecutesSavedActionOnce() = runBlocking {
        val pay = snap("com.taobao.taobao", 1, el("@e1", "立即支付", "Button", clickable = true))
        val done = snap("com.taobao.taobao", 2, el("@e1", "支付成功"))
        val port = FakePort(mutableListOf(pay, done))
        val link = FakeLink("""{"countdown":null,"action":"tap","ref":"@e1","label":"立即支付","risk":"money"}""", """{"countdown":null,"action":"done","answer":"付好了"}""")
        val r = MikaLoop(port, link).run(req(), StopSignal())
        assertEquals(1, link.approvals.size)
        assertEquals(1, port.acts.size)
        assertEquals("done", r.outcome)
    }

    @Test fun secretFieldHandsOverToUser() = runBlocking {
        val login = snap("com.example", 1, el("@e1", "", "EditText", editable = true, focused = true, secret = true, placeholder = "密码"))
        val r = MikaLoop(FakePort(mutableListOf(login)), FakeLink("""{"countdown":null,"action":"type","ref":"@e1","text":"hunter2"}""")).run(req(), StopSignal())
        assertEquals("needs_user", r.outcome)
        assertTrue(r.question!!.contains("密码"))
    }

    @Test fun threePlanningFailuresFallBack() = runBlocking {
        val s = snap(WECHAT, 1, el("@e1", "微信"))
        val r = MikaLoop(FakePort(mutableListOf(s)), FakeLink("我觉得应该点一下", "{bad json", """{"countdown":null,"action":"fly"}""")).run(req(), StopSignal())
        assertEquals(PhoneEngines.FALLBACK, r.outcome)
        assertTrue(r.message!!.contains("连续 3 次"))
    }

    @Test fun noEffectCountsAsFailureButSuccessResets() = runBlocking {
        val s = snap(WECHAT, 1, el("@e1", "通讯录", clickable = true))
        val port = FakePort(mutableListOf(s), changes = false)
        val link = FakeLink(
            """{"countdown":null,"action":"tap","ref":"@e1"}""", """{"countdown":null,"action":"scroll","direction":"down"}""", """{"countdown":null,"action":"back"}""",
        )
        val r = MikaLoop(port, link).run(req(), StopSignal())
        assertEquals(PhoneEngines.FALLBACK, r.outcome)
        assertEquals(3, port.acts.size)
    }

    @Test fun loopWatchNotesThenStops() {
        val w = MikaLoopWatch()
        val tap = MikaAction.Tap("@e1", null, null, "")
        val v = (1..6).map { w.step(42L, tap) }
        assertEquals(listOf(MikaLoopWatch.Verdict.FINE, MikaLoopWatch.Verdict.FINE, MikaLoopWatch.Verdict.NOTE,
            MikaLoopWatch.Verdict.NOTE, MikaLoopWatch.Verdict.NOTE, MikaLoopWatch.Verdict.STOP), v)
        assertEquals(MikaLoopWatch.Verdict.FINE, w.step(43L, tap)) // 屏幕变了重新计
    }

    @Test fun stopSignalEndsBeforeNextStep() = runBlocking {
        val stop = StopSignal().apply { request("用户按了停止") }
        val r = MikaLoop(FakePort(mutableListOf(snap(WECHAT, 1))), FakeLink()).run(req(), stop)
        assertEquals("stopped", r.outcome)
        assertEquals("用户按了停止", r.message)
    }

    @Test fun modelErrorFailsWithoutFallback() = runBlocking {
        val link = object : PhoneCoreLink by FakeLink() {
            override suspend fun model(system: String, messages: List<Pair<String, String>>): String = error("quota_exceeded")
        }
        val r = MikaLoop(FakePort(mutableListOf(snap(WECHAT, 1))), link).run(req(), StopSignal())
        assertEquals("failed", r.outcome)
        assertEquals("模型暂时没有响应，请稍后重试。", r.message)
        assertTrue(r.log.any { "quota_exceeded" in it })
        assertNull(r.answer)
    }

    /** bugs-0.3.9.2 A4：到了待收货页一直点子标签走满步数——剩 5 步时提醒收尾；步数用完再问一次，读到了就 done 交回来 */
    @Test fun stepLimitWrapsUpWithWhatWasRead() = runBlocking {
        val pdd = "com.xunmeng.pinduoduo"
        val screens = (1L..9L).map { snap(pdd, it, el("@e1", "待收货"), el("@e2", "猫抓板 运输中 $it"), el("@e3", "派件中", clickable = true)) }.toMutableList()
        val taps = Array(8) { """{"countdown":null,"action":"tap","ref":"@e3"}""" }
        val link = FakeLink(*taps, """{"countdown":null,"action":"done","answer":"待收货 1 单：猫抓板，运输中"}""")
        val r = MikaLoop(FakePort(screens), link).run(req().copy(maxSteps = 8, appHint = "拼多多"), StopSignal())
        assertEquals("done", r.outcome)
        assertEquals("待收货 1 单：猫抓板，运输中", r.answer)
        assertEquals(9, link.prompts.size) // 8 步 + 最后一问
        assertTrue(link.prompts[3].last().second.contains("只剩 5 步"))
        assertTrue(link.prompts.last().last().second.contains("不能再做任何动作"))
    }

    @Test fun stepLimitWithNothingReadStaysFailed() = runBlocking {
        val screens = (1L..4L).map { snap(WECHAT, it, el("@e1", "通讯录", clickable = true)) }.toMutableList()
        val link = FakeLink("""{"countdown":null,"action":"tap","ref":"@e1"}""", """{"countdown":null,"action":"tap","ref":"@e1"}""", """{"countdown":null,"action":"tap","ref":"@e1"}""")
        val r = MikaLoop(FakePort(screens), link).run(req().copy(maxSteps = 3), StopSignal())
        assertEquals("infeasible", r.outcome) // 最后一问照实说做不完，不报 done
        assertTrue(r.message!!.contains("步数上限 3"))
    }

    /** 0.3.9.3 真机：待收货页「滚动 ↓」→ 点 @e30 → 回到同一屏再滚，两屏来回 30 步；窗口内数次数，第 6 次停下收尾 */
    @Test fun loopWatchCatchesBackAndForth() {
        val w = MikaLoopWatch()
        val scroll = MikaAction.Scroll("down", null)
        val tap = MikaAction.Tap("@e30", null, null, "")
        val v = (1..12).map { if (it % 2 == 1) w.step(1L, scroll) else w.step(2L, tap) }
        assertEquals(MikaLoopWatch.Verdict.NOTE, v[4])
        assertEquals(MikaLoopWatch.Verdict.STOP, v[10])
    }

    @Test fun wrapUpReasksWhenModelRepliesWithAnAction() = runBlocking {
        val screens = (1L..3L).map { snap(WECHAT, it, el("@e1", "最后一条：测试"), el("@e2", "更多", clickable = true)) }.toMutableList()
        val link = FakeLink("""{"countdown":null,"action":"tap","ref":"@e2"}""", """{"countdown":null,"action":"tap","ref":"@e2"}""",
            """{"countdown":null,"action":"scroll","direction":"down"}""", """{"countdown":null,"action":"done","answer":"最后一条是「测试」"}""")
        val r = MikaLoop(FakePort(screens), link).run(req().copy(maxSteps = 2), StopSignal())
        assertEquals("done", r.outcome)
        assertTrue(link.prompts.last().last().second.contains("不能再做动作了"))
    }

    @Test fun loopStopAsksOnceBeforeFailing() = runBlocking {
        val s = snap(WECHAT, 1, el("@e1", "最后一条：测试"), el("@e2", "更多", clickable = true))
        val taps = Array(6) { """{"countdown":null,"action":"tap","ref":"@e2"}""" }
        val link = FakeLink(*taps, """{"countdown":null,"action":"done","answer":"最后一条是「测试」"}""")
        val r = MikaLoop(FakePort(mutableListOf(s), changes = true), link).run(req(), StopSignal())
        assertEquals("done", r.outcome)
        assertEquals("最后一条是「测试」", r.answer)
    }

    @Test fun systemConfirmEndsWithNeedsUserAskingForAlwaysAllow() = runBlocking {
        val home = snap("com.miui.home", 1, el("@e1", "拼多多", clickable = true))
        val ask = "手机上弹出了系统确认「Familiar 想要打开 拼多多」。请在手机上点「始终允许」"
        val port = object : MikaPort {
            val acts = mutableListOf<MikaAction>()
            override suspend fun observe() = home
            override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult {
                acts += a
                return ActResult(true, true, handoff = ask)
            }
        }
        val link = FakeLink("""{"countdown":null,"action":"open_app","app":"拼多多"}""", """{"countdown":null,"action":"done","answer":"不该走到这里"}""")
        val r = MikaLoop(port, link).run(req(), StopSignal())
        assertEquals("needs_user", r.outcome)
        assertEquals(ask, r.question)
        assertEquals(1, port.acts.size) // 不再规划下一步、不替用户点
        assertEquals(1, link.prompts.size)
    }
}
