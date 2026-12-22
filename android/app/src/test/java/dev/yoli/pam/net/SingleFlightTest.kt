// A7：聊天图片格在下载途中被重建（流式重组 / 列表回收）时，新格子要 join 到正在跑的下载，下完一起拿到结果；
// 不 join 的调用（文件卡连点）照旧被忽略；跑完 / 失败后再来的调用重新下载。
package dev.yoli.pam.net

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import java.util.concurrent.atomic.AtomicInteger

class SingleFlightTest {
    private fun waiter(log: MutableList<String>, tag: String) =
        SingleFlight.Waiter<String>({ log += "$tag:done:$it" }, { log += "$tag:error:${it.message}" })

    @Test fun rebuiltCellJoinsRunningDownloadAndGetsResult() {
        val f = SingleFlight<String, String>()
        val log = mutableListOf<String>()
        assertTrue(f.begin("art1", waiter(log, "old"), join = true))  // 第一个格子：真的去下
        assertFalse(f.begin("art1", waiter(log, "new"), join = true)) // 重建后的格子：不再下第二遍，但排进等待
        f.finish("art1").forEach { it.onDone("last_screen.jpg") }
        assertEquals(listOf("old:done:last_screen.jpg", "new:done:last_screen.jpg"), log)
        assertFalse(f.isRunning("art1"))
    }

    @Test fun joinedWaitersAlsoSeeFailure() {
        val f = SingleFlight<String, String>()
        val log = mutableListOf<String>()
        f.begin("art1", waiter(log, "a"), join = true)
        f.begin("art1", waiter(log, "b"), join = true)
        f.finish("art1").forEach { it.onError(IllegalStateException("net")) }
        assertEquals(listOf("a:error:net", "b:error:net"), log) // 失败也要通知到，格子显示「加载失败 · 重试」而不是一直加载
    }

    @Test fun nonJoiningCallerIsIgnoredWhileRunning() {
        val f = SingleFlight<String, String>()
        val log = mutableListOf<String>()
        f.begin("doc", waiter(log, "tap1"), join = false)
        assertFalse(f.begin("doc", waiter(log, "tap2"), join = false)) // 文件卡连点两下：不重复打开
        f.finish("doc").forEach { it.onDone("x") }
        assertEquals(listOf("tap1:done:x"), log)
    }

    @Test fun nextCallAfterFinishStartsAgain() {
        val f = SingleFlight<String, String>()
        val log = mutableListOf<String>()
        f.begin("art1", waiter(log, "a"), join = true)
        f.finish("art1")
        assertTrue(f.begin("art1", waiter(log, "retry"), join = true)) // 失败后点「重试」：重新下载
        assertTrue(f.begin("art2", waiter(log, "other"), join = true)) // 不同的图互不影响
        assertTrue(f.finish("nope").isEmpty())
    }

    // photos.save 的 fetchNow 与用户点开 / 后台预取同时下同一个产物时，必须并进同一次下载，不能再各写一份 .part
    @Test fun suspendCallerJoinsARunningDownloadInsteadOfStartingASecond(): Unit = runBlocking {
        val f = SingleFlight<String, String>()
        val log = mutableListOf<String>()
        val runs = AtomicInteger()
        f.begin("art1", waiter(log, "prefetch"), join = true) // 后台预取已经在下
        val saved = async { f.runOrJoin("art1") { runs.incrementAndGet(); "second-copy" } }
        yield()
        assertEquals("同一个产物不能并发下第二份", 0, runs.get())
        f.finish("art1").forEach { it.onDone("one-copy") }    // 预取下完
        assertEquals("one-copy", saved.await())
        assertEquals(0, runs.get())
        Unit
    }

    @Test fun suspendRunnerDeliversResultAndFailureToJoinedWaiters(): Unit = runBlocking {
        val f = SingleFlight<String, String>()
        val log = mutableListOf<String>()
        val inside = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val runner = async { f.runOrJoin("art1") { inside.complete(Unit); release.await(); "bytes" } }
        inside.await()
        assertFalse("跑着时再来的不重复开始", f.begin("art1", waiter(log, "tap"), join = true))
        release.complete(Unit)
        assertEquals("bytes", runner.await())
        assertEquals(listOf("tap:done:bytes"), log)
        // 失败：跑的人拿到异常，等着的人也收到；之后同一个键能重新来
        val release2 = CompletableDeferred<Unit>()
        // 子协程抛异常会连带取消 runBlocking 父作用域：用 runCatching 在 async 内接住，再由 await 取回
        val failing = async { runCatching { f.runOrJoin("art2") { release2.await(); throw IllegalStateException("net") } } }
        yield()
        assertFalse(f.begin("art2", waiter(log, "late"), join = true))
        release2.complete(Unit)
        val failure = failing.await().exceptionOrNull()
        assertTrue("跑的人应拿到异常", failure is IllegalStateException)
        assertEquals("net", failure?.message)
        assertEquals("late:error:net", log.last())
        assertFalse(f.isRunning("art2"))
        assertEquals("again", f.runOrJoin("art2") { "again" })
    }

    // 跑的人被取消（比如节点命令超时）：同时排队的挂起调用方不能跟着被取消，要接手把它下完
    @Test fun joinedSuspendCallerTakesOverWhenTheRunnerIsCancelled(): Unit = runBlocking {
        val f = SingleFlight<String, String>()
        val inside = CompletableDeferred<Unit>()
        val runner = async { f.runOrJoin("art1") { inside.complete(Unit); CompletableDeferred<Unit>().await(); "never" } }
        inside.await()
        val joined = async { f.runOrJoin("art1") { "taken-over" } }
        yield()
        runner.cancel()
        assertEquals("taken-over", joined.await())
        assertFalse(f.isRunning("art1"))
    }
}
