package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.ActResult
import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.MikaLoop
import dev.yoli.pam.hands.mika.MikaPort
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.node.hands.RiskClass
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private fun b(ref: String, name: String, y: Int = 500) =
    UiElement(ref, "Button", name, 500, y, listOf(480, y - 20, 520, y + 20), null, true, false, false)

private fun page(pkg: String, hash: Long, vararg els: UiElement) = ScreenSnapshot("s$hash", pkg, els.toList(), 1000, 2000, hash = hash)

/** 假屏：每个动作切到下一屏。 */
private class Screens(private val screens: List<ScreenSnapshot>) : MikaPort {
    val acts = mutableListOf<MikaAction>()
    var observes = 0
    private var i = 0
    override suspend fun observe(): ScreenSnapshot { observes++; return screens[minOf(i, screens.size - 1)] }
    override suspend fun act(a: MikaAction, s: ScreenSnapshot): ActResult {
        acts += a
        i++
        return ActResult(true, true)
    }
    override fun appLabel(pkg: String) = if (pkg == PDD) "拼多多" else null
}

private class Replies(vararg replies: Any) : PhoneCoreLink {
    private val queue = ArrayDeque(replies.toList())
    val prompts = mutableListOf<List<Pair<String, String>>>()
    val progress = mutableListOf<String>()
    /** 每次调用 Core 回的 inline（App 知识），按次取 */
    var inline = mutableListOf<String?>()
    override var lastInline: String? = null
    override suspend fun model(system: String, messages: List<Pair<String, String>>): String {
        prompts += messages
        lastInline = inline.removeFirstOrNull()
        return when (val r = queue.removeFirstOrNull()) {
            is Exception -> throw r
            is String -> r
            else -> """{"countdown":null,"action":"infeasible","reason":"没词了"}"""
        }
    }
    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
    override suspend fun progress(step: Int, text: String) { progress += "$step|$text" }
    override suspend fun progress(step: Int, text: String, app: String?, page: String?) { progress += "$step|$app|$page|$text" }
}

private const val PDD = "com.xunmeng.pinduoduo"
private fun tapE44() = """{"countdown":null,"action":"tap","ref":"@e44","label":"个人中心"}"""
private const val TB = "com.taobao.taobao"
private fun req() = PhoneTaskRequest(goal = "看拼多多待收货", runId = "prun_b", constraints = NO_CONSTRAINTS, sessionId = NO_SESSION)

class MikaBatchTest {
    @get:org.junit.Rule val strings = PhoneTextRule()

    private val home = page(PDD, 1, b("@e1", "首页"), b("@e44", "个人中心", 1900))
    private val me = page(PDD, 2, b("@e3", "我的订单"), b("@e7", "待收货", 800))
    private val list = page(PDD, 3, b("@e2", "快递已签收"))

    private fun loop(port: MikaPort, link: PhoneCoreLink, sleeps: MutableList<Long> = mutableListOf()) =
        MikaLoop(port, link, sleep = { sleeps += it }, retry = ModelRetry(jitter = { 0.0 }))

    @Test fun stepsParse() {
        val a = MikaAction.parse("""{"countdown":null,"page":"首页","action":"steps","steps":[{"action":"tap","ref":"@e44","label":"个人中心","expect":"待收货"},{"action":"tap","text":"待收货"},{"action":"scroll","direction":"down","timeout_s":99}]}""")
        a as MikaAction.Steps
        assertEquals(3, a.steps.size)
        assertEquals("待收货", a.steps[0].expect)
        assertEquals("待收货", a.steps[1].text)
        assertEquals(MikaAction.MAX_WAIT_MS, a.steps[2].timeoutMs)
        assertEquals("首页", MikaAction.page("""{"countdown":null,"page":"首页","action":"back"}"""))
        // 付款类、结束类不能放进 steps；空的、超过上限的也不行
        assertNull(MikaAction.parse("""{"countdown":null,"action":"steps","steps":[{"action":"done","answer":"x"}]}"""))
        assertNull(MikaAction.parse("""{"countdown":null,"action":"steps","steps":[]}"""))
        val many = (1..21).joinToString(",") { """{"countdown":null,"action":"back"}""" }
        assertNull(MikaAction.parse("""{"countdown":null,"action":"steps","steps":[$many]}"""))
    }

