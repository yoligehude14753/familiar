// 出处：Mika app/src/test/java/com/wangzan101/mika/cap/phone/shell/ShellClipTest.kt（Apache-2.0，Copyright 2026 wangzan101，main@c8178d21；见 third_party/mika/）。改动：包名换成 Familiar 的，加上按键文字与旧助手退路。
package dev.yoli.pam.hands.shell

import dev.yoli.pam.hands.display.AgentScreen
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ShellClipTest {
    @Test fun blockedReadIsNotMistakenForEmpty() {
        assertEquals(ShellClip.Read.Has, ShellClip.read(clipPresent = true, hasPrimaryClip = true, descriptionPresent = true))
        assertEquals(ShellClip.Read.Empty, ShellClip.read(clipPresent = false, hasPrimaryClip = false, descriptionPresent = false))
        assertEquals(ShellClip.Read.Unreadable, ShellClip.read(clipPresent = false, hasPrimaryClip = true, descriptionPresent = false))
        assertEquals(ShellClip.Read.Unreadable, ShellClip.read(clipPresent = false, hasPrimaryClip = false, descriptionPresent = true))
    }

    @Test fun restoreOnlyTouchesTheClipFamiliarLeft() {
        assertEquals(ShellClip.Restore.PutBack, ShellClip.restore(priorEmpty = false, now = ShellClip.Now.Ours))
        assertEquals(ShellClip.Restore.Clear, ShellClip.restore(priorEmpty = true, now = ShellClip.Now.Ours))
        assertEquals(ShellClip.Restore.Leave, ShellClip.restore(priorEmpty = false, now = ShellClip.Now.Other))
        assertEquals(ShellClip.Restore.Leave, ShellClip.restore(priorEmpty = false, now = ShellClip.Now.Unreadable))
        assertEquals(ShellClip.Restore.PutBack, ShellClip.restore(priorEmpty = false, now = ShellClip.Now.Empty))
        assertEquals(ShellClip.Restore.Leave, ShellClip.restore(priorEmpty = true, now = ShellClip.Now.Empty))
    }

    @Test fun onlyPrintableAsciiIsTypedKeyByKey() {
        assertTrue(ShellClip.ascii("beijing"))
        assertTrue(ShellClip.ascii("bj 2"))
        assertFalse(ShellClip.ascii("北京"))
        assertFalse(ShellClip.ascii(""))
        assertFalse(ShellClip.ascii("a\nb"))
        assertFalse(ShellClip.ascii("x".repeat(257)))
    }

    @Test fun oldHelperFallbackQuotesTheText() {
        assertEquals("input -d 67 text 'beijing'", ShellClip.inputCommand(67, "beijing"))
        assertEquals("input -d 67 text 'a%sb'", ShellClip.inputCommand(67, "a b"))
        assertEquals("input -d 3 text '50\\%'", ShellClip.inputCommand(3, "50%"))
        assertEquals("input -d 3 text 'it'\\''s'", ShellClip.inputCommand(3, "it's"))
        assertNull(ShellClip.inputCommand(67, "北京"))
    }

    @Test fun tapTriesChannelsInOrderAndStopsAtTheFirstThatDelivers() {
        val tried = mutableListOf<String>()
        assertTrue(AgentScreen.firstDelivered({ tried += "a11y"; false }, { tried += "stroke"; true }, { tried += "tap"; true }))
        assertEquals(listOf("a11y", "stroke"), tried)
        assertFalse(AgentScreen.firstDelivered({ false }, { false }))
    }
}
