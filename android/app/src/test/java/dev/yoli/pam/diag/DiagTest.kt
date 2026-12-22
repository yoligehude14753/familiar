// 手机端诊断：崩溃频发安全模式的判定、报告附带哪些日志文件、过期清理、/proc/self/status 解析。
package dev.yoli.pam.diag

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

class DiagTest {
    private val now = 1_800_000_000_000L
    private val min = 60_000L
    private val day = 24 * 60 * min

    @Test fun safeModeNeedsTwoRecentCrashes() {
        assertFalse(CrashGuard.shouldSafeMode(emptyList(), now, 0))
        assertFalse(CrashGuard.shouldSafeMode(listOf(now - 5 * min), now, 0))
        assertTrue(CrashGuard.shouldSafeMode(listOf(now - 5 * min, now - 50 * min), now, 0))
        // 窗口外的不算
        assertFalse(CrashGuard.shouldSafeMode(listOf(now - 5 * min, now - 61 * min), now, 0))
    }

    @Test fun safeModeIgnoresCrashesBeforeContinueOrUpdate() {
        val crashes = listOf(now - 30 * min, now - 20 * min, now - 2 * min)
        assertTrue(CrashGuard.shouldSafeMode(crashes, now, 0))
        // 用户 10 分钟前点了「继续打开」（或 10 分钟前装了新版本）：只剩 1 次，不进安全模式
        assertFalse(CrashGuard.shouldSafeMode(crashes, now, now - 10 * min))
        assertTrue(CrashGuard.shouldSafeMode(crashes + (now - min), now, now - 10 * min))
    }

    @Test fun logcatTailOnlyOwnPidAndReleaseKeepsInfoAndAbove() {
        val rel = LogcatTailer.args("4242", 'I')
        assertTrue("--pid=4242" in rel)
        assertEquals("*:I", rel.last())
        assertEquals("*:V", LogcatTailer.args("4242", 'V').last())
    }

    private fun dir(vararg files: Pair<String, Long>): File {
        val d = Files.createTempDirectory("familiar-logs").toFile()
        for ((n, t) in files) File(d, n).apply { writeText(n); setLastModified(t) }
        return d
    }

    @Test fun safeModeReasonIsTheExceptionLine() {
        // T-377：点通知进安全模式页要能看到原因——崩溃记录头部之后、空行后的第一行
        val log = "=== Familiar crash ===\ntime: x\napp: 0.3.9\n\njava.lang.IllegalStateException: 无障碍服务没在运行\n\tat dev.yoli.pam.X.y(X.kt:1)\n"
        assertEquals("java.lang.IllegalStateException: 无障碍服务没在运行", CrashGuard.reasonOf(log))
        assertTrue(CrashGuard.reasonOf("=== Familiar crash ===\n\n" + "e".repeat(500))!!.endsWith("…"))
        assertEquals(null, CrashGuard.reasonOf(""))
    }

    @Test fun reportPicksRecentCrashesThenRecentDays() {
        val d = dir(
            "2027-01-15.log" to now - min, "2027-01-14.log" to now - day + min, "2027-01-10.log" to now - 5 * day,
            "crash-2027-01-15_10-00-00.log" to now - 2 * min, "crash-2027-01-01_10-00-00.log" to now - 14 * day,
            "other.txt" to now,
        )
        val got = AppLog.pickForReport(d.listFiles()!!.toList(), now, 2).map { it.name }
        assertEquals(listOf("crash-2027-01-15_10-00-00.log", "2027-01-15.log", "2027-01-14.log"), got)
        d.deleteRecursively()
    }

    @Test fun pruneDropsFilesOlderThan15Days() {
        val d = dir("2027-01-15.log" to now - day, "2026-12-01.log" to now - 30 * day, "crash-old.log" to now - 16 * day)
        AppLog.prune(d, now)
        assertEquals(listOf("2027-01-15.log"), d.list()!!.toList())
        d.deleteRecursively()
    }

    @Test fun statusParsesRssAndPeak() {
        val m = EnvBanner.parseStatus(listOf("Name:\tdev.yoli.pam", "VmPeak:\t 9000000 kB", "VmHWM:\t  204800 kB", "VmRSS:\t  102400 kB", "Threads:\t42"))
        assertEquals(mapOf("VmHWM" to 204800L, "VmRSS" to 102400L), m)
    }
}
