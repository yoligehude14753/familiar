// 「装完连上就能走引导，不被模型前置锁挡住」的 Android 侧证据（与 Web 同修，根因同一条：
// web/src/lib/onboarding.ts 的 gate 把 modelsUsable === true 硬锁成条件，新装完连上永远卡在 ModelGate）。
// 三组断言：
//   ① 已连上 + 没有可用模型 + 没完成 → 引导开（完整 3 步，且状态机真的会画 Guide 层）；
//   ② 未连上 / 访客页 / 已完成 → 引导不开（删掉的是模型那一条，不是把门全拆了）；
//   ③ 引导进行中界面优先渲染引导：模型门那张卡让位、引导层画在主框架之上且整屏不透明；
//      引导走完 / 跳过后模型门照旧出现 —— 它没被删掉，只是排在引导之后。
// 怎么跑（android 下）：./gradlew :app:testCnDebugUnitTest --tests 'dev.yoli.pam.ui.GuideWithoutModelTest'
// 需要：无（纯 JVM；不连 Core、不碰 adb）。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class GuideWithoutModelTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }
        .first { File(it, "android/app/src/main/res/values").exists() }

    private fun src(rel: String): String {
        val f = listOf(File(root, "android/app/src/main/$rel"), File("src/main/$rel"), File("app/src/main/$rel"))
            .firstOrNull { it.exists() } ?: error("找不到 $rel")
        return f.readText()
    }

    // ── ① 装完连上、还没配模型：引导照开 ────────────────────────────────────

    @Test fun freshInstallWithNoUsableModelStillGetsTheTour() {
        // 「装完 → 连上 → 还没配模型」这一刻的投影：三条门都满足，模型根本不在判据里
        val s = Guide.State(bound = true, guest = false, completed = false)
        assertTrue("这种状态必须挂引导（修的就是这一条）", Guide.gated(s))
        assertEquals("而且是完整 3 步", listOf(Guide.DATA_SOURCES, Guide.GOALS, Guide.CHAT), Guide.steps(s))
        // 真的会画出来：宿主按「步表非空」推一条 GuideResolved(true)，状态机进 ShowingGuide，画 Guide 层
        val phase = StartupOverlay.next(
            StartupOverlayPhase.CheckingGuide,
            StartupOverlayEvent.GuideResolved(Guide.steps(s).isNotEmpty()),
            keepAliveNeeded = true,
        )
        assertEquals("首读结论是「有步要走」→ 进引导阶段", StartupOverlayPhase.ShowingGuide, phase)
        assertEquals("这一阶段画的就是引导层", StartupOverlayLayer.Guide, StartupOverlay.layer(phase))
        // 引导自己能读的只有 answered / completed / 连接 / 访客四个事实：源码守卫，别把模型偷偷塞回来
        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        assertTrue("判据只有三条", "fun gated(s: State): Boolean = s.bound && !s.guest && !s.completed" in g)
        assertFalse("读引导状态不读 models.list", "\"models.list\"" in g)
    }

    // ── ② 未连上 / 访客页 / 已完成：引导不开 ───────────────────────────────

    @Test fun offlineGuestOrAlreadyDoneKeepsTheTourClosed() {
        val base = Guide.State(bound = true)
        assertEquals("没连上：一步都不走", emptyList<String>(), Guide.steps(base.copy(bound = false)))
        assertEquals("访客页：一步都不走", emptyList<String>(), Guide.steps(base.copy(guest = true)))
        assertEquals("完成过：一步都不走", emptyList<String>(), Guide.steps(base.copy(completed = true)))
        assertEquals("默认投影（最容易被误用的写法）什么都不满足", emptyList<String>(), Guide.steps(Guide.State()))
        // 这三种情况下宿主推的是 screens=false：状态机不进 ShowingGuide（保活 / 权限那一层接手）
        assertEquals(
            "没有步要走 → 不进引导阶段",
            StartupOverlayPhase.ShowingPermGuide,
            StartupOverlay.next(
                StartupOverlayPhase.CheckingGuide,
                StartupOverlayEvent.GuideResolved(Guide.steps(base.copy(bound = false)).isNotEmpty()),
                keepAliveNeeded = false,
            ),
        )
    }

    // ── ③ 引导进行中优先渲染，不被模型门盖住；走完再让模型门出现 ───────────────

    @Test fun guideOutranksTheModelGateWhileTouring() {
        // a) 谁先上屏：引导进行中模型门这张卡不画；引导收工后没有可用模型就照旧出卡（门没被藏掉）
        assertFalse("引导进行中：这张卡让位", ModelGate.cardVisible(gated = true, touring = true))
        assertTrue("引导走完 / 跳过后：照旧出卡", ModelGate.cardVisible(gated = true, touring = false))
        assertFalse("有可用模型时本来就没有这张卡", ModelGate.cardVisible(gated = false, touring = false))
        assertFalse("没到该出卡的时候，引导在不在都无所谓", ModelGate.cardVisible(gated = false, touring = true))
        // b) 硬闸门一点都不松：引导期间「这一轮发不出去」还是发不出去（让位的只是那张卡）
        assertTrue("没可用模型仍然拦发送", ModelGate.block(isMain = true, isGroup = false, connected = true, modulesOn = true, usable = false))
        // c) 结构上的优先级：引导层挂在 Scaffold 之后（同一个 Box 里更晚画 = 更靠上，模型门那张卡在它底下）
        val m = src("java/dev/yoli/pam/ui/MainScaffold.kt")
        val scaffoldAt = m.indexOf("Scaffold(")
        val hostAt = m.indexOf("StartupOverlayHost(vm, onGoChat = { openChat(null) })")
        assertTrue("主框架与首启宿主都在 MainScaffold 里", scaffoldAt >= 0 && hostAt >= 0)
        assertTrue("引导层画在主框架之后：模型门盖不住它", hostAt > scaffoldAt)
        val g = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")
        assertTrue("引导是整屏不透明的一层（底下的真实页面看不见）", "Modifier.fillMaxSize().background(Muse.bg)" in g)
        // d) 收尾之后模型门接手：ChatScreen 只是「引导期间不画卡」，gated 与发送拦截一个字没动
        val c = src("java/dev/yoli/pam/ui/ChatScreen.kt")
        assertTrue("卡片按 cardVisible 决定画不画", "if (ModelGate.cardVisible(gated = gated, touring = touring)) ModelGateCard()" in c)
        assertTrue("gated 仍由 ModelGate.block 判", "val gated = ModelGate.block(" in c)
        assertTrue("排队「现在就发」仍被 gated 拦", "sendNow = { id -> if (!gated) vm.queueSendNow(id) }" in c)
        assertTrue("引导状态来自 TourActive（收工即归 false）", "val touring by TourActive.on.collectAsState()" in c)
    }
}
