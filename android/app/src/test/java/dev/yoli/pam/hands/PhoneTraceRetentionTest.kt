// 手机任务的过程文件（B1 拍板）：只留最近 5 次、不超过 3 天；付款类任务做完就删最后一屏截图；所在对话删了（phone.runs.deleted）按 run_id 删掉。
package dev.yoli.pam.hands

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

class PhoneTraceRetentionTest {
    private val now = 1_800_000_000_000L
    private val day = 24 * 3600 * 1000L

    private fun run(root: File, name: String, ageMs: Long) = File(root, name).apply {
        mkdirs(); File(this, "trace.jsonl").writeText("{}\n"); setLastModified(now - ageMs)
    }

    @Test fun policyIsFiveRunsThreeDays() {
        assertEquals(5, PhoneTrace.KEEP)
        assertEquals(3 * day, PhoneTrace.MAX_AGE_MS)
    }

    @Test fun keepsNewest5AndDropsOlderThan3Days() {
        val root = Files.createTempDirectory("traces").toFile()
        repeat(8) { i -> run(root, "prun_%02d".format(i), i * day / 4) } // 0–1.75 天，都在期限内
        val old = run(root, "prun_old", 4 * day)
        val gone = PhoneTrace.prune(root, now)
        val left = root.list()!!.sorted()
        assertEquals(5, left.size)
        assertTrue("prun_00" in left)
        assertFalse("prun_07" in left)
        assertTrue("prun_old" in gone)
        assertFalse(old.exists())
        root.deleteRecursively()
    }

    @Test fun oldRunsGoEvenUnderTheCount() {
        val root = Files.createTempDirectory("traces").toFile()
        run(root, "prun_new", day)
        run(root, "prun_stale", 4 * day)
        assertEquals(listOf("prun_stale"), PhoneTrace.prune(root, now))
        assertEquals(listOf("prun_new"), root.list()!!.toList())
        root.deleteRecursively()
    }

    @Test fun paymentIsJudgedByIntentOrMoneyCardOnly() {
        assertTrue(PhoneTrace.isPayment(TaskKind.PAY, false))
        assertTrue(PhoneTrace.isPayment(TaskKind.NORMAL, true)) // 没标 intent=buy 但出过付款卡
        assertFalse(PhoneTrace.isPayment(TaskKind.NORMAL, false)) // 普通任务不误伤
        assertFalse(PhoneTrace.isPayment(TaskKind.of("browse"), false))
    }

    @Test fun dropScreenDeletesImageButKeepsTrace() {
        val root = Files.createTempDirectory("traces").toFile()
        val d = run(root, "prun_pay", day)
        File(d, PhoneTrace.LAST_SCREEN).writeBytes(byteArrayOf(1, 2, 3))
        assertTrue(dropScreenOf(d))
        assertFalse(File(d, PhoneTrace.LAST_SCREEN).exists())
        assertTrue(File(d, "trace.jsonl").exists())
        assertTrue(dropScreenOf(d)) // 本来就没有图：算成功
        root.deleteRecursively()
    }

    @Test fun dropScreenFailureIsReportedNotThrown() {
        val root = Files.createTempDirectory("traces").toFile()
        val d = run(root, "prun_stuck", day)
        File(d, PhoneTrace.LAST_SCREEN).apply { mkdirs(); File(this, "x").writeText("x") } // 非空目录：delete() 返回 false
        assertFalse(dropScreenOf(d))
        root.deleteRecursively()
    }

    private fun dropScreenOf(dir: File): Boolean = PhoneTrace.dropScreen(dir)
}