    /** 一次回复走完已知路径：第二步按文字点的找到新屏上的按钮，整条路径只问了一次模型。 */
    @Test fun knownPathInOneReply() = runBlocking {
        val port = Screens(listOf(home, me, list))
        val link = Replies(
            """{"countdown":null,"page":"首页","action":"steps","steps":[{"action":"tap","ref":"@e44","label":"个人中心","expect":"待收货"},{"action":"tap","text":"待收货"}]}""",
            """{"countdown":null,"page":"待收货","action":"done","answer":"快递已签收"}""",
        )
        val r = loop(port, link).run(req(), StopSignal())
        assertEquals("done", r.outcome)
        assertEquals(2, link.prompts.size)
        assertEquals(listOf("@e44", "@e7"), port.acts.map { (it as MikaAction.Tap).ref })
        assertTrue(link.prompts[1].last().second.contains("steps 做了 2/2 步"))
        assertTrue(link.progress[0].startsWith("1|拼多多|首页|"))
        assertTrue(link.progress[1].startsWith("2|拼多多|首页|点「待收货」"))
        assertEquals(3, r.steps)
    }

    /** 上一屏的 ref 在新屏上同名同角色的元素还在：换成新屏的 ref 再点。 */
    @Test fun refFollowsTheSameElement() = runBlocking {
        val again = page(PDD, 2, b("@e9", "首页"), b("@e10", "个人中心", 1900))
        val port = Screens(listOf(home, again, list))
        val link = Replies("""{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e1","label":"首页"},{"action":"tap","ref":"@e44","label":"个人中心"}]}""")
        loop(port, link).run(req(), StopSignal())
        assertEquals(listOf("@e1", "@e10"), port.acts.take(2).map { (it as MikaAction.Tap).ref })
    }

    @Test fun stopsWhenTheTargetIsGone() = runBlocking {
        val port = Screens(listOf(home, me, list))
        val link = Replies("""{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e44","label":"个人中心"},{"action":"tap","ref":"@e1","label":"首页"},{"action":"back"}]}""")
        loop(port, link).run(req(), StopSignal())
        assertEquals("@e44", (port.acts[0] as MikaAction.Tap).ref)
        val fb = link.prompts[1].last().second
        assertTrue(fb, fb.contains("steps 做了 1/3 步") && fb.contains("找不到") && fb.contains("后面的没做"))
    }

    @Test fun stopsWhenTheExpectedTextNeverShows() = runBlocking {
        val port = Screens(listOf(home, me, list))
        var clock = 0L
        val link = Replies("""{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e44","label":"个人中心","expect":"待付款","timeout_s":2},{"action":"tap","text":"待收货"}]}""")
        MikaLoop(port, link, now = { clock }, sleep = { clock += it }).run(req(), StopSignal())
        assertEquals("@e44", (port.acts[0] as MikaAction.Tap).ref)
        val fb = link.prompts[1].last().second
        assertTrue(fb, fb.contains("steps 做了 1/2 步") && fb.contains("没等到「待付款」"))
    }

    @Test fun stopsWhenTheAppChanges() = runBlocking {
        val other = page(TB, 9, b("@e1", "待收货"))
        val port = Screens(listOf(home, other, list))
        val link = Replies("""{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e44","label":"个人中心"},{"action":"tap","text":"待收货"}]}""")
        loop(port, link).run(req(), StopSignal())
        val fb = link.prompts[1].last().second
        assertTrue(fb, fb.contains("steps 做了 1/2 步") && fb.contains("换了 App"))
    }

