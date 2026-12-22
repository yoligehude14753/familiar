// 收回授权的持久日志（hands/shell/RevokeJournal.kt）：每步落盘、进程被杀后从日志接着做、已完成的不重做、会杀进程的那一条只跑一次、
// 「还要你自己关」的清单（一开始就收不了的 + 收了没收掉的）跨进程保留到最后。
package dev.yoli.pam.hands.shell

import dev.yoli.pam.hands.shell.RevokeJournal.Action
import dev.yoli.pam.hands.shell.RevokeJournal.Status
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RevokeJournalTest {
    private val pkg = "dev.yoli.pam"
    private fun grant(perm: String) = "pm grant $pkg android.permission.$perm"
    private fun certain(item: String, grant: String) = LedgerEntry(GrantUnit(item, grant), certain = true)

    private val background = certain("background", "cmd deviceidle whitelist +$pkg")
    private val usage = certain("usage_access", "appops set $pkg GET_USAGE_STATS allow")
    private val video = certain("photos", grant("READ_MEDIA_VIDEO"))
    private val sms = certain("sms", grant("READ_SMS"))
    private val health = LedgerEntry(GrantUnit("health", grant("health.READ_STEPS")), certain = false)
    private val entries = listOf(background, usage, video, sms, health)

    private fun fresh() = RevokeJournal.plan(entries, entries.associate { it.unit to true }, shell = true, keptItems = emptySet())

    /** 模拟落盘再被另一个进程读出来 */
    private fun persisted(journal: RevokeJournal) = RevokeJournal.decode(journal.encode())!!

    @Test fun `journal survives a round trip`() {
        val journal = fresh().withStatus(0, done = true).withStatus(1, done = false).withBatchStarted()
        assertEquals(journal, persisted(journal))
        assertNull(RevokeJournal.decode(null))
        assertNull(RevokeJournal.decode("{not json"))
        assertNull(RevokeJournal.decode("""{"v":2,"steps":[]}"""))
    }

    @Test fun `full run in one process`() {
        var journal = fresh()
        assertEquals(listOf("health"), journal.manual)
        assertEquals(Action.RunStep(0), journal.next())
        journal = journal.withStatus(0, done = true)
        assertEquals(Action.RunStep(1), journal.next())
        journal = journal.withStatus(1, done = false) // 系统不让收
        val batch = journal.next() as Action.RunBatch
        assertEquals("pm revoke $pkg android.permission.READ_MEDIA_VIDEO ; pm revoke $pkg android.permission.READ_SMS", batch.command)
        journal = journal.withBatchStarted()
        assertEquals(Action.ReadbackBatch(batch.indices), journal.next())
        journal = journal.withStatus(batch.indices[0], done = true).withStatus(batch.indices[1], done = true)
        assertEquals(Action.Finish(listOf("health", "usage_access")), journal.next())
    }

    @Test fun `killed by the batch revoke - restart only reads back and keeps earlier leftovers`() {
        // 第一个进程：逐项收完（电池收掉、使用情况没收掉），记下 batch 开跑，然后系统杀进程
        val beforeKill = persisted(fresh().withStatus(0, done = true).withStatus(1, done = false).withBatchStarted())
        // 第二个进程：视频已收回，短信还开着（batch 被打断）
        val onNow = mapOf(video.unit to false, sms.unit to true)
        var journal = beforeKill.resumed { onNow[it] }
        val stepStatuses = journal.steps.associate { it.unit.item to it.status }
        assertEquals(Status.Done, stepStatuses["photos"])
        assertEquals(Status.Failed, stepStatuses["sms"]) // 不再重跑会杀进程的命令，留给用户
        assertEquals(Status.Done, stepStatuses["background"]) // 已经做完的不重做
        val finish = journal.next() as Action.Finish
        // 第一个进程里就知道的（health 不确定、usage_access 收不掉）没有丢
        assertEquals(listOf("health", "usage_access", "sms"), finish.leftovers)
        journal = persisted(journal)
        assertEquals(finish, journal.next())
    }

    @Test fun `killed between stepwise steps - restart retries only what is left`() {
        val beforeKill = persisted(fresh().withStatus(0, done = true))
        var journal = beforeKill.resumed { unit -> if (unit == usage.unit) true else true }
        assertEquals(Action.RunStep(1), journal.next())
        journal = journal.withStatus(1, done = true)
        assertTrue(journal.next() is Action.RunBatch)
        assertEquals(Status.Done, journal.steps[0].status)
    }

    @Test fun `killed before the batch flag was written - batch still runs once`() {
        val beforeKill = persisted(fresh().withStatus(0, done = true).withStatus(1, done = true))
        val journal = beforeKill.resumed { true }
        assertTrue(journal.next() is Action.RunBatch)
    }

    @Test fun `a unit that is already off after restart is marked done without rerunning`() {
        val journal = persisted(fresh()).resumed { it == usage.unit || it == background.unit }.let { j ->
            j.resumed { unit -> if (unit == background.unit) false else null }
        }
        assertEquals(Status.Done, journal.steps.single { it.unit == background.unit }.status)
        assertEquals(Action.RunStep(journal.steps.indexOfFirst { it.unit == usage.unit }), journal.next())
    }

    @Test fun `no shell after restart - pending commands go to the user, readback still happens`() {
        val started = persisted(fresh().withStatus(0, done = true).withBatchStarted())
        val noShell = started.withoutShell()
        assertEquals(Status.Failed, noShell.steps.single { it.unit == usage.unit }.status)
        // batch 已经跑过：回读不需要 shell，不提前记失败
        assertTrue(noShell.next() is Action.ReadbackBatch)
        val neverStarted = fresh().withoutShell()
        assertEquals(Action.Finish(listOf("health", "background", "usage_access", "photos", "sms")), neverStarted.next())
    }

    @Test fun `already off units are dropped from the plan and kept items are never touched`() {
        val freeze = certain(ShellGrants.MIUI_NO_FREEZE, FreezeGuard.listCommand(pkg))
        val journal = RevokeJournal.plan(listOf(video, freeze, sms), mapOf(video.unit to false, sms.unit to true, freeze.unit to true),
            shell = true, keptItems = UnrestrictedGrant.KEPT_ON_OFF)
        assertEquals(listOf(sms.unit), journal.steps.map { it.unit })
        assertTrue(journal.manual.isEmpty())
    }

    @Test fun `unit without a reverse command goes to the user`() {
        val legacy = LedgerEntry(GrantUnit("old_row", GrantLedger.LEGACY_PREFIX + "old_row"), certain = true)
        val journal = RevokeJournal.plan(listOf(legacy), mapOf(legacy.unit to null), shell = true, keptItems = emptySet())
        assertEquals(listOf("old_row"), journal.manual)
        assertTrue(journal.steps.isEmpty())
    }
}
