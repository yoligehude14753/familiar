package dev.yoli.pam

import kotlinx.serialization.json.Json
import dev.yoli.pam.ui.Delegated
import dev.yoli.pam.ui.DelegatedItem
import dev.yoli.pam.ui.Elapsed
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DelegatedTest {
    private fun parse(s: String) = Json.parseToJsonElement(s) as JsonObject

    @Test fun listParsesRowsAndViewIds() {
        val r = parse("""{"items":[{"kind":"subagent","key":"a1","title":"查天气","started_at":1000,"state":"running","view":{"session_id":"s9"}},
            {"kind":"workflow","key":"w1","title":"","started_at":null,"state":"queued","view":{"run_id":"r1"}},{"title":"缺 kind"}]}""")
        val xs = DelegatedItem.list(r)
        assertEquals(2, xs.size)
        assertEquals("subagent:a1", xs[0].id)
        assertEquals("s9", xs[0].sessionId)
        assertEquals("r1", xs[1].runId)
        assertNull(xs[1].startedMs)
    }

    @Test fun elapsedAndQueuedHasNoTime() {
        val t0 = 1_000_000L
        val x = DelegatedItem("command", "p1", "ls", t0, "running")
        assertEquals(Elapsed.Mins(0), Delegated.elapsed(x, t0 + 30_000))
        assertEquals(Elapsed.Mins(2), Delegated.elapsed(x, t0 + 2 * 60_000))
        assertEquals(Elapsed.Hours(1, 15), Delegated.elapsed(x, t0 + 75 * 60_000))
        assertNull(Delegated.elapsed(x.copy(state = "queued"), t0 + 5 * 60_000))
        assertEquals(R.string.dlg_queued, Delegated.stateRes("queued"))
        assertEquals(R.string.dlg_running, Delegated.stateRes("whatever"))
    }

    @Test fun stopLabelsAndInline() {
        assertEquals(R.string.dlg_stop_once, Delegated.stopRes("scheduled"))
        assertEquals(R.string.dlg_stop, Delegated.stopRes("browser"))
        assertNull(Delegated.stopRes("turn"))
        assertTrue(Delegated.opensInline("command") && Delegated.opensInline("subagent"))
        assertFalse(Delegated.opensInline("phone"))
    }
}
