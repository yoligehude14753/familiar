// 干什么：wave11/GONOGO ⑤ 的证据 —— 设置里「重新看一遍引导」真的走 Core 的 onboarding.reopen（真契约），
// 不再是「端上本地一次性重播 + dex 里零引用」的那套。四组断言：
//   ① reopen 成功路径：completed 由 Core 归 false、completed_at 清掉、answered 一条不少，成功之后仍然本地重播；
//   ② 旧 Core 回 unknown_method：保留端上本地降级（照旧重播），并 warn 一次（不是每次点都刷）；
//   ③ 幂等：1 s 内连点只发一次 reopen（它有副作用，不能并发写两遍），过了窗口才允许再发；
//   ④ 回放语义：reopen 之后是完整 3 步（v2 不做中途续播），answered 绝不被清空（清空 = 从头再来，违背契约）。
// 怎么跑（android 下）：JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home" \
//   ./gradlew :app:testCnDebugUnitTest --tests 'dev.yoli.pam.ui.GuideReopenWireTest'
// 需要：无（纯 JVM；不连 Core、不碰 adb、不读 Context —— Store / RPC / 时钟都是注入的）。
package dev.yoli.pam.ui

import dev.yoli.pam.net.OnboardingState
import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class GuideReopenWireTest {
    /** 假 Core：按 onboarding.reopen 的契约改状态（completed 归 false、completed_at 清掉、answered 不动），并记下调用次数 */
    private class FakeCore(
        var answered: List<String> = emptyList(),
        var completed: Boolean = false,
        /** 旧 Core：没有登记 onboarding.reopen */
        val noReopen: Boolean = false,
    ) {
        var reopenCalls = 0
        var completedAt: String? = null

        suspend fun reopen() {
            reopenCalls++
            if (noReopen) throw RpcException("unknown_method")
            completed = false
            completedAt = null
        }
    }

    /** SharedPreferences 的内存替身：本测试不碰 Context */
    private class MemStore(var v: Boolean = false) : GuideReplay.Store {
        override fun set(v: Boolean) { this.v = v }
    }

    // ── ① 成功路径：先 Core 的真契约，再本地重播 ──────────────────────────

    @Test
    fun reopenGoesToCoreFirstThenReplaysLocally() = runBlocking {
        val core = FakeCore(answered = listOf("naming", "connect", "model", "permissions"), completed = true)
        core.completedAt = "2026-12-13T05:20:11Z"
        val store = MemStore()
        val logs = mutableListOf<String>()

        val via = GuideReplay.request(store, { core.reopen() }, { m, _ -> logs += m }, GuideReplay.Clicks(), { 1_000L })

        assertEquals("走的是真契约（onboarding.reopen）", GuideReplay.Via.CORE, via)
        assertEquals("reopen 真的发了一次", 1, core.reopenCalls)
        assertFalse("completed 由 Core 归 false（不是端上自己编的）", core.completed)
        assertNull("completed_at 清掉", core.completedAt)
        assertEquals(
            "answered 一条不少（清空 = 从头再来，违背契约）",
            listOf("naming", "connect", "model", "permissions"), core.answered,
        )
        assertTrue("成功之后仍然本地重播（覆盖层重新打开）", store.v)
        assertTrue("成功路径不打降级日志", logs.isEmpty())
    }

    // ── ② 旧 Core：保留本地降级 + warn 一次 ─────────────────────────────

    @Test
    fun oldCoreFallsBackToLocalReplayAndWarnsOnce() = runBlocking {
        val core = FakeCore(completed = true, noReopen = true)
        val store = MemStore()
        val logs = mutableListOf<String>()
        val clicks = GuideReplay.Clicks()
        var t = 1_000L

        val via = GuideReplay.request(store, { core.reopen() }, { m, _ -> logs += m }, clicks, { t })

        assertEquals("旧 Core：端上本地降级", GuideReplay.Via.LOCAL, via)
        assertTrue("本地重播照旧生效（点了按钮不能没反应）", store.v)
        assertTrue("Core 的状态没被改：端上照旧靠标记忽略它的 completed", core.completed)
        assertEquals("降级要看得见：warn 一次", 1, logs.size)
        assertTrue("日志写明是旧 Core 兼容", logs[0].contains("onboarding.reopen") && logs[0].contains("unknown_method"))

        // 过了 1 s 窗口再点一次：仍然走降级（Core 每次都得问一遍），但不刷第二行同样的日志
        t += GuideReplay.MERGE_MS + 1
        assertEquals(GuideReplay.Via.LOCAL, GuideReplay.request(store, { core.reopen() }, { m, _ -> logs += m }, clicks, { t }))
        assertEquals("两次点击只 warn 过一次", 1, logs.size)
        assertEquals("每次真去问了（旧 Core 每次都只能降级）", 2, core.reopenCalls)
        assertTrue("降级之后仍然重播", store.v)
    }

    // ── ③ 幂等：1 s 内连点只发一次 reopen ───────────────────────────────

    @Test
    fun doubleTapSendsOneReopen() = runBlocking {
        val core = FakeCore(answered = listOf("naming"), completed = true)
        val store = MemStore()
        val clicks = GuideReplay.Clicks()
        var t = 5_000L

        val first = GuideReplay.request(store, { core.reopen() }, { _, _ -> }, clicks, { t })
        val second = GuideReplay.request(store, { core.reopen() }, { _, _ -> }, clicks, { t }) // 同一毫秒的第二下

        assertEquals(GuideReplay.Via.CORE, first)
        assertEquals("1 s 内的第二下被合并掉（不发第二次 reopen）", GuideReplay.Via.MERGED, second)
        assertEquals("连点两次只发一次 onboarding.reopen", 1, core.reopenCalls)

        t += GuideReplay.MERGE_MS + 1 // 过了窗口：用户真的又点了一次，该再发
        assertEquals(GuideReplay.Via.CORE, GuideReplay.request(store, { core.reopen() }, { _, _ -> }, clicks, { t }))
        assertEquals(2, core.reopenCalls)
    }

    // ── ④ 回放语义：reopen 之后是完整 3 步（v2 不做中途续播） ────────────

    @Test
    fun reopenedGuideStartsOverWithAllThreeSteps() {
        // Core 回包（onboarding.reopen）的形状：completed=false、completed_at=null、answered 原样保留
        val reply = OnboardingState.of(
            JsonObject(
                mapOf(
                    "version" to JsonPrimitive(2),
                    "answered" to JsonArray(listOf(JsonPrimitive("data_sources"))),
                    "completed" to JsonPrimitive(false),
                    "completed_at" to JsonNull,
                ),
            ),
        )
        assertFalse("reopen 之后 completed=false", reply.completed)
        assertEquals("answered 一条不少", listOf("data_sources"), reply.answered)
        val steps = Guide.steps(
            Guide.State(answered = reply.answered.toSet(), completed = reply.completed, bound = true),
        )
        assertEquals("重看是完整 3 步（v2 不做中途续播，与 Web 同口径）", listOf("data_sources", "goals", "chat"), steps)
        assertEquals("从第 1 步开始", Guide.DATA_SOURCES, steps.first())
    }
}
