// 干什么：P0-1「首启覆盖层并发竞态」这一修的回归证据 —— 五屏引导 / 保活页 / 权限逐项引导这三层的先后，
// 由单一显式状态机 StartupOverlay 说了算，不再靠全局布尔互相让位。四组断言：
//   ① API 30（ShellChannel.supported()=false、没引导过）走完整条链：CheckingGuide → ShowingGuide →
//      ShowingKeepAlive → ShowingPermGuide → Ready；
//   ② API 34（有 shell 通道）跳过保活：CheckingGuide → ShowingGuide → ShowingPermGuide → Ready，
//      并且判据仍与 needsKeepAliveGuide 同一条（FirstOpenRouteTest 也守它）；
//   ③ 不变式「CheckingGuide 期间不得渲染任何覆盖层」：layer(CheckingGuide)=None，且保活 / 权限引导的迟到事件
//      推不动这一阶段 —— 竞态就是在这里被消灭的（以前保活页靠 Composition 顺序抢在首个 onboarding.state 之前弹）；
//   ④ 接线：主脚手架只挂 StartupOverlayHost 一个，三层覆盖层不再平级同时挂，全局单例清零。
// 怎么跑（android 下）：JAVA_HOME="…/jbr/Contents/Home" ./gradlew :app:testCnDebugUnitTest --tests 'dev.yoli.pam.ui.StartupOverlayTest'
// 需要：无（纯 JVM；不连 Core、不碰 adb、不读资源）。
package dev.yoli.pam.ui

