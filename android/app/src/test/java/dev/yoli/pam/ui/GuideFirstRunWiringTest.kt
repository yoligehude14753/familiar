// 干什么：wave12「全新核上五屏引导真的出现」这一修的回归证据（Android 端接线）。四组断言：
//   ① 第 1 屏不再被静默吞掉：`NamingSilent` 握手时不能无条件 naming.set —— 引导还没收尾就先别标 naming_asked（纯逻辑 + 源码守卫）；
//   ② 引导不被权限逐项引导抢在前面：三层覆盖层由状态机（StartupOverlay）串起来，同一拍只画一层；
//   ③ 首读失败不再一锤定音：GIVE_UP 之后同一条连接上退避重试（源码守卫：Guide.SOFT_RETRY / delay / soft 计数）；
//   ④ 保活页排在五屏引导之后，且不再占 MainActivity 的路由（以前它排在主框架之前，把引导整个挡在外面）。
// 怎么跑（android 下）：JAVA_HOME="…/jbr/Contents/Home" ./gradlew :app:testCnDebugUnitTest --tests 'dev.yoli.pam.ui.GuideFirstRunWiringTest'
// 需要：无（纯 JVM；不连 Core、不碰 adb）。
package dev.yoli.pam.ui

import dev.yoli.pam.net.OnboardingState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class GuideFirstRunWiringTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }
        .first { File(it, "android/app/src/main/res/values").exists() }

    /** 旧实现那个全局单例的名字拼出来用（验收要求 grep 该名字必须为空，守卫代码自己也不进那条 grep） */
    private val legacyGlobalFlag = "Guide" + "Showing"

    private fun src(rel: String): String {
        val f = listOf(File(root, "android/app/src/main/$rel"), File("src/main/$rel"), File("app/src/main/$rel"))
            .firstOrNull { it.exists() } ?: error("找不到 $rel")
        return f.readText()
    }

    // ── ① 引导还没收尾时，静默标记必须让路（否则第 1 屏永远不出） ──────────────

    @Test fun namingSilentWaitsForTheGuide() {
        // 导览还没收尾（completed=false）：不许静默标 —— 任何一次提前写 naming_asked 都会让首启看到不一致的投影
        assertFalse("导览没走完时不能先标 naming_asked", NamingSilent.shouldMark(OnboardingState()))
        // 只看了前两步（还在导览中途）：仍然等它收尾
        assertFalse(
            "还在导览中途就不标",
            NamingSilent.shouldMark(OnboardingState(answered = listOf(Guide.DATA_SOURCES, Guide.GOALS))),
        )
        // 导览走完了（completed）：照旧静默标，之后各端都不再问
        assertTrue("导览收尾后可以静默标", NamingSilent.shouldMark(OnboardingState(completed = true)))
        // 旧 Core 没 onboarding.method（读出来是 null）：保持旧行为，照旧标
        assertTrue("旧 Core 保持原样", NamingSilent.shouldMark(null))
    }

    @Test fun namingSilentConsultsOnboardingBeforeMarking() {
        val s = src("java/dev/yoli/pam/ui/NamingSettings.kt")
        assertTrue("静默标记要先读 onboarding.state", "OnboardingApi(g.client).state()" in s)
        assertTrue("按 shouldMark 决定", "shouldMark(st)" in s)
        assertTrue("让路时要留一行日志", "\"guide\"" in s)
        // 顺序守卫：先判 shouldMark 再发 naming.set
        val i = s.indexOf("shouldMark(st)")
        val j = s.indexOf("\"naming.set\"")
        assertTrue("shouldMark 必须在 naming.set 之前", i in 0 until j)
    }

    // ── ② 引导的先后：引导在问就不要权限逐项引导抢弹 ─────────────────────────

    @Test fun permissionGuideYieldsToTheFirstRunGuide() {
        // P0-1 之后不再靠一个全局布尔让位：三层挂在同一个宿主里，先后由 StartupOverlay 的转移表定
        // （转移表逐条由 StartupOverlayTest 守）。这里只守「只有一个挂载点」+「三条分支不可能同拍都走」。
        val m = src("java/dev/yoli/pam/ui/MainScaffold.kt")
        assertTrue("首启覆盖层只有一个挂载点", "if (!loginLocked) StartupOverlayHost(vm, onGoChat = { openChat(null) })" in m)
        assertFalse("三层不再平级同时挂", "PermGuideHost()" in m || "FirstRunGuide(vm)" in m || "KeepAliveAfterGuide()" in m)

        val h = src("java/dev/yoli/pam/ui/StartupOverlayHost.kt")
        val guideAt = h.indexOf("StartupOverlayLayer.Guide -> FirstRunGuide(")
        val keepAt = h.indexOf("StartupOverlayLayer.KeepAlive -> KeepAliveAfterGuide")
        val permAt = h.indexOf("StartupOverlayLayer.PermGuide -> PermGuideHost")
        assertTrue("三条分支都接在状态机上，同一拍只走一条", guideAt >= 0 && keepAt in (guideAt + 1) until permAt)
        assertEquals("CheckingGuide 期间不画任何覆盖层", StartupOverlayLayer.None, StartupOverlay.layer(StartupOverlayPhase.CheckingGuide))

        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        assertTrue("引导收工用回调交还阶段", "onClosed: () -> Unit" in g && "onClosed()" in g)
        assertFalse("不再自己按住全局单例", legacyGlobalFlag in g)
    }

    // ── ③ 首读失败不再一锤定音 ─────────────────────────────────────────────

    @Test fun firstReadRetriesWithBackoffInsteadOfGivingUpForever() {
        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        val h = src("java/dev/yoli/pam/ui/StartupOverlayHost.kt")
        assertTrue("软重试预算", "const val SOFT_RETRY" in g)
        assertTrue("退避间隔", "const val SOFT_BACKOFF_MS" in g)
        // 读的那一段（含退避与分类）搬进了 StartupGuideProbe：转移判据是纯逻辑，读 Core 必须离 Composable 近
        assertTrue("GIVE_UP 之后要真的等一等再读", "delay(Guide.SOFT_BACKOFF_MS * n)" in h)
        assertTrue("退避计数随连接清零", "remember(conn) { mutableIntStateOf(0) }" in h)
        assertTrue("读成功清零", "soft = 0" in h)
        // 安静那一类直接收起、不许重试（旧 Core 兼容不动）
        assertTrue("旧 Core 安静收起、交给下一层", "AppLog.i(\"guide\"" in h && h.contains("onClosed()"))
    }

    // ── ④ 自己那一笔 answered 的回声不许把屏序号打回 1/5 ─────────────────────

    @Test fun ownAnswerEchoDoesNotRenumberTheRound() {
        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        // 原断言钉的是 "u.answered.toSet() == state.answered"（集合完全相等）。P1-1 里那正是 bug：
        // 回声会滞后一拍（先看完第 1 步、再看第 2 步，第 1 步的信才到），本地集合永远比它大 → 判不出回声
        // → 被当成「别的设备动了进度」→ 重算列表 + idx 归零 → 看过的那一步重出。现在钉的是单调判据。
        // 行为证据在 GuideHardeningTest.staleEchoNeverReopensASeenStep。
        assertTrue("回声判定走单调判据（Guide.update）",
            "Guide.update(state.answered, u.answered.toSet(), u.completed, replay)" in g)
        assertTrue("回声不动这一轮", "Guide.Update.ECHO -> Unit" in g)
        // 一轮的列表在挂上来那一刻按 initial 定下来，只有「别的设备真的往前答了」才重读重算 —— 走完一步不重算
        // （P0-1 之后 rev 这个计数器没了：读结论归探针，屏序归这一层，一条事件只干一件事）
        assertTrue("列表进来时定下来（步序走 rememberSaveable，跨重建恢复）", "val round = remember { GuideRound(tourOrderOf(savedOrder), savedIdx) }" in g)
        assertTrue("只有外部进度才重算列表", "round.realign(Guide.steps(fresh))" in g)
        assertTrue("对齐尽量停在原来那一步（不回到第 1 步）", "fun realign(fresh: List<String>)" in g)
        // 序号按这一轮的列表算：第 2 步是 2/3，不是又回到 1/3
        val round = Guide.steps(Guide.State(bound = true))
        assertEquals(2, Guide.stepNo(round, Guide.GOALS))
        assertEquals(3, Guide.stepNo(round, Guide.CHAT))
    }

    // ── ⑤ 保活页排在引导之后，且不再占路由 ───────────────────────────────────

    @Test fun keepAliveComesAfterTheTour() {
        // P0-1：先后不再靠 Composition 顺序，而是状态机里的 ShowingGuide → ShowingKeepAlive
        assertEquals("保活页排在五屏引导之后", StartupOverlayPhase.ShowingKeepAlive,
            StartupOverlay.next(StartupOverlayPhase.ShowingGuide, StartupOverlayEvent.GuideClosed, keepAliveNeeded = true))
        assertEquals("API 12+ 直达权限引导", StartupOverlayPhase.ShowingPermGuide,
            StartupOverlay.next(StartupOverlayPhase.ShowingGuide, StartupOverlayEvent.GuideClosed, keepAliveNeeded = false))

        val a = src("java/dev/yoli/pam/MainActivity.kt")
        assertFalse("保活不再是一条排在主框架之前的独立路由", "Route.KeepAlive" in a)
        assertFalse("路由表里没有保活", "enum class Route { KeepAlive" in a)
        assertTrue("首屏之后一律进统一 WebView 主框架", "Route.FirstOpen -> ShellWebHost(firstOpen = true" in a)
        assertFalse("旧 Compose 主框架不再从 MainActivity 路由", "MainScaffold(openRequests)" in a)

        val k = src("java/dev/yoli/pam/ui/KeepAliveGuide.kt")
        assertTrue("保活门在 ui 层，收工用回调交还阶段", "fun KeepAliveAfterGuide(onDone: () -> Unit)" in k)
        assertTrue("只连上才出（连接遮罩负责没连上的情况）", "conn !is dev.yoli.pam.net.ConnState.Connected" in k)
        assertTrue("完成就记 onboarded", "g.store.onboarded = true" in k)
        // 判定规则不变：Android 12+ / 配过 shell 通道不出
        assertEquals("12+ 不单独占一屏", false, needsKeepAliveGuide(onboarded = false, shellSupported = true))
        assertEquals("引导过一次不再来", false, needsKeepAliveGuide(onboarded = true, shellSupported = false))
        assertEquals("11 及以下第一次要出", true, needsKeepAliveGuide(onboarded = false, shellSupported = false))
    }
}
