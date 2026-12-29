package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.node.hands.RiskClass
import dev.yoli.pam.node.hands.TapWords
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private class Engine(override val name: String, private val minSdk: Int = 0, private vararg val outcomes: PhoneTaskResult) : PhoneEngine {
    val goals = mutableListOf<String>()
    override fun unavailable(sdk: Int) = if (sdk < minSdk) "要 Android 12 以上" else null
    override suspend fun run(req: PhoneTaskRequest, link: PhoneCoreLink, stop: StopSignal): PhoneTaskResult {
        goals += req.goal
        return outcomes[goals.size - 1]
    }
}

private object NoLink : PhoneCoreLink {
    override suspend fun model(system: String, messages: List<Pair<String, String>>) = ""
    override suspend fun approve(risk: RiskClass, label: String, app: String?, reason: String, detail: String?) = PhoneApproval(true, "")
    override suspend fun progress(step: Int, text: String) {}
}

class PhoneEnginesTest {
    @get:org.junit.Rule val strings = PhoneTextRule()

    private val req = PhoneTaskRequest(goal = "写一条备忘录「买牛奶」再读回", runId = "r1", constraints = listOf("别删别的"), sessionId = NO_SESSION)
    private fun mika(vararg o: PhoneTaskResult) = Engine(PhoneEngines.MIKA, PhoneEngines.MIKA_MIN_SDK, *o)
    private fun s1(vararg o: PhoneTaskResult) = Engine(PhoneEngines.S1, 0, *o)
    private fun run(engine: String, sdk: Int, m: Engine, s: Engine?) = runBlocking { PhoneEngines.run(engine, sdk, m, s, req, NoLink, StopSignal()) }

    @Test fun planOrder() {
        assertEquals(listOf("s1"), PhoneEngines.plan("auto", 30, hasS1 = true))
        assertEquals(listOf("mika", "s1"), PhoneEngines.plan("auto", 31, hasS1 = true))
        assertEquals(listOf("mika"), PhoneEngines.plan("mika", 34, hasS1 = true))
        assertEquals(listOf("s1"), PhoneEngines.plan("s1", 34, hasS1 = true))
    }

    /** 真机：微信在虚拟屏上整个窗口防截屏，副屏上 12 件任务全没成；名单里的 App 不建副屏，整件任务走用户的主屏。 */
    @Test fun wechatTasksSkipTheAgentDisplay() {
        assertEquals("微信", ForegroundApps.match("用微信顶上的搜索搜「杭州」看聊天记录，只看不发", null))
        assertEquals("微信", ForegroundApps.match("搜「杭州」看聊天记录", "微信"))
        assertEquals("微信", ForegroundApps.match("搜「杭州」看聊天记录", "com.tencent.mm"))
        assertEquals("微信", ForegroundApps.match("open wechat and read the last message", null))
        // 别的 App 照旧走副屏
        assertNull(ForegroundApps.match("打开拼多多看待收货里每一单的状态，只读", "拼多多"))
        assertNull(ForegroundApps.match("打开美团点一份外卖，到去结算停下", null))
        // 收银台上列着「微信支付」只是一种支付方式：不是微信任务，照旧走副屏
        assertNull(ForegroundApps.match("在美团支付页上付款。支付方式列出：中信银行信用卡、支付宝支付、微信支付", "美团"))
        assertNull(ForegroundApps.match("在美团支付页上付款。支付方式列出：支付宝支付、微信支付", null))
        // 名单的包名报给 Core（parallel.main_only_apps），Core 据此把微信任务按独占整台手机排队（T-065）
        assertEquals(listOf("com.tencent.mm"), ForegroundApps.packages)
        assertNull(ForegroundApps.match("在拼多多付款，可以用 WeChat Pay", null))
    }

    /** bugs-0.3.9.2 A4：发布包没装 S1，auto 只排 mika，不再宣称「换截图引擎」 */
    @Test fun planWithoutS1OnlyMika() {
        assertEquals(listOf("mika"), PhoneEngines.plan("auto", 34, hasS1 = false))
        assertEquals("当前版本无法读取手机画面。", PhoneEngines.noS1(34))
        assertTrue(PhoneEngines.noS1(30).contains("Android 12"))
    }

