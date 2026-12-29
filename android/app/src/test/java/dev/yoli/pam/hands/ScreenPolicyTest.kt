package dev.yoli.pam.hands

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * 选屏策略（ScreenPolicy）：输入 = 后台屏能力 × 这个 App 能否在后台屏做 × 用户在不在用主屏 × 同意状态 × 任务类型，穷举；
 * 不变量：没有用户同意，永远不会静默落到用户亮着屏的主屏上。
 */
class ScreenPolicyTest {
    @get:org.junit.Rule val strings = PhoneTextRule()

    private fun all(): List<ScreenInput> = HelperState.values().flatMap { h -> listOf(false, true).flatMap { m ->
        UserState.values().flatMap { u -> Consent.values().flatMap { c -> TaskKind.values().map { k -> ScreenInput(h, m, u, c, k) } } } } }

    @Test fun virtualScreenWheneverItCanBeUsed() {
        for (i in all().filter { it.helper == HelperState.READY && !it.mainOnlyApp }) assertEquals(i.toString(), Decision.Virtual, ScreenPolicy.decide(i))
    }

    @Test fun neverSilentlyOnTheMainScreenWithoutConsentWhileTheUserHasTheScreenOn() {
        for (i in all()) {
            val d = ScreenPolicy.decide(i)
            if (d is Decision.Main && d.basis == MainBasis.AWAY) {
                assertEquals(i.toString(), UserState.AWAY, i.user)       // 只有灭屏 / 锁着
                assertEquals(i.toString(), TaskKind.NORMAL, i.kind)      // 付款类不在这条
                assertTrue(i.consent != Consent.GRANTED)
            }
            if (d is Decision.Main && d.basis == MainBasis.CONSENT) assertEquals(i.toString(), Consent.GRANTED, i.consent)
            if (i.consent == Consent.GRANTED && !(i.helper == HelperState.READY && !i.mainOnlyApp)) assertTrue(i.toString(), d is Decision.Main)
            if (d is Decision.Main) assertTrue(i.toString(), i.consent == Consent.GRANTED || i.user == UserState.AWAY)
        }
    }

    @Test fun noHelperWhileUserIsOnTheScreenAsksForConsentWithTheReason() {
        for (u in listOf(UserState.ACTIVE, UserState.SCREEN_ON_IDLE)) for (k in TaskKind.values()) {
            assertEquals(Decision.AskConsent(ScreenReason.NO_HELPER), ScreenPolicy.decide(ScreenInput(HelperState.NONE, false, u, Consent.NONE, k)))
            assertEquals(Decision.AskConsent(ScreenReason.DISPLAY_FAILED), ScreenPolicy.decide(ScreenInput(HelperState.DISPLAY_FAILED, false, u, Consent.NONE, k)))
            assertEquals(Decision.AskConsent(ScreenReason.MAIN_ONLY_APP), ScreenPolicy.decide(ScreenInput(HelperState.READY, true, u, Consent.NONE, k)))
        }
    }

    @Test fun theRealIncidentOldBehaviourIsNowAnAsk() {
        // 11-19：没有助手、用户亮屏放着一个 App 没碰（>2 分钟）→ 旧逻辑 idle=true 直接在主屏上做
        val i = ScreenInput(HelperState.NONE, false, UserState.SCREEN_ON_IDLE, Consent.NONE, TaskKind.NORMAL)
        assertEquals(Decision.AskConsent(ScreenReason.NO_HELPER), ScreenPolicy.decide(i))
    }

    @Test fun consentedRunsGoToTheMainScreen() {
        for (u in UserState.values()) for (k in TaskKind.values())
            assertEquals(Decision.Main(MainBasis.CONSENT, ScreenReason.NO_HELPER), ScreenPolicy.decide(ScreenInput(HelperState.NONE, false, u, Consent.GRANTED, k)))
    }

    @Test fun declinedIsRefusedUnlessThePhoneIsLockedAndItIsNotAPayment() {
        for (u in listOf(UserState.ACTIVE, UserState.SCREEN_ON_IDLE)) for (k in TaskKind.values())
            assertEquals(Decision.Refuse(ScreenReason.NO_HELPER), ScreenPolicy.decide(ScreenInput(HelperState.NONE, false, u, Consent.DECLINED, k)))
        assertEquals(Decision.Refuse(ScreenReason.NO_HELPER), ScreenPolicy.decide(ScreenInput(HelperState.NONE, false, UserState.AWAY, Consent.DECLINED, TaskKind.PAY)))
        assertEquals(Decision.Main(MainBasis.AWAY, ScreenReason.NO_HELPER), ScreenPolicy.decide(ScreenInput(HelperState.NONE, false, UserState.AWAY, Consent.DECLINED, TaskKind.NORMAL)))
    }