    /** 要审批的一步（提交订单）不在 steps 里做：停在它前面，让模型单独回这一步、走审批。 */
    @Test fun approvalStepIsNotDoneInsideABatch() = runBlocking {
        val cart = page(PDD, 5, b("@e1", "查看详情"))
        val pay = page(PDD, 6, b("@e2", "实付 ¥15.5"), b("@e3", "提交订单"))
        val port = Screens(listOf(cart, pay))
        val link = Replies("""{"countdown":null,"action":"steps","steps":[{"action":"tap","ref":"@e1","label":"查看详情","risk":"none"},{"action":"tap","text":"提交订单","risk":"money"}]}""")
        loop(port, link).run(req(), StopSignal())
        assertEquals(1, port.acts.count { it is MikaAction.Tap && it.ref == "@e1" })
        assertFalse(port.acts.any { it is MikaAction.Tap && it.ref == "@e3" })
        assertTrue(link.prompts[1].last().second.contains("要用户审批"))
    }

    /** 调模型一时出错：就地等一会儿重问同一步，任务照常做完。 */
    @Test fun transientModelErrorsAreRetriedInPlace() = runBlocking {
        val port = Screens(listOf(home, me))
        val sleeps = mutableListOf<Long>()
        val link = Replies(RpcException("timeout"), RpcException("model_error"), """{"countdown":null,"action":"done","answer":"好"}""")
        val r = loop(port, link, sleeps).run(req(), StopSignal())
        assertEquals("done", r.outcome)
        assertEquals(listOf(500L, 1000L), sleeps)
        assertEquals(3, link.prompts.size)
    }

    /** 重试用完、或者额度用完这类再试也一样的错：失败，但不换截图模式从头再做。 */
    @Test fun modelDownFailsWithoutEngineSwitch() = runBlocking {
        val sleeps = mutableListOf<Long>()
        val down = loop(Screens(listOf(home)), Replies(*Array(4) { RpcException("timeout") }), sleeps).run(req(), StopSignal())
        assertEquals("failed", down.outcome)
        assertTrue(down.noFallback)
        assertEquals(3, sleeps.size)
        val quota = loop(Screens(listOf(home)), Replies(RpcException("quota_exceeded")), sleeps).run(req(), StopSignal())
        assertTrue(quota.noFallback)
        assertEquals("模型额度已用完，请更换模型后重试。", quota.message)
        assertEquals(3, sleeps.size)
    }

    /** Core 第一次进这个 App 时把使用知识接在那一屏后面回来：手机把它记进历史，下一次发出去的前面几条和上一次一模一样（服务端前缀缓存能命中）。 */
    @Test fun inlineKnowledgeStaysInHistory() = runBlocking {
        val kn = "## 「拼多多」的使用知识（com.xunmeng.pinduoduo）\n个人中心 → 待收货"
        val link = Replies(tapE44(), """{"countdown":null,"action":"done","answer":"好"}""").apply { inline = mutableListOf(kn) }
        loop(Screens(listOf(home, me)), link).run(req(), StopSignal())
        val (first, second) = link.prompts
        assertTrue(second[0].second.endsWith(kn))
        assertEquals(first[0].second + "\n\n" + kn, second[0].second)
        assertEquals(1, second.count { it.second.contains("的使用知识") })
    }

    @Test fun retryBackoffAndBudget() {
        val r = ModelRetry(jitter = { 1.0 })
        assertEquals(1_000L, r.delayFor(RpcException("timeout"), 0, 0))
        assertEquals(2_000L, r.delayFor(RpcException("timeout"), 1, 0))
        assertEquals(4_000L, r.delayFor(RpcException("offline"), 2, 0))
        assertNull(r.delayFor(RpcException("timeout"), 3, 0))
        assertNull(r.delayFor(RpcException("denied"), 0, 0))
        assertNull(r.delayFor(IllegalStateException("x"), 0, 0))
        assertNull(r.delayFor(RpcException("timeout"), 0, r.taskWaitBudgetMs - 10))
        assertEquals(8_000L, ModelRetry(maxRetries = 5, jitter = { 1.0 }).delayFor(RpcException("timeout"), 4, 0))
    }
}