import dev.yoli.pam.ui.StartupOverlayEvent.GuideClosed
import dev.yoli.pam.ui.StartupOverlayEvent.GuideResolved
import dev.yoli.pam.ui.StartupOverlayEvent.KeepAliveClosed
import dev.yoli.pam.ui.StartupOverlayEvent.PermGuideClosed
import dev.yoli.pam.ui.StartupOverlayEvent.ReplayRequested
import dev.yoli.pam.ui.StartupOverlayPhase.CheckingGuide
import dev.yoli.pam.ui.StartupOverlayPhase.Ready
import dev.yoli.pam.ui.StartupOverlayPhase.ShowingGuide
import dev.yoli.pam.ui.StartupOverlayPhase.ShowingKeepAlive
import dev.yoli.pam.ui.StartupOverlayPhase.ShowingPermGuide
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class StartupOverlayTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }
        .first { File(it, "android/app/src/main/res/values").exists() }

    private fun src(rel: String): String {
        val f = listOf(File(root, "android/app/src/main/$rel"), File("src/main/$rel"), File("app/src/main/$rel"))
            .firstOrNull { it.exists() } ?: error("找不到 $rel")
        return f.readText()
    }

    private fun step(phase: StartupOverlayPhase, event: StartupOverlayEvent, keepAlive: Boolean): StartupOverlayPhase =
        StartupOverlay.next(phase, event, keepAliveNeeded = keepAlive)

    /**
     * 旧实现那个全局单例的名字拼出来用，不写全：P0-1 的验收标准之一是
     * `grep -rn "<那个名字>" android/app/src` 必须为空，守卫代码本身也不该出现在那条 grep 里。
     * 拼出来的串一样能拦住它回来。
     */
    private val legacyGlobalFlag = "Guide" + "Showing"

    // ── ① API 30：经保活页那一条路（真机上「保活先出、五屏一屏未出」的那条） ──────────

    @Test fun android11RunsTheWholeChainThroughKeepAlive() {
        // API 30：没 shell 通道、也没引导过 → 引导之后还有保活这一层
        var p = step(CheckingGuide, GuideResolved(screens = true), keepAlive = true)
        assertEquals("先读到「有屏要问」才轮到五屏引导", ShowingGuide, p)
        p = step(p, GuideClosed, keepAlive = true)
        assertEquals("引导走完才出保活页（以前它抢在引导前面弹）", ShowingKeepAlive, p)
        p = step(p, KeepAliveClosed, keepAlive = true)
        assertEquals("保活点完才轮到权限逐项引导", ShowingPermGuide, p)
        p = step(p, PermGuideClosed, keepAlive = true)
        assertEquals("最后一层收工", Ready, p)
        assertEquals("收工之后一层都不画", StartupOverlayLayer.None, StartupOverlay.layer(p))
    }

    @Test fun keepAliveIsOnlyEnteredWhenTheCriterionSaysSo() {
        // 判据就是 needsKeepAliveGuide：API 30 且没引导过才进保活，其余直达权限引导
        assertTrue("11 及以下第一次要出", needsKeepAliveGuide(onboarded = false, shellSupported = false))
        assertFalse("12+ 有 shell 通道不占一屏", needsKeepAliveGuide(onboarded = false, shellSupported = true))
        assertFalse("引导过一次不再来", needsKeepAliveGuide(onboarded = true, shellSupported = false))
        assertEquals(ShowingKeepAlive, StartupOverlay.afterGuide(keepAliveNeeded = true))
        assertEquals(ShowingPermGuide, StartupOverlay.afterGuide(keepAliveNeeded = false))
    }

    // ── ② API 34：跳过保活页那一条路 ────────────────────────────────────────

    @Test fun android14SkipsKeepAliveEntirely() {
        var p = step(CheckingGuide, GuideResolved(screens = true), keepAlive = false)
        assertEquals(ShowingGuide, p)
        p = step(p, GuideClosed, keepAlive = false)
        assertEquals("API 31+ 有 shell 通道：引导之后直达权限逐项引导", ShowingPermGuide, p)
        p = step(p, PermGuideClosed, keepAlive = false)
        assertEquals(Ready, p)
        // 两条路的分叉只有一处：afterGuide 的判据，别处不许再各判一遍
        assertEquals(ShowingKeepAlive, step(ShowingGuide, GuideClosed, keepAlive = true))
        assertEquals(ShowingPermGuide, step(ShowingGuide, GuideClosed, keepAlive = false))
    }

    @Test fun nothingToAskGoesStraightToTheNextLayer() {
        // 旧核收起 / 别处已经完成：探针的结论是「没有引导可看」，同样沿表往下走
        assertEquals(ShowingKeepAlive, step(CheckingGuide, GuideResolved(screens = false), keepAlive = true))
        assertEquals(ShowingPermGuide, step(CheckingGuide, GuideResolved(screens = false), keepAlive = false))
        assertEquals(ShowingKeepAlive, step(CheckingGuide, GuideClosed, keepAlive = true))
        assertEquals(ShowingPermGuide, step(CheckingGuide, GuideClosed, keepAlive = false))
    }

    @Test fun screensCriterionComesFromTheGuideTable() {
        // 状态机只吃「有没有步要走」这一个布尔，它的来源是 Guide.steps（与 Web stepList 同一条判定表）
        val ready = Guide.State(bound = true)
        assertTrue("连上的核上：3 步都要看", Guide.steps(ready).isNotEmpty())
        assertTrue("已完成：一步都不看", Guide.steps(ready.copy(completed = true)).isEmpty())
        assertTrue("没连上：一步都不看", Guide.steps(ready.copy(bound = false)).isEmpty())
        assertTrue("访客页：一步都不看", Guide.steps(ready.copy(guest = true)).isEmpty())
        assertTrue("重看：completed 置回 false，仍算有步", Guide.steps(Guide.reopen(ready.copy(completed = true))).isNotEmpty())
    }

    // ── ③ 不变式：检查阶段一层都不画 ────────────────────────────────────────

    @Test fun checkingGuidePaintsNothing() {
        assertEquals("CheckingGuide 期间一层都不许画 —— 竞态就消灭在这条不变式上",
            StartupOverlayLayer.None, StartupOverlay.layer(CheckingGuide))
        assertEquals("收工之后同样一层不画", StartupOverlayLayer.None, StartupOverlay.layer(Ready))
        assertEquals(StartupOverlayLayer.Guide, StartupOverlay.layer(ShowingGuide))
        assertEquals(StartupOverlayLayer.KeepAlive, StartupOverlay.layer(ShowingKeepAlive))
        assertEquals(StartupOverlayLayer.PermGuide, StartupOverlay.layer(ShowingPermGuide))
        // 迟到的回调（上一层的按钮在它已经被换掉之后才回）推不动阶段
        for (keepAlive in listOf(true, false)) {
            assertEquals(CheckingGuide, step(CheckingGuide, KeepAliveClosed, keepAlive))
            assertEquals(CheckingGuide, step(CheckingGuide, PermGuideClosed, keepAlive))
            assertEquals("已经在收工了这一阶段也不再被推走", Ready, step(Ready, PermGuideClosed, keepAlive))
            assertEquals(Ready, step(Ready, KeepAliveClosed, keepAlive))
        }
        // 同一阶段只画一层：五个阶段逐条对得上，没有两个阶段画同一层
        val phases = StartupOverlayPhase.values()
        assertEquals("阶段就这五个", 5, phases.size)
        assertEquals(
            "每个阶段对应的层互不重叠（同一时刻只有一层）",
            listOf(StartupOverlayLayer.None, StartupOverlayLayer.Guide, StartupOverlayLayer.KeepAlive, StartupOverlayLayer.PermGuide, StartupOverlayLayer.None),
            phases.map { StartupOverlay.layer(it) },
        )
    }

    @Test fun replayCanReopenTheGuideAfterReady() {
        // 设置里「重新看一遍」：首启流程走完之后唯一能把引导叫回来的入口（§3 规则 3）
        assertEquals(ShowingGuide, step(Ready, ReplayRequested, keepAlive = true))
        assertEquals(ShowingGuide, step(ShowingPermGuide, ReplayRequested, keepAlive = false))
        // 落盘的请求在进程起来那一拍就读到：也要能进引导，不能被「还在读」卡住
        assertEquals(ShowingGuide, step(CheckingGuide, ReplayRequested, keepAlive = true))
        // 重看那一趟走完照样沿表往下走
        assertEquals(ShowingPermGuide, step(ShowingGuide, GuideClosed, keepAlive = false))
    }

    // ── ④ 接线：主脚手架只挂一个宿主，全局单例清零 ──────────────────────────

    @Test fun shellMountsOneHostOnly() {
        val m = src("java/dev/yoli/pam/ui/MainScaffold.kt")
        assertTrue("主脚手架只挂首启覆盖层宿主", "if (!loginLocked) StartupOverlayHost(vm, onGoChat = { openChat(null) })" in m)
        assertFalse("五屏引导不再平级挂一份", "FirstRunGuide(vm)" in m)
        assertFalse("保活页不再平级挂一份", "KeepAliveAfterGuide()" in m)
        assertFalse("权限逐项引导不再平级挂一份", "PermGuideHost()" in m)

        val h = src("java/dev/yoli/pam/ui/StartupOverlayHost.kt")
        assertTrue("按状态机画：同一时刻只有一层", "when (StartupOverlay.layer(phase))" in h)
        assertTrue("初始阶段是「还在读 onboarding.state」", "mutableStateOf(StartupOverlayPhase.CheckingGuide)" in h)
        assertTrue("引导收工交还阶段", "StartupOverlayEvent.GuideClosed" in h)
        assertTrue("保活点完交还阶段", "StartupOverlayEvent.KeepAliveClosed" in h)
        assertTrue("权限引导点完交还阶段", "StartupOverlayEvent.PermGuideClosed" in h)
        assertTrue("判据走 needsKeepAliveGuide（和路由那一处同一条）", "needsKeepAliveGuide(onboarded, shellSupported)" in h)
        assertTrue("读探针只发事件、自己不画", "private fun StartupGuideProbe(" in h)

        val k = src("java/dev/yoli/pam/ui/KeepAliveGuide.kt")
        assertTrue("保活页收工用回调交还", "fun KeepAliveAfterGuide(onDone: () -> Unit)" in k)
        assertTrue("点「完成」记 onboarded 再交还", "g.store.onboarded = true" in k && "onDone()" in k)

        val p = src("java/dev/yoli/pam/ui/PermGuideHost.kt")
        assertTrue("权限引导收工用回调交还", "fun PermGuideHost(onDone: () -> Unit)" in p)
        assertTrue("点「完成」/ 跳过后交还", "refreshed(); onDone()" in p)
        assertTrue("没有要问的也交还（别把阶段空挂在这一层）", "if (todo.isEmpty()) onDone()" in p)

        // 这一修的核心：全局可变单例彻底没有
        val all = listOf(
            "java/dev/yoli/pam/ui/MainScaffold.kt", "java/dev/yoli/pam/ui/StartupOverlayHost.kt",
            "java/dev/yoli/pam/ui/StartupOverlay.kt", "java/dev/yoli/pam/ui/FirstRunGuide.kt",
            "java/dev/yoli/pam/ui/KeepAliveGuide.kt", "java/dev/yoli/pam/ui/PermGuideHost.kt",
        ).joinToString("\n") { src(it) }
        assertFalse("全局布尔单例不许再出现（改由状态机收口）", legacyGlobalFlag in all)
        assertTrue("状态机是纯逻辑，不依赖 Android", "internal object StartupOverlay" in src("java/dev/yoli/pam/ui/StartupOverlay.kt"))
    }

    @Test fun stateMachineFileHasNoAndroidDependency() {
        val s = src("java/dev/yoli/pam/ui/StartupOverlay.kt")
        assertFalse("不许 import Android / Compose", "import android." in s || "import androidx." in s)
        assertFalse("不许碰 Context（本地化与读 Core 都在挂载层做）", "LocalContext" in s)
        assertFalse("不许依赖 Composable", "@Composable" in s)
        // 不靠 sleep / delay / LaunchedEffect 抢跑顺序
        assertFalse("没有 delay", "delay(" in s)
        assertFalse("没有 LaunchedEffect", "LaunchedEffect" in s)
    }
}