    @Test fun android11GoesStraightToS1() {
        val m = mika()
        val s = s1(PhoneTaskResult("done", "s1", answer = "好了", steps = 5))
        val r = run("auto", 30, m, s)
        assertEquals("done", r.outcome)
        assertEquals("s1", r.engine)
        assertTrue(m.goals.isEmpty())
        assertNull(r.fallback)
    }

    @Test fun mikaPlanningFailuresHandOverToS1WithProgress() {
        val m = mika(PhoneTaskResult(PhoneEngines.FALLBACK, "mika", message = "连续 3 次没能推进", steps = 4, log = listOf("打开 App 「备忘录」 → done")))
        val s = s1(PhoneTaskResult("done", "s1", answer = "已写入并读回「买牛奶」", steps = 6))
        val r = run("auto", 34, m, s)
        assertEquals("done", r.outcome)
        assertEquals("s1", r.engine)
        assertEquals("mika" to "连续 3 次没能推进", r.fallback)
        assertEquals(10, r.steps)
        assertTrue(s.goals.single().contains("必须遵守：别删别的"))
        assertTrue(s.goals.single().contains("之前已经做了：打开 App 「备忘录」"))
    }

    /** EngineFallback.first_action_lost 的反例：Mika 做了 20 个 done 动作后回落，接手引擎仍看得到第 1 个（S15-F3）；没做成的不交过去 */
    @Test fun fallbackHandoff_keepsEarlyDoneActions() {
        val log = (1..20).map { "动作$it → done" } + listOf("点「确定」 → no_effect", "点「付款」：用户没批准，没有点")
        val m = mika(PhoneTaskResult(PhoneEngines.FALLBACK, "mika", message = "连续 3 次没能推进", steps = 22, log = log))
        val s = s1(PhoneTaskResult("done", "s1"))
        run("auto", 34, m, s)
        val goal = s.goals.single()
        assertTrue(goal.contains("动作1 → done"))
        assertTrue(goal.contains("动作20 → done"))
        assertTrue(!goal.contains("no_effect") && !goal.contains("没有点"))
    }

    @Test fun reportedStepsLogIsCappedOnlyAtReport() {
        val all = (1..30).map { "动作$it → done" }
        assertEquals(PhoneEngines.REPORT_LOG_LINES, all.takeLast(PhoneEngines.REPORT_LOG_LINES).size)
        assertEquals(all.joinToString("；"), PhoneEngines.handoffLog(all))
        assertNull(PhoneEngines.handoffLog(listOf("点「确定」 → failed")))
    }

    @Test fun mikaFailedAlsoFallsBackButNeedsUserDoesNot() {
        val s = s1(PhoneTaskResult("done", "s1"))
        assertEquals("s1", run("auto", 34, mika(PhoneTaskResult("failed", "mika", message = "x")), s).engine)
        val r = run("auto", 34, mika(PhoneTaskResult("needs_user", "mika", question = "要哪一个？")), s1())
        assertEquals("needs_user", r.outcome)
        assertEquals("mika", r.engine)
    }

    @Test fun missingS1ReportsHonestly() {
        val r = run("auto", 34, mika(PhoneTaskResult(PhoneEngines.FALLBACK, "mika", message = "规划失败")), null)
        assertEquals("failed", r.outcome)
        assertEquals("mika", r.engine)
        assertTrue(r.message!!.contains("规划失败"))
        assertTrue(!r.message!!.contains("还没装进"))
        val old = run("auto", 30, mika(), null)
        assertEquals("failed", old.outcome)
        assertTrue(old.message!!.contains("Android 12"))
    }

    @Test fun forcedMikaOnOldAndroidIsUnavailable() {
        val r = run("mika", 30, mika(), s1())
        assertEquals("failed", r.outcome)
        assertTrue(r.message!!.contains("Android 12"))
    }

