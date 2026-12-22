package dev.yoli.pam.node

import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test
import java.nio.file.Files

/** T-174：照片上传任务存盘，App 被杀后查得到进度、从下一张接着传；停下后没传的不再传。Core 叫停 invoke 的帧认得。 */
class UploadJobsTest {
    private fun dir() = Files.createTempDirectory("uploads").toFile()

    @Test fun killedMidwayIsReloadedWithRemainingPhotos() {
        val led = UploadLedger(dir())
        val j = UploadJob("pu_1", listOf(11L, 12L, 13L), 1_000, original = true)
        j.files += jsonOf("photo_id" to "11", "file_id" to "f_11")
        j.errors += jsonOf("photo_id" to "12", "error" to "HTTP 500")
        j.done = 2
        j.running = true
        led.save(j)

        val back = led.load("pu_1")!!
        assertFalse(back.running) // 新进程里没人在传
        assertFalse(back.finished)
        assertEquals(listOf(13L), back.remaining())
        assertEquals("running", back.status())
        assertEquals(2, back.done)
        assertEquals(true, back.original)
    }

    @Test fun statusCoversDoneFailedPartialAndStopped() {
        val j = UploadJob("pu_2", listOf(1L, 2L), 0, false)
        j.stopped = true
        j.files += jsonOf("photo_id" to "1", "file_id" to "f1")
        assertEquals("stopped", j.status())
        j.stopped = false
        j.finished = true
        j.errors += jsonOf("photo_id" to "2", "error" to "x")
        assertEquals("partial", j.status())
        val ok = UploadJob("pu_3", listOf(1L), 0, false).apply { finished = true; files += jsonOf("photo_id" to "1") }
        assertEquals("done", ok.status())
        val bad = UploadJob("pu_4", listOf(1L), 0, false).apply { finished = true; errors += jsonOf("photo_id" to "1") }
        assertEquals("failed", bad.status())
    }

    @Test fun ledgerRejectsOddIdsAndPrunesOldFinishedJobs() {
        val d = dir()
        val led = UploadLedger(d)
        assertNull(led.load("../etc/passwd"))
        led.save(UploadJob("pu_old", listOf(1L), 0, false).apply { finished = true })
        led.save(UploadJob("pu_new", listOf(1L), 9_000_000, false).apply { finished = true })
        led.save(UploadJob("pu_live", listOf(1L), 0, false))
        led.prune(now = 10_000_000, keepMs = 6 * 3600_000L / 10)
        assertNull(led.load("pu_old"))
        assertNotNull(led.load("pu_new"))
        assertNotNull(led.load("pu_live")) // 没传完的不删：还要接着传
    }

    @Test fun invokeCancelFrameDecodes() {
        assertEquals(Frame.InvokeCancel("inv_1"), FrameCodec.decode("""{"type":"invoke.cancel","id":"inv_1"}"""))
        assert(FrameCodec.decode("""{"type":"invoke.cancel"}""") is Frame.Unknown)
    }
}
