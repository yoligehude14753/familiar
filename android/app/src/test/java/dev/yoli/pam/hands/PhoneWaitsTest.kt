// 手机和 Core 之间的等待由 Core 定（G-C8-06）：phone.task 带 waits，手机照它等审批 / 问答、管任务总长、留做完的结果；旧 Core 不带时照旧。
package dev.yoli.pam.hands

import dev.yoli.pam.proto.jsonOf
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class PhoneWaitsTest {
    @Test fun `waits from core are used`() {
        val w = PhoneWaits.parse(jsonOf("approve_ms" to 1_260_000L, "ask_ms" to 2_400_000L, "max_run_ms" to 7_200_000L, "keep_result_ms" to 900_000L))
        assertEquals(PhoneWaits(1_260_000L, 2_400_000L, 7_200_000L, 900_000L), w)
    }

    @Test fun `old core or nonsense falls back to the old constants`() {
        assertEquals(PhoneWaits.DEFAULT, PhoneWaits.parse(null))
        assertEquals(PhoneWaits(660_000L, 35 * 60_000L, 3 * 60 * 60_000L, 10 * 60_000L), PhoneWaits.DEFAULT)
        val w = PhoneWaits.parse(jsonOf("approve_ms" to 5L, "ask_ms" to "x", "max_run_ms" to -1L, "keep_result_ms" to 600_000L))
        assertEquals(PhoneWaits(PhoneWaits.DEFAULT.approveMs, PhoneWaits.DEFAULT.askMs, PhoneWaits.DEFAULT.maxRunMs, 600_000L), w)
    }

    @Test fun `finished result is kept for as long as core said, then attach finds nothing`() = runBlocking {
        val c = PhoneTaskRunner.Current("prun_keep", "mika", 0L, StopSignal()).apply { keepResultMs = 60_000L }
        val out = jsonOf("ok" to true, "outcome" to "done")
        PhoneTaskRunner.finished(c, out, nowMs = 1_000_000L)
        assertNotNull(PhoneTaskRunner.attach("prun_keep", nowMs = 1_059_000L))
        assertNull(PhoneTaskRunner.attach("prun_keep", nowMs = 1_061_000L))
    }
}
