// 工作流页的两处防护（ui/Workflows.kt）：列表 key 必须唯一（重复会让整页闪退）、同一个工作流同时只启动一次。
package dev.yoli.pam.ui

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WorkflowGuardsTest {
    @Test fun missingOrRepeatedIdsStillGiveUniqueKeys() {
        val ids = listOf("a", "a", null, null, "", "a#1", "a")
        val ks = uniqueKeys("s:", ids)
        assertEquals(ids.size, ks.size)
        assertEquals(ks.size, ks.toSet().size)
    }

    @Test fun uniqueIdsKeepTheirStableKeys() {
        assertEquals(listOf("r:x", "r:y", "r:z"), uniqueKeys("r:", listOf("x", "y", "z")))
    }

    @Test fun secondStartWhileFirstIsInFlightIsDropped() = runBlocking {
        val g = InFlight()
        val gate = CompletableDeferred<Unit>()
        var runs = 0
        val first = async { g.once("wf") { runs++; gate.await() } }
        kotlinx.coroutines.yield()
        assertFalse(g.once("wf") { runs++ })              // 连点第二下：不执行
        assertTrue(g.once("other") { runs++ })            // 别的工作流不受影响
        gate.complete(Unit)
        assertTrue(first.await())
        assertTrue(g.once("wf") { runs++ })               // 第一次结束后可以再启动
        assertEquals(3, runs)
    }

    @Test fun failureReleasesTheKey() = runBlocking {
        val g = InFlight()
        runCatching { g.once("wf") { error("boom") } }
        assertTrue(g.once("wf") { })
    }
}
