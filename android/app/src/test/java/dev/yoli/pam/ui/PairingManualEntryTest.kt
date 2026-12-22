// 出处：Mika core/src/test/kotlin/com/wangzan101/mika/core/shell/PhoneSetupFlowTest.kt 的 pairingCodeNormalization、
// app/src/test/java/com/wangzan101/mika/ui/PhoneSetupCopyTest.kt 的 connectPortInputAcceptsOnlyValidPorts（Apache-2.0，Copyright 2026 wangzan101，commit c8178d2；见 third_party/mika/）。改动：包名。
package dev.yoli.pam.ui

import dev.yoli.pam.hands.shell.PairingFlow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PairingManualEntryTest {
    @Test
    fun pairingCodeNormalization() {
        assertEquals("123456", PairingCode.normalize("123456"))
        assertEquals("123456", PairingCode.normalize(" 123 456 "))
        assertEquals("123456", PairingCode.normalize("123-456"))
        assertEquals("123456", PairingCode.normalize("１２３４５６"))
        // 全角空格、全角横线、输入法的长短横线
        assertEquals("123456", PairingCode.normalize("１２３\u3000４５６"))
        assertEquals("123456", PairingCode.normalize("123－456"))
        assertEquals("123456", PairingCode.normalize("12–34—56"))
        assertNull(PairingCode.normalize(""))
        assertNull(PairingCode.normalize("123 45"))
        assertNull(PairingCode.normalize("12345"))
        assertNull(PairingCode.normalize("1234567"))
        assertNull(PairingCode.normalize("12a456"))
    }

    @Test fun codeBoxRemindsAt8And20And40SecondsIfNobodyEnteredIt() {
        assertEquals(0, PairingFlow.remindersDue(1_000, 8_999))
        assertEquals(1, PairingFlow.remindersDue(1_000, 9_000))
        assertEquals(1, PairingFlow.remindersDue(1_000, 20_999))
        assertEquals(2, PairingFlow.remindersDue(1_000, 21_000))
        assertEquals(3, PairingFlow.remindersDue(1_000, 41_000))
        assertEquals(3, PairingFlow.remindersDue(1_000, 600_000)) // 最多三次，不骚扰
    }

    @Test fun pairingChannelBlockedWhenAppNotificationsOffOrChannelSilenced() {
        assertFalse(PairingFlow.channelBlocked(appEnabled = true, channelImportance = null)) // 频道还没建：只看 App 开关
        assertFalse(PairingFlow.channelBlocked(appEnabled = true, channelImportance = 4)) // HIGH
        assertTrue(PairingFlow.channelBlocked(appEnabled = true, channelImportance = 0)) // 频道被关
        assertTrue(PairingFlow.channelBlocked(appEnabled = false, channelImportance = 4)) // 整个 App 的通知关了
    }
}
