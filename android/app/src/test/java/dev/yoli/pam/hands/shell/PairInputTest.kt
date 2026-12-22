package dev.yoli.pam.hands.shell

import dev.yoli.pam.hands.shell.PairInput.State
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PairInputTest {
    @Test
    fun cleanKeepsOnlySixDigits() {
        assertEquals("123456", PairInput.clean("123456"))
        assertEquals("123456", PairInput.clean("１２３ 456"))
        assertEquals("123456", PairInput.clean("12-34-56789"))
        assertEquals("12", PairInput.clean("1a2"))
        assertEquals("", PairInput.clean("abc"))
    }

    @Test
    fun submitsOnlyWhenFullAndIdle() {
        assertFalse(PairInput.shouldSubmit("12345", State.Idle, null))
        assertTrue(PairInput.shouldSubmit("123456", State.Idle, null))
        assertFalse(PairInput.shouldSubmit("123456", State.Working, null))
        assertFalse(PairInput.shouldSubmit("123456", State.Done, null))
    }

    @Test
    fun rejectedCodeIsNotResubmittedUntilChanged() {
        val failed = State.Failed("配对码不对或已失效")
        assertFalse(PairInput.shouldSubmit("123456", failed, "123456"))
        assertTrue(PairInput.shouldSubmit("654321", failed, "123456"))
    }

    @Test
    fun compactOnlyInSplitAndBeforePaired() {
        assertTrue(PairInput.compact(multiWindow = true, paired = false))
        assertFalse(PairInput.compact(multiWindow = false, paired = false))
        assertFalse(PairInput.compact(multiWindow = true, paired = true))
    }
}
