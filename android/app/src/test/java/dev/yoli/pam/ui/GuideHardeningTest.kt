// 干什么：导览加固（guide-audit 的 G3 / ③ / ⑥ / ⑨ + P1-1）在 Android 侧的 v2 证据。五组断言：
//   ① G3 首读失败分类：只有「旧 Core 没这个方法 / 模块关了 / 版本对不上」安静；断线 / 超时一律留痕，并在重连后自动重试一次（只一次）；
//   ①' 版本容错（lead 裁决 §7.3）：Core 回 v1 或 bad_request 时静默不挂导览 —— 不白屏、不弹错、不留脏态；
//   ② ③ 断点续：看完一步 → 被杀 → 重开从下一步继续（端上判定只吃 Core 的 answered）；
//   ③ ⑨ 重新看一遍：completed 置回 false、answered 保留；
//   ⑦ P1-1：回声判据必须单调（「集合完全相等」判不出滞后一拍的旧回声）。
// 怎么跑（android 下）：JAVA_HOME="…/jbr/Contents/Home" ./gradlew :app:testCnDebugUnitTest --tests 'dev.yoli.pam.ui.GuideHardeningTest'
// 需要：无（纯 JVM；不连 Core、不碰 adb）。
package dev.yoli.pam.ui

import dev.yoli.pam.net.OnboardingState
import dev.yoli.pam.net.RpcException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.io.IOException
import javax.xml.parsers.DocumentBuilderFactory

class GuideHardeningTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }
        .first { File(it, "android/app/src/main/res/values").exists() }

    private fun src(rel: String): String {
        val f = listOf(File(root, "android/app/src/main/$rel"), File("src/main/$rel"), File("app/src/main/$rel"))
            .firstOrNull { it.exists() } ?: error("找不到 $rel")
        return f.readText()
    }

    private fun guide() = src("java/dev/yoli/pam/ui/FirstRunGuide.kt")

    private fun stringKeys(rel: String): Set<String> {
        val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(File(root, rel)).getElementsByTagName("string")
        return (0 until nodes.length).map { nodes.item(it).attributes.getNamedItem("name").nodeValue }.toSet()
    }

    /** 门禁全满足的投影（已连上 Core + 非访客页 + 没完成；模型不是门禁输入） */
    private fun ready(
        answered: Set<String> = emptySet(),
        completed: Boolean = false,
    ) = Guide.State(answered = answered, completed = completed, bound = true)

    // ── ① G3：首读失败分类 ──────────────────────────────────────────────

    @Test fun onlyOldCoreOrDisabledModuleIsQuiet() {
        // 安静的那一组：旧 Core 没登记方法 / 模块被关（与 Web lib/onboarding.ts 的 noOnboarding 同一组）
        for (code in listOf("unknown_method", "method_not_found", "not_implemented", "not_supported", "module_disabled")) {
            assertTrue("$code 应该安静收起", Guide.quiet(RpcException(code)))
        }
        // 其余都是「读失败」：断线 / 超时 / 5xx —— 必须留痕并重试
        for (code in listOf("timeout", "overloaded", "too_large", "internal")) {
            assertFalse("$code 不该被当成「这层不存在」", Guide.quiet(RpcException(code)))
        }
        assertFalse("断网（IOException）不是安静退出", Guide.quiet(IOException("unreachable")))
        assertFalse("null 也不算安静", Guide.quiet(null))
        // 具体归类
        assertEquals(Guide.Read.UNAVAILABLE, Guide.ReadPolicy().onFailure(RpcException("unknown_method")))
        assertEquals(Guide.Read.UNAVAILABLE, Guide.ReadPolicy().onFailure(RpcException("module_disabled")))
        assertEquals(Guide.Read.RETRY, Guide.ReadPolicy().onFailure(RpcException("timeout")))
        assertEquals(Guide.Read.RETRY, Guide.ReadPolicy().onFailure(IOException("connection reset")))
    }

    // ── ①' 版本容错（lead 裁决 §7.3）────────────────────────────────────

    @Test fun versionMismatchIsQuietAndNeverMountsTheTour() {
        // Core 还是 v1：回包 version=1 → 端上认的版本对不上 → 不挂导览
        assertFalse("v1 的投影不许挂 v2 的导览", Guide.supportsTour(1))
        assertFalse("别的版本也不认", Guide.supportsTour(3))
        assertFalse("没有 version 字段（极旧 Core）也不认", Guide.supportsTour(null))
        assertTrue("v2 才挂", Guide.supportsTour(2))
        assertEquals("回包版本要真的读出来", 1, OnboardingState.of(kotlinx.serialization.json.Json.parseToJsonElement(
            """{"version":1,"answered":[],"completed":false,"completed_at":null}""",
        ).let { it as kotlinx.serialization.json.JsonObject }).version)
        // v1 Core 收到 version=2 可能直接回 bad_request / unsupported_version：这三种码都必须安静（不白屏、不弹错）
        for (code in listOf("bad_request", "unsupported_version", "version_mismatch")) {
            assertTrue("$code 要安静收起（版本容错）", Guide.quiet(RpcException(code)))
            assertEquals(Guide.Read.UNAVAILABLE, Guide.ReadPolicy().onFailure(RpcException(code)))
        }
        // 源码守卫：读状态那一段真的按版本判过，且抛的是安静类错误码
        val g = guide()
        assertTrue("guideState 读回包版本", "Guide.supportsTour(st.version)" in g)
        assertTrue("版本不对抛安静错误码", "RpcException(\"unsupported_version\")" in g)
    }

    @Test fun retryOncePerConnectionThenGiveUp() {
        val p = Guide.ReadPolicy()
        assertEquals("第一次失败：自动重试一次", Guide.Read.RETRY, p.onFailure(RpcException("timeout")))
        assertEquals(1, p.attempts)
        assertEquals("同一连接里不再无限重试", Guide.Read.GIVE_UP, p.onFailure(RpcException("timeout")))
        assertEquals(Guide.Read.GIVE_UP, p.onFailure(IOException("still down")))
        p.onConnected() // 重连成功：预算清零，下一条连接还能再补一次
        assertEquals(0, p.attempts)
        assertEquals(Guide.Read.RETRY, p.onFailure(RpcException("timeout")))
        // 安静这一类不消耗预算、也不触发重试
        val q = Guide.ReadPolicy()
        assertEquals(Guide.Read.UNAVAILABLE, q.onFailure(RpcException("unknown_method")))
        assertEquals("安静退出不算一次重试", 0, q.attempts)
    }

    // ── ② ③ 断点续：看完第 1 步 → 被杀 → 重开从第 2 步 ──────────────────

    @Test fun answerIsRecordedButTheTourRestartsFromTheFirstStep() {
        var s = ready()
        assertEquals(listOf("data_sources", "goals", "chat"), Guide.steps(s))
        s = Guide.afterAnswer(s, Guide.DATA_SOURCES) // 进入第 1 步就落了状态（lead 裁决 §7.4）
        assertEquals(setOf(Guide.DATA_SOURCES), s.answered)
        s = Guide.afterAnswer(s, Guide.GOALS)
        assertEquals(setOf(Guide.DATA_SOURCES, Guide.GOALS), s.answered)
        // 「进程被杀」：answered 已经写进 Core，但 v2 **不做中途续播** —— 重开（completed 还没写）还是完整 3 步、从第 1 步来
        val reopened = ready(answered = s.answered)
        assertEquals(listOf("data_sources", "goals", "chat"), Guide.steps(reopened))
        assertEquals("重开从第 1 步开始，不半路续播", Guide.DATA_SOURCES, Guide.steps(reopened).first())
        assertEquals(1, Guide.stepNo(Guide.steps(reopened), Guide.DATA_SOURCES))
        // chat 不写 answered：completed 只由 onboarding.complete 写
        assertEquals(s.answered, Guide.afterAnswer(s, Guide.CHAT).answered)
    }

    // ── ③ ⑨ 重新看一遍：completed 的反向语义 ────────────────────────────

    @Test fun replayClearsCompletedAndKeepsAnswered() {
        val all = setOf(Guide.DATA_SOURCES, Guide.GOALS)
        val done = ready(answered = all, completed = true)
        assertTrue("completed 之后一步都不出", Guide.steps(done).isEmpty())
        val reopened = Guide.reopen(done)
        assertFalse("completed 置回 false", reopened.completed)
        assertEquals("answered 一条不少（清空 = 从头再来，违背契约）", all, reopened.answered)
        assertEquals("重看是完整 3 步，从第 1 步来（与 Web 同口径）", listOf("data_sources", "goals", "chat"), Guide.steps(reopened))
    }

    // ── ⑦ P1-1：回声判据必须单调（「集合完全相等」判不出滞后一拍的旧回声）────

    @Test fun staleEchoNeverReopensASeenStep() {
        // 连看两步，第 1 步的回声在走完第 2 步之后才到
        var s = ready()
        val round = GuideRound(Guide.steps(s))
        assertEquals(Guide.DATA_SOURCES, round.current)

        s = Guide.afterAnswer(s, Guide.DATA_SOURCES)
        assertFalse("后面还有步", round.next())
        assertEquals(Guide.GOALS, round.current)
        // Core 为第 1 步发的那条事件带的是那一刻的快照：只有 data_sources
        val staleEcho = setOf(Guide.DATA_SOURCES)

        s = Guide.afterAnswer(s, Guide.GOALS)
        assertFalse("后面还有步", round.next())
        assertEquals(Guide.CHAT, round.current)

        // 旧回声现在才到：本地 {data_sources, goals}，它只带 {data_sources}
        assertNotEquals("滞后一拍的回声和本地集合永远不相等 —— 旧判据在这里就失效", s.answered, staleEcho)
        assertEquals("单调判据：Core 没带来本端不知道的步 = 回声",
            Guide.Update.ECHO, Guide.update(s.answered, staleEcho, completed = false, replay = false))

        // 回声不动这一轮：第 1 步不重出、列表不重算、游标不归零
        assertEquals("看过的那一步不许重出", Guide.CHAT, round.current)
        assertEquals("这一轮的 3 步一条不少", listOf("data_sources", "goals", "chat"), round.steps)
        assertEquals("进度还是 3/3，不是又回到 1/3", 3, Guide.stepNo(round.steps, round.current!!))
        assertTrue("「上一步」还在（idx 没被打回 0）", round.idx > 0)
    }

    @Test fun echoJudgeIsMonotonicForOutOfOrderEvents() {
        val local = setOf(Guide.DATA_SOURCES, Guide.GOALS)
        for (incoming in listOf(setOf(Guide.DATA_SOURCES), setOf(Guide.GOALS), local, emptySet<String>())) {
            assertEquals("incoming=$incoming 只是自己那几步的回声",
                Guide.Update.ECHO, Guide.update(local, incoming, completed = false, replay = false))
        }
        assertEquals("别的设备看了最后一步：重读对齐",
            Guide.Update.REALIGN, Guide.update(local, setOf(Guide.DATA_SOURCES, Guide.CHAT), completed = false, replay = false))
        assertEquals("completed 立刻收起",
            Guide.Update.CLOSE, Guide.update(local, local, completed = true, replay = false))
        assertEquals("「重新看一遍」这一趟不因为别处 completed 而收起",
            Guide.Update.ECHO, Guide.update(local, local, completed = true, replay = true))
    }

    @Test fun realignKeepsTheStepTheUserIsOn() {
        val round = GuideRound(Guide.steps(ready()))
        assertEquals(Guide.DATA_SOURCES, round.current)
        round.realign(listOf(Guide.GOALS, Guide.CHAT))
        assertEquals("当前这一步还在新列表里 → 对齐到它的新位置", Guide.GOALS, round.current)
        round.realign(listOf(Guide.CHAT))
        assertEquals(Guide.CHAT, round.current)
        round.clear()
        assertNull("这一轮已收工", round.current)
        assertFalse("迟到的推进不认", round.next())
    }

    // ── ① 首读失败必须留痕 + 重试 ────────────────────────────────────────

    @Test fun firstReadFailuresAreLoggedAndRetried() {
        val h = src("java/dev/yoli/pam/ui/StartupOverlayHost.kt")
        assertTrue("读失败走既有日志工具（AppLog）", "AppLog.w(\"guide\"" in h)
        assertTrue("安静收起也留一行日志", "AppLog.i(\"guide\"" in h)
        assertTrue("重试预算按连接算", "Guide.ReadPolicy()" in h && "policy.onFailure(" in h)
        assertTrue("重连成功清零预算", "policy.onConnected()" in h)
        assertTrue("重试由 effect key 触发（重连 / 重试 / 重看 / 退避计数）", "LaunchedEffect(conn, attempt, replays, soft)" in h)
        assertFalse("不再把一切失败吞成 null", "runCatching { guideState(g) }.getOrNull()" in h)
        assertTrue("读失败分开处理", "Guide.Read.UNAVAILABLE" in h && "Guide.Read.RETRY" in h && "Guide.Read.GIVE_UP" in h)
    }

    // ── ⑨ 设置里「重新看一遍引导」入口 ──────────────────────────────────

    @Test fun settingsHasShowIntroAgainEntry() {
        val settings = src("java/dev/yoli/pam/ui/SettingsScreen.kt")
        assertTrue("设置 › 关于 里点了就发重看请求（带上 Core client）", "GuideReplay.request(ctx, g.client)" in settings)
        assertTrue("按钮文案照资源键", "R.string.guide_replay" in settings)
        val s = guide()
        val h = src("java/dev/yoli/pam/ui/StartupOverlayHost.kt")
        assertTrue("覆盖层订阅重看请求", "GuideReplay.pending.collectAsStateWithLifecycle()" in h)
        assertTrue("重看时把 completed 当 false", "Guide.reopen(" in h)
        assertTrue("重看这一趟走完就清掉请求", "GuideReplay.consume(ctx)" in h)
        assertTrue("落盘一次，杀进程也还算数", "SharedPreferences" in s || "getSharedPreferences" in s)
        // ⑤ 真契约：设置里点重看先让 Core 把 completed 置回 false（onboarding.reopen），成功后再本地重播
        val api = src("java/dev/yoli/pam/net/OnboardingApi.kt")
        assertTrue("OnboardingApi 真的发了 onboarding.reopen", "\"onboarding.reopen\"" in api && "suspend fun reopen()" in api)
        assertTrue("GuideReplay 走 OnboardingApi.reopen", "OnboardingApi(client).reopen()" in s)
        assertTrue("旧 Core 的降级分支在（Guide.quiet + AppLog.w）", "Guide.quiet(e)" in s && "AppLog.w(\"guide\"" in s)
        assertTrue("1 s 内连点合并（它有副作用）", "MERGE_MS" in s && "Clicks(" in s)
        // 文案两个语言都在（zh / en 键一一对应）
        val zh = stringKeys("android/app/src/main/res/values/strings_guide.xml")
        val en = stringKeys("android/app/src/global/res/values/strings_guide.xml")
        for (k in listOf("guide_replay", "guide_replay_hint", "guide_replay_desc")) {
            assertTrue("缺中文 $k", k in zh)
            assertTrue("缺英文 $k", k in en)
        }
    }
}