    /** 节点树引擎调模型一直出错（已就地重试过）：不换截图模式把整件任务重做一遍。 */
    @Test fun modelDownDoesNotSwitchEngine() {
        val s = s1(PhoneTaskResult("done", "s1"))
        val r = run("auto", 34, mika(PhoneTaskResult("failed", "mika", message = "调模型失败", noFallback = true)), s)
        assertEquals("mika", r.engine)
        assertTrue(s.goals.isEmpty())
    }

    @Test fun stopDoesNotTriggerFallback() = runBlocking {
        val stop = StopSignal().apply { request("停") }
        val s = s1(PhoneTaskResult("done", "s1"))
        val r = PhoneEngines.run("auto", 34, mika(PhoneTaskResult("failed", "mika")), s, req, NoLink, stop)
        assertEquals("mika", r.engine)
        assertTrue(s.goals.isEmpty())
    }
}

class PhoneGuardTest {
    @get:org.junit.Rule val strings = PhoneTextRule()

    private fun e(ref: String, name: String, editable: Boolean = false, focused: Boolean = false, secret: Boolean = false, placeholder: String? = null) =
        UiElement(ref, if (editable) "EditText" else "Button", name, 500, 500, listOf(400, 400, 600, 600), null, !editable, editable, false,
            focused = focused, secret = secret, placeholder = placeholder)

    private fun s(pkg: String, vararg els: UiElement) = ScreenSnapshot("s", pkg, els.toList(), 1000, 1000)