    @Test fun lockedPhoneRunsNormalTasksButPaymentsStillAsk() {
        assertEquals(Decision.Main(MainBasis.AWAY, ScreenReason.NO_HELPER), ScreenPolicy.decide(ScreenInput(HelperState.NONE, false, UserState.AWAY, Consent.NONE, TaskKind.NORMAL)))
        assertEquals(Decision.AskConsent(ScreenReason.NO_HELPER), ScreenPolicy.decide(ScreenInput(HelperState.NONE, false, UserState.AWAY, Consent.NONE, TaskKind.PAY)))
    }

    @Test fun reasonPrefersTheAppRestrictionThenTheFailure() {
        assertEquals(ScreenReason.MAIN_ONLY_APP, ScreenPolicy.reasonOf(ScreenInput(HelperState.NONE, true, UserState.ACTIVE, Consent.NONE, TaskKind.NORMAL)))
        assertEquals(ScreenReason.DISPLAY_FAILED, ScreenPolicy.reasonOf(ScreenInput(HelperState.DISPLAY_FAILED, false, UserState.ACTIVE, Consent.NONE, TaskKind.NORMAL)))
    }

    @Test fun userStateIsACoarseViewOfTheUnchangedPresenceDetection() {
        val t = 1_000_000L
        assertEquals(UserState.ACTIVE, ScreenPolicy.userState(true, false, t, t - 30_000))
        assertEquals(UserState.SCREEN_ON_IDLE, ScreenPolicy.userState(true, false, t, t - MainShare.IDLE_MS))
        assertEquals(UserState.AWAY, ScreenPolicy.userState(false, false, t, t))
        assertEquals(UserState.AWAY, ScreenPolicy.userState(true, true, t, t))
    }

    @Test fun consentAnswers() {
        assertEquals(Consent.GRANTED, ScreenPolicy.consentOf(MainShare.consentOptions.first()))
        assertEquals(Consent.DECLINED, ScreenPolicy.consentOf(MainShare.consentOptions.last()))
        assertEquals(Consent.NONE, ScreenPolicy.consentOf(null))
    }

    @Test fun intentBuyIsPayment() {
        assertEquals(TaskKind.PAY, TaskKind.of("buy"))
        assertEquals(TaskKind.NORMAL, TaskKind.of("browse"))
        assertEquals(TaskKind.NORMAL, TaskKind.of(null))
    }

    @Test fun everyDecisionHasAUserVisibleExplanationWithoutInternalTerms() {
        val banned = listOf("助手", "副屏", "虚拟屏", "shell", "配对码", "无线调试", "helper", "display", "adb", "foreground")
        for (r in ScreenReason.values()) for (t in listOf(ScreenPolicy.askText(r), ScreenPolicy.refuseText(r))) {
            banned.forEach { assertFalse("$t 含 $it", t.contains(it, ignoreCase = true)) }
            assertTrue(t.isNotBlank())
        }
    }

    // ── 主屏上每步前的闸：开始时凭灭屏上了主屏，用户回来用手机了先问，他不同意就停 ──
    @Test fun gateAsksWhenTheUserComesBackAndStopsOnNo() = runBlocking {
        var asked = 0
        val g = ScreenGate(ScreenReason.NO_HELPER, TaskKind.NORMAL, Consent.NONE) { asked++; MainShare.consentOptions.last() }
        assertNull(g.check(UserState.AWAY))
        assertEquals(0, asked)
        val stop = g.check(UserState.ACTIVE)
        assertEquals(ScreenPolicy.refuseText(ScreenReason.NO_HELPER), stop)
        assertEquals(1, asked)
        // 他说过不：再来就直接拒，不重复问
        assertEquals(ScreenPolicy.refuseText(ScreenReason.NO_HELPER), g.check(UserState.SCREEN_ON_IDLE))
        assertEquals(1, asked)
        assertNull(g.check(UserState.AWAY)) // 又锁屏了：普通任务可以接着做
    }

    @Test fun gateAsksOnceAndKeepsGoingAfterYes() = runBlocking {
        var asked = 0
        val g = ScreenGate(ScreenReason.DISPLAY_FAILED, TaskKind.NORMAL, Consent.NONE) { asked++; MainShare.consentOptions.first() }
        assertNull(g.check(UserState.ACTIVE))
        assertNull(g.check(UserState.ACTIVE))
        assertEquals(1, asked)
        assertEquals(Consent.GRANTED, g.consent)
    }

