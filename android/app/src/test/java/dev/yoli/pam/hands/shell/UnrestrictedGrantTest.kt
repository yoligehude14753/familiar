// 无限制模式开 / 关的纯逻辑（hands/shell/UnrestrictedGrant.kt）：开关变化只处理一次、确认框清单和开齐清单同源、结果按回读归类、
// 关模式只收回 Familiar 开的、会杀进程的 pm revoke 合成一条放最后。
package dev.yoli.pam.hands.shell

import dev.yoli.pam.hands.shell.UnrestrictedGrant.Change
import dev.yoli.pam.node.PermGuide
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UnrestrictedGrantTest {
    /** 按顺序喂一串读到的值，处理过的值像 SharedPreferences 一样留着（[start] = 上次进程存下的）；返回每一步的判定 */
    private fun replay(values: List<Boolean?>, start: Boolean? = null): Pair<List<Change>, Boolean?> {
        var handled = start
        val changes = values.map { now ->
            UnrestrictedGrant.change(handled, now).also { handled = UnrestrictedGrant.nextHandled(handled, now) }
        }
        return changes to handled
    }

    @Test fun `off to on fires once`() {
        val (changes, handled) = replay(listOf(false, true))
        assertEquals(listOf(Change.None, Change.TurnedOn), changes)
        assertEquals(true, handled)
    }

    @Test fun `reconnects and config pushes with the same value do not replay`() {
        val (changes, _) = replay(listOf(false, true, true, true, null, true))
        assertEquals(1, changes.count { it == Change.TurnedOn })
        assertEquals(Change.None, changes.last())
    }

    @Test fun `app restart with the persisted value does not replay`() {
        val (first, handled) = replay(listOf(false, true))
        assertEquals(Change.TurnedOn, first.last())
        // 新进程：缓存先读出 true，hello_ok 又带 true
        val (afterRestart, _) = replay(listOf(true, true), start = handled)
        assertEquals(listOf(Change.None, Change.None), afterRestart)
    }

    @Test fun `flip made elsewhere while offline is handled once on the next snapshot`() {
        // 离线前记下 false；离线期间网页打开了；重新连上 hello_ok 带 true，之后再推几次
        val (changes, _) = replay(listOf(true, true, true), start = false)
        assertEquals(listOf(Change.TurnedOn, Change.None, Change.None), changes)
    }

    @Test fun `turning off is seen in the same place`() {
        val (changes, handled) = replay(listOf(true, false, false), start = false)
        assertEquals(listOf(Change.TurnedOn, Change.TurnedOff, Change.None), changes)
        assertEquals(false, handled)
    }

    @Test fun `unknown value never counts as off and never overwrites the handled value`() {
        assertEquals(Change.None, UnrestrictedGrant.change(true, null))
        assertEquals(true, UnrestrictedGrant.nextHandled(true, null))
        val (changes, _) = replay(listOf(null, null, true), start = true)
        assertTrue(changes.all { it == Change.None })
    }

    @Test fun `first explicit value is only a baseline`() {
        assertEquals(Change.None, UnrestrictedGrant.change(null, true))
        assertEquals(Change.None, UnrestrictedGrant.change(null, false))
        assertEquals(true, UnrestrictedGrant.nextHandled(null, true))
        assertNull(UnrestrictedGrant.nextHandled(null, null))
    }

    @Test fun `confirmation list is the grant plan plus self grants in permissions page order`() {
        val plan = listOf("notifications", "microphone", ShellGrants.INSTALL, "autostart", ShellGrants.MIUI_NO_FREEZE)
        val rows = listOf("notifications", PermGuide.A11Y, "phone_shell", "microphone", "autostart", "miui_notif_lock")
        assertEquals(
            listOf("notifications", PermGuide.A11Y, "microphone", "autostart", ShellGrants.INSTALL, ShellGrants.MIUI_NO_FREEZE, UnrestrictedGrant.WRITE_SECURE),
            UnrestrictedGrant.confirmationKeys(plan, rows),
        )
    }

    @Test fun `confirmation list covers every item the real plan grants`() {
        val declared = setOf("android.permission.RECORD_AUDIO", "android.permission.POST_NOTIFICATIONS", "android.permission.READ_SMS",
            "android.permission.health.READ_STEPS", "android.permission.REQUEST_INSTALL_PACKAGES")
        val plan = ShellGrants.plan("dev.yoli.pam", 35, true, declared, "dev.yoli.pam/x.L").map { it.key }
        val keys = UnrestrictedGrant.confirmationKeys(plan, listOf("notifications", "sms"))
        assertEquals((plan + UnrestrictedGrant.SELF_KEYS).toSet(), keys.toSet())
        assertEquals(keys.size, keys.distinct().size)
        // 系统不让替开的小米锁屏 / 悬浮通知不在开齐清单里，单列
        assertTrue(PermGuide.MIUI_NOTIF !in keys)
    }

    @Test fun `result lists only what the system reports as on`() {
        val keys = listOf("notifications", "health", "sms", PermGuide.A11Y, PermGuide.MIUI_NOTIF)
        val onNow = mapOf("notifications" to true, "health" to null, "sms" to false, PermGuide.A11Y to true)
        val r = UnrestrictedGrant.classify(keys, onNow, listOf(PermGuide.MIUI_NOTIF))
        assertEquals(listOf("notifications", PermGuide.A11Y), r.turnedOn)
        assertEquals(listOf("sms"), r.notOn)
        assertEquals(listOf("health"), r.unknown)
        assertEquals(listOf(PermGuide.MIUI_NOTIF), r.systemOnly)
        assertEquals(listOf("sms", "health", PermGuide.MIUI_NOTIF), r.needsYou)
    }

    @Test fun `a key missing from the readback is unknown not on`() {
        val r = UnrestrictedGrant.classify(listOf("calendar"), emptyMap())
        assertTrue(r.turnedOn.isEmpty())
        assertEquals(listOf("calendar"), r.unknown)
    }

    private val pkg = "dev.yoli.pam"
    private fun grant(perm: String) = "pm grant $pkg android.permission.$perm"
    private fun certain(item: String, grant: String) = LedgerEntry(GrantUnit(item, grant), certain = true)

    @Test fun `self grants become one certain unit each`() {
        val units = UnrestrictedGrant.selfUnits(setOf(UnrestrictedGrant.WRITE_SECURE, PermGuide.A11Y), pkg)
        assertEquals(listOf(PermGuide.A11Y, UnrestrictedGrant.WRITE_SECURE), units.map { it.unit.item })
        assertTrue(units.all { it.certain })
        assertEquals(listOf(GrantLedger.A11Y_DROP, "pm revoke $pkg android.permission.WRITE_SECURE_SETTINGS"), units.map { it.unit.revoke })
        assertTrue(UnrestrictedGrant.selfUnits(emptySet(), pkg).isEmpty())
    }

    @Test fun `revoke takes back only recorded units and leaves the rest to the user`() {
        val sms = certain("sms", grant("READ_SMS"))
        val background = certain("background", "cmd deviceidle whitelist +$pkg")
        val a11y = certain(PermGuide.A11Y, GrantLedger.A11Y_ENABLE)
        val freeze = certain(ShellGrants.MIUI_NO_FREEZE, FreezeGuard.listCommand(pkg))
        val calendar = certain("calendar", grant("READ_CALENDAR"))
        val health = LedgerEntry(GrantUnit("health", grant("health.READ_STEPS")), certain = false)
        val entries = listOf(sms, background, a11y, health, freeze, calendar)
        val onNow = entries.associate { it.unit to (it != calendar) }
        val journal = RevokeJournal.plan(entries, onNow, shell = true, keptItems = UnrestrictedGrant.KEPT_ON_OFF)
        assertEquals(listOf(sms.unit, background.unit, a11y.unit), journal.steps.map { it.unit })
        assertEquals(listOf("health"), journal.manual) // 不确定是不是 Familiar 开的：不收，列给用户
    }

    @Test fun `without shell everything still on goes to the user hint`() {
        val entries = listOf(certain("sms", grant("READ_SMS")), certain("usage_access", "appops set $pkg GET_USAGE_STATS allow"))
        val journal = RevokeJournal.plan(entries, mapOf(entries[0].unit to true, entries[1].unit to null), shell = false, keptItems = emptySet())
        assertTrue(journal.steps.isEmpty())
        assertEquals(listOf("sms", "usage_access"), journal.manual)
    }

    @Test fun `nothing recorded means nothing touched`() {
        val journal = RevokeJournal.plan(emptyList(), emptyMap(), shell = true, keptItems = emptySet())
        assertEquals(RevokeJournal.Action.Finish(emptyList()), journal.next())
    }

    @Test fun `process-killing pm revoke runs last as one command`() {
        val entries = listOf(
            certain("sms", grant("READ_SMS")), certain("background", "cmd deviceidle whitelist +$pkg"),
            certain("usage_access", "appops set $pkg GET_USAGE_STATS allow"), certain(PermGuide.A11Y, GrantLedger.A11Y_ENABLE),
            certain("microphone", grant("RECORD_AUDIO")), certain(UnrestrictedGrant.WRITE_SECURE, grant("WRITE_SECURE_SETTINGS")),
        )
        var journal = RevokeJournal.plan(entries, entries.associate { it.unit to true }, shell = true, keptItems = emptySet())
        val stepwiseOrder = mutableListOf<String>()
        while (true) {
            val action = journal.next() as? RevokeJournal.Action.RunStep ?: break
            stepwiseOrder += journal.steps[action.index].unit.item
            journal = journal.withStatus(action.index, done = true)
        }
        assertEquals(listOf("background", "usage_access", PermGuide.A11Y), stepwiseOrder)
        val batch = journal.next() as RevokeJournal.Action.RunBatch
        assertEquals(listOf("sms", "microphone", UnrestrictedGrant.WRITE_SECURE), batch.indices.map { journal.steps[it].unit.item })
        assertEquals(
            "pm revoke $pkg android.permission.READ_SMS ; pm revoke $pkg android.permission.RECORD_AUDIO ; pm revoke $pkg android.permission.WRITE_SECURE_SETTINGS",
            batch.command,
        )
    }

    @Test fun `no runtime permission to revoke means no batch command`() {
        val entries = listOf(certain("background", "cmd deviceidle whitelist +$pkg"))
        var journal = RevokeJournal.plan(entries, mapOf(entries[0].unit to true), shell = true, keptItems = emptySet())
        assertEquals(RevokeJournal.Action.RunStep(0), journal.next())
        journal = journal.withStatus(0, done = true)
        assertEquals(RevokeJournal.Action.Finish(emptyList()), journal.next())
        assertNull((journal.next() as? RevokeJournal.Action.RunBatch))
    }
}