    /** M62：风险只看模型报的；按钮上写什么（模型的 label、节点树落点文字）都不参与判断，卡上的按钮名取模型的、没有就取屏幕上的。 */
    @Test fun tapRiskOnlyFromTheModelField() {
        val pay = s("com.taobao.taobao", e("@e1", "确认付款"))
        val v = PhoneGuard.checkWithRisk(MikaAction.Tap("@e1", null, null, "下一步"), pay, "money")
        assertEquals(RiskClass.MONEY, (v as PhoneGuard.Verdict.NeedsApproval).risk)
        assertEquals("下一步", v.label)
        val del = PhoneGuard.checkWithRisk(MikaAction.Tap("@e1", null, null, ""), s("com.x", e("@e1", "删除")), "destructive")
        assertEquals(RiskClass.DESTRUCTIVE, (del as PhoneGuard.Verdict.NeedsApproval).risk)
        assertEquals("删除", del.label)
        // 模型说没风险：屏上写着「确认付款」也不因文字送审；check 本身不再按按钮文字分类
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.checkWithRisk(MikaAction.Tap("@e1", null, null, "下一步"), pay, "none"))
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.check(MikaAction.Tap("@e1", null, null, "下一步"), pay))
        // 没报：一律送审，按钮上写着「搜索」也一样
        assertEquals(PhoneGuard.RiskSource.MISSING,
            (PhoneGuard.checkWithRisk(MikaAction.Tap("@e1", null, null, "搜索"), s("com.x", e("@e1", "搜索")), null) as PhoneGuard.Verdict.NeedsApproval).source)
    }

    @Test fun coordinateTapFindsElementUnderPoint() {
        val v = PhoneGuard.checkWithRisk(MikaAction.Tap(null, 500, 500, ""), s("com.tencent.mm", e("@e1", "发送")), "outbound")
        assertEquals(RiskClass.OUTBOUND, (v as PhoneGuard.Verdict.NeedsApproval).risk)
        assertEquals("发送", v.label) // 模型没写 label，卡上取落点元素的字
    }

    @Test fun secretFieldAndEnterToSend() {
        val pw = PhoneGuard.check(MikaAction.Type("@e1", "123456", false), s("com.x", e("@e1", "", editable = true, placeholder = "短信验证码")))
        assertTrue(pw is PhoneGuard.Verdict.Handoff)
        val chat = PhoneGuard.check(MikaAction.Type(null, "你好", true), s("com.tencent.mm", e("@e1", "", editable = true, focused = true)))
        assertEquals(RiskClass.OUTBOUND, (chat as PhoneGuard.Verdict.NeedsApproval).risk)
        val search = PhoneGuard.check(MikaAction.Type(null, "牛奶", true), s("com.android.chrome", e("@e1", "", editable = true, focused = true, placeholder = "搜索")))
        assertEquals(PhoneGuard.Verdict.Ok, search)
    }

    @Test fun identityFieldGoesToUser() {
        val id = PhoneGuard.check(MikaAction.Type("@e1", "x", false), s("com.x", e("@e1", "", editable = true, placeholder = "请输入身份证号")))
        assertTrue((id as PhoneGuard.Verdict.Handoff).reason.contains("证件号"))
        val card = PhoneGuard.check(MikaAction.Type("@e1", "x", false), s("com.x", e("@e1", "", editable = true, placeholder = "银行卡号")))
        assertTrue(card is PhoneGuard.Verdict.Handoff)
    }

    /** M62：「注册」不再有按钮词表（也不再记注册说明）；点按的风险只看模型报的 risk（见 MikaRiskTest）。 */
    @Test fun registerButtonIsJustATap() {
        val form = s("com.x", e("@e1", "提交注册"), e("@e2", "13812345678", editable = true), e("@e3", "", editable = true, secret = true))
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.check(MikaAction.Tap("@e1", null, null, "提交注册"), form))
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.checkWithRisk(MikaAction.Tap("@e1", null, null, "提交注册"), form, "none"))
    }

    /** bugs-0.3.9.2 A6：小米「Familiar 想要打开 拼多多」只有 拒绝 / 始终允许，任何点按都交给用户；别处的「始终允许」也不替点 */
    @Test fun systemConfirmDialogsAreHandedToUser() {
        val miui = s("com.miui.securitycenter", e("@e1", "拒绝"), e("@e2", "始终允许"))
        for (a in listOf(MikaAction.Tap("@e2", null, null, "始终允许"), MikaAction.Tap("@e1", null, null, "拒绝"), MikaAction.Tap(null, 500, 500, ""))) {
            val v = PhoneGuard.check(a, miui)
            assertTrue("$a", v is PhoneGuard.Verdict.Handoff)
            assertEquals("请在手机上选择是否授权，完成后点「好了」。", (v as PhoneGuard.Verdict.Handoff).reason)
        }
        assertTrue(PhoneGuard.check(MikaAction.Tap("@e1", null, null, ""), s("com.android.permissioncontroller", e("@e1", "仅在使用中允许"))) is PhoneGuard.Verdict.Handoff)
        assertTrue(PhoneGuard.check(MikaAction.Tap("@e1", null, null, "允许"), s("com.xunmeng.pinduoduo", e("@e1", "始终允许"))) is PhoneGuard.Verdict.Handoff)
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.check(MikaAction.Back, miui)) // 返回不建立授权，照常
        assertEquals(PhoneGuard.Verdict.Ok, PhoneGuard.check(MikaAction.Tap("@e1", null, null, "待收货"), s("com.xunmeng.pinduoduo", e("@e1", "待收货"))))
    }

    /** bugs-0.3.9.2 A10：审批卡上带屏幕上写好的评价正文和商品名 */
    @Test fun detailPutsTypedTextFirst() {
        val screen = s("com.xunmeng.pinduoduo",
            UiElement("@e1", "TextView", "猫抓板 瓦楞纸", 0, 0, listOf(0, 0, 1, 1), null, false, false, false),
            UiElement("@e2", "EditText", "宝贝很好，物流很快", 0, 0, listOf(0, 0, 1, 1), null, true, true, false),
            UiElement("@e3", "Button", "提交评价", 0, 0, listOf(0, 0, 1, 1), null, true, false, false),
            UiElement("@e4", "EditText", "请输入密码", 0, 0, listOf(0, 0, 1, 1), null, true, true, false, secret = true))
        val d = PhoneGuard.detail(screen)
        assertEquals("宝贝很好，物流很快\n猫抓板 瓦楞纸", d)
        assertTrue(PhoneGuard.detail(screen, max = 5).isEmpty())
    }
}