    @Test fun gateTreatsNoAnswerAsNoAndPaymentNeverRunsWithoutConsentEvenWhenLocked() = runBlocking {
        val g = ScreenGate(ScreenReason.NO_HELPER, TaskKind.PAY, Consent.DECLINED) { null }
        assertEquals(ScreenPolicy.refuseText(ScreenReason.NO_HELPER), g.check(UserState.AWAY))
        val g2 = ScreenGate(ScreenReason.NO_HELPER, TaskKind.NORMAL, Consent.NONE) { null }
        assertEquals(ScreenPolicy.refuseText(ScreenReason.NO_HELPER), g2.check(UserState.ACTIVE))
    }

    @Test fun displayFailureReevaluatesConsentBeforeUsingTheMainScreen() {
        val ready = ScreenInput(HelperState.READY, false, UserState.ACTIVE, Consent.NONE, TaskKind.NORMAL)
        assertEquals(Decision.Virtual, ScreenPolicy.decide(ready))
        val failed = ready.copy(helper = HelperState.DISPLAY_FAILED)
        assertEquals(Decision.AskConsent(ScreenReason.DISPLAY_FAILED), ScreenPolicy.decide(failed))
        assertEquals(Decision.Refuse(ScreenReason.DISPLAY_FAILED), ScreenPolicy.decide(failed.copy(consent = Consent.DECLINED)))
        assertEquals(Decision.Main(MainBasis.CONSENT, ScreenReason.DISPLAY_FAILED), ScreenPolicy.decide(failed.copy(consent = Consent.GRANTED)))
    }

    @Test fun toForegroundHasNoOtherCallers() {
        val callers = File("src/main/java/dev/yoli/pam").walkTopDown().filter { it.extension == "kt" && "toForeground(" in it.readText() }.map { it.name }.toSet()
        assertEquals(setOf("PhoneTask.kt", "PhoneTaskCommands.kt"), callers) // 定义处 + 唯一调用处
    }

    @Test fun agentScreenOpenHasOnlyTheKnownCallers() {
        val callers = File("src/main/java/dev/yoli/pam").walkTopDown().filter { it.extension == "kt" && "AgentScreen.open(" in it.readText() }.map { it.name }.toSet()
        assertEquals(setOf("PhoneTaskCommands.kt", "AppWatch.kt"), callers) // 后台巡视失败只报错、不回主屏
    }
}

class GlobalPhoneTaskTest {
    @get:org.junit.Rule val strings = PhoneTextRule("global")

    @Test fun promptsAndOptionsUseTheSameLanguage() {
        assertEquals(listOf("现在可以", "等我用完再做"), MainShare.consentOptions)
        val labels = MainShare.optionLabels(MainShare.consentOptions).map { phoneText(it) }
        assertEquals(listOf("Yes", "Later"), labels)
        assertEquals(Consent.GRANTED, ScreenPolicy.consentOf(labels.first()))
        assertEquals(Consent.DECLINED, ScreenPolicy.consentOf(labels.last()))
        assertTrue(MainShare.optionLabels(listOf("A", "B")).isEmpty())
        assertEquals(Consent.GRANTED, ScreenPolicy.consentOf(MainShare.consentOptions.first()))
        assertEquals(Consent.DECLINED, ScreenPolicy.consentOf(MainShare.consentOptions.last()))
        assertEquals(Consent.DECLINED, ScreenPolicy.consentOf(""))
        for (reason in ScreenReason.values()) {
            for (text in listOf(ScreenPolicy.askText(reason), ScreenPolicy.refuseText(reason))) {
                assertTrue(text.isNotBlank())
                assertFalse(Regex("[一-龥]").containsMatchIn(text))
            }
        }
        val why = ForegroundApps.Why("微信", learned = false)
        assertEquals("WeChat blocks screenshots and needs the main screen. May I use it now?", ScreenPolicy.askText(ScreenReason.MAIN_ONLY_APP, why))
    }

    @Test fun bothEnginesAskForTheSameSystemConfirmation() {
        val dialog = "com.android.permissioncontroller"
        val tap = dev.yoli.pam.hands.mika.MikaAction.Tap(null, 100, 100, "Allow")
        val snap = dev.yoli.pam.hands.mika.ScreenSnapshot("s", dialog, emptyList(), 1080, 2400)
        val expected = "Choose whether to allow the request on your phone, then tap Done."
        assertEquals(PhoneGuard.Verdict.Handoff(expected), PhoneGuard.check(tap, snap))
        assertEquals(expected, dev.yoli.pam.hands.vision.VisionSafety.systemConfirm(tap, dialog))
    }
}
