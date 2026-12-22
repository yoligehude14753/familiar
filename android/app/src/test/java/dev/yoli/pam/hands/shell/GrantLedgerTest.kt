// 逐授权单元记账的纯逻辑（hands/shell/GrantLedger.kt）：只把「之前关、之后开」的那一条记成 Familiar 开的，收回只对账上的单元；旧版按行记的账保守迁移。
package dev.yoli.pam.hands.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class GrantLedgerTest {
    private val pkg = "dev.yoli.pam"
    private fun grant(perm: String) = "pm grant $pkg android.permission.$perm"
    private val images = grant("READ_MEDIA_IMAGES")
    private val video = grant("READ_MEDIA_VIDEO")
    private val audio = grant("READ_MEDIA_AUDIO")

    @Test fun `user kept images, Familiar added video - only video is on the ledger`() {
        val outcomes = listOf(
            UnitOutcome(images, before = true, after = true, ran = false, commandOk = true),
            UnitOutcome(video, before = false, after = true, ran = true, commandOk = true),
            UnitOutcome(audio, before = false, after = false, ran = true, commandOk = false),
        )
        val ledger = GrantLedger.ledgerAfter(emptySet(), "photos", outcomes, auto = true)
        assertEquals(setOf(LedgerEntry(GrantUnit("photos", video), certain = true)), ledger)
    }

    @Test fun `closing the mode revokes video and leaves images`() {
        val ledger = setOf(LedgerEntry(GrantUnit("photos", video), certain = true))
        val onNow = mapOf(GrantUnit("photos", video) to true)
        val journal = RevokeJournal.plan(ledger, onNow, shell = true, keptItems = emptySet())
        assertEquals(listOf("pm revoke $pkg android.permission.READ_MEDIA_VIDEO"), journal.steps.map { it.command })
        assertTrue(journal.steps.none { it.command.endsWith("READ_MEDIA_IMAGES") })
        assertTrue(journal.manual.isEmpty())
    }

    @Test fun `multi-permission rows record only the units that changed`() {
        val fine = grant("ACCESS_FINE_LOCATION")
        val coarse = grant("ACCESS_COARSE_LOCATION")
        val location = GrantLedger.ledgerAfter(emptySet(), "location", listOf(
            UnitOutcome(fine, before = false, after = true, ran = true, commandOk = true),
            UnitOutcome(coarse, before = true, after = true, ran = false, commandOk = true),
        ), auto = true)
        assertEquals(listOf(fine), location.map { it.unit.grant })
        val readSms = grant("READ_SMS")
        val receiveSms = grant("RECEIVE_SMS")
        val sms = GrantLedger.ledgerAfter(location, "sms", listOf(
            UnitOutcome(readSms, before = true, after = true, ran = false, commandOk = true),
            UnitOutcome(receiveSms, before = false, after = true, ran = true, commandOk = true),
        ), auto = true)
        assertEquals(setOf(fine, receiveSms), sms.map { it.unit.grant }.toSet())
    }

    @Test fun `before unknown is recorded as uncertain and never upgrades a certain entry`() {
        val unknown = GrantLedger.ledgerAfter(emptySet(), "autostart", listOf(UnitOutcome("appops set $pkg 10008 allow", null, null, ran = true, commandOk = true)), auto = true)
        assertEquals(setOf(LedgerEntry(GrantUnit("autostart", "appops set $pkg 10008 allow"), certain = false)), unknown)
        val known = setOf(LedgerEntry(GrantUnit("autostart", "appops set $pkg 10008 allow"), certain = true))
        assertEquals(known, GrantLedger.ledgerAfter(known, "autostart", listOf(UnitOutcome("appops set $pkg 10008 allow", null, null, ran = true, commandOk = true)), auto = true))
    }

    @Test fun `familiar opened truth table`() {
        assertEquals(true, GrantLedger.familiarOpened(before = false, after = true, commandOk = true))
        assertEquals(true, GrantLedger.familiarOpened(before = false, after = null, commandOk = true))
        assertNull(GrantLedger.familiarOpened(before = false, after = false, commandOk = true)) // 命令回 0 但没写进去
        assertNull(GrantLedger.familiarOpened(before = false, after = null, commandOk = false))
        assertNull(GrantLedger.familiarOpened(before = true, after = true, commandOk = true)) // 本来就开着：用户的
        assertEquals(false, GrantLedger.familiarOpened(before = null, after = true, commandOk = true))
        assertNull(GrantLedger.familiarOpened(before = null, after = false, commandOk = true))
    }

    @Test fun `user tapping the row on the permissions page clears that row from the ledger`() {
        val prev = setOf(LedgerEntry(GrantUnit("photos", video), true), LedgerEntry(GrantUnit("sms", grant("READ_SMS")), true))
        val next = GrantLedger.ledgerAfter(prev, "photos", listOf(UnitOutcome(audio, false, true, ran = true, commandOk = true)), auto = false)
        assertEquals(setOf("sms"), next.map { it.unit.item }.toSet())
    }

    @Test fun `already-on units that were not run do not touch the ledger`() {
        val prev = setOf(LedgerEntry(GrantUnit("photos", video), true))
        assertEquals(prev, GrantLedger.ledgerAfter(prev, "photos", listOf(UnitOutcome(video, true, true, ran = false, commandOk = true)), auto = true))
    }

    @Test fun `reverse command per unit`() {
        assertEquals("pm revoke $pkg android.permission.READ_MEDIA_VIDEO", GrantLedger.reverseCommand(video))
        assertEquals("appops set $pkg GET_USAGE_STATS default", GrantLedger.reverseCommand("appops set $pkg GET_USAGE_STATS allow"))
        assertEquals("cmd deviceidle whitelist -$pkg", GrantLedger.reverseCommand("cmd deviceidle whitelist +$pkg"))
        assertEquals("cmd notification disallow_listener $pkg/x.L", GrantLedger.reverseCommand("cmd notification allow_listener $pkg/x.L"))
        assertEquals(GrantLedger.A11Y_DROP, GrantLedger.reverseCommand(GrantLedger.A11Y_ENABLE))
        assertNull(GrantLedger.reverseCommand(FreezeGuard.listCommand(pkg)))
        assertNull(GrantLedger.reverseCommand(GrantLedger.LEGACY_PREFIX + "x"))
        assertEquals("android.permission.READ_MEDIA_VIDEO", GrantLedger.runtimePermission(video))
        assertNull(GrantLedger.runtimePermission("cmd deviceidle whitelist +$pkg"))
    }

    @Test fun `legacy row ledger migrates conservatively`() {
        val plan = ShellGrants.plan(pkg, 35, true, setOf(
            "android.permission.READ_MEDIA_IMAGES", "android.permission.READ_MEDIA_VIDEO", "android.permission.RECORD_AUDIO",
        ), "$pkg/x.L")
        val migrated = GrantLedger.migrateLegacy(setOf("photos", "microphone", "background", "gone_row"), plan)
        // 一条命令的行：行就是单元，照旧确定
        assertTrue(LedgerEntry(GrantUnit("microphone", grant("RECORD_AUDIO")), true) in migrated)
        assertTrue(LedgerEntry(GrantUnit("background", "cmd deviceidle whitelist +$pkg"), true) in migrated)
        // 多条命令的行：分不出当时补的是哪条，全部不确定
        val photos = migrated.filter { it.unit.item == "photos" }
        assertEquals(setOf(images, video), photos.map { it.unit.grant }.toSet())
        assertTrue(photos.none { it.certain })
        // 当前清单里没有的行：留一条只能列给用户的
        val gone = migrated.single { it.unit.item == "gone_row" }
        assertFalse(gone.certain)
        assertNull(gone.unit.revoke)
        // 迁移后关模式：照片一条也不自动收（图片可能是用户自己给的），列给用户；麦克风、电池照收
        val onNow = migrated.associate { it.unit to (if (it.unit.item == "gone_row") null else true) }
        val journal = RevokeJournal.plan(migrated, onNow, shell = true, keptItems = emptySet())
        assertEquals(setOf("microphone", "background"), journal.steps.map { it.unit.item }.toSet())
        assertEquals(setOf("photos", "gone_row"), journal.manual.toSet())
    }

    @Test fun `ledger entries round trip and bad data is skipped`() {
        val entries = listOf(
            LedgerEntry(GrantUnit("photos", video), true),
            LedgerEntry(GrantUnit("miui_no_freeze", FreezeGuard.listCommand(pkg)), false),
        )
        entries.forEach { assertEquals(it, GrantLedger.decode(GrantLedger.encode(it))) }
        assertNull(GrantLedger.decode("photos"))
        assertNull(GrantLedger.decode("x|photos|cmd"))
        assertNull(GrantLedger.decode("c||cmd"))
    }

    @Test fun `ledger rows keep first appearance order`() {
        val entries = listOf(LedgerEntry(GrantUnit("sms", "a"), true), LedgerEntry(GrantUnit("photos", "b"), true), LedgerEntry(GrantUnit("sms", "c"), false))
        assertEquals(listOf("sms", "photos"), GrantLedger.items(entries))
    }
}
