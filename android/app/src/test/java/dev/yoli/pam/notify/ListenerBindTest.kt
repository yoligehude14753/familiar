package dev.yoli.pam.notify

import dev.yoli.pam.notify.ListenerBind.Step
import dev.yoli.pam.notify.ListenerBind.next
import org.junit.Assert.assertEquals
import org.junit.Test

class ListenerBindTest {
    private val gap = ListenerBind.TOGGLE_GAP_MS
    private fun step(granted: Boolean = true, bound: Boolean = false, replaced: Boolean = false, tried: Boolean = false, last: Long = 0, now: Long = gap * 5, force: Boolean = false) =
        next(granted, bound, replaced, tried, last, now, force)

    @Test fun noGrantOrAlreadyBoundDoesNothing() {
        assertEquals(Step.None, step(granted = false))
        assertEquals(Step.None, step(bound = true, replaced = true))
    }

    @Test fun firstRunAfterReplaceTogglesDirectly() {
        assertEquals(Step.Toggle, step(replaced = true))
    }

    @Test fun rebindFirstThenToggle() {
        assertEquals(Step.Rebind, step())
        assertEquals(Step.Toggle, step(tried = true))
    }

    @Test fun toggleIsRateLimitedUnlessForced() {
        val now = gap * 5
        assertEquals(Step.None, step(tried = true, last = now - gap + 1, now = now))
        assertEquals(Step.Toggle, step(tried = true, last = now - gap, now = now))
        assertEquals(Step.Toggle, step(tried = true, last = now - 1, now = now, force = true))
    }

    @Test fun clockMovedBackAllowsToggle() {
        assertEquals(Step.Toggle, step(tried = true, last = gap * 9, now = gap * 5))
    }

    @Test fun wireStates() {
        assertEquals("denied", ListenerBind.wire(granted = false, bound = false))
        assertEquals("granted", ListenerBind.wire(granted = true, bound = true))
        assertEquals("not_running", ListenerBind.wire(granted = true, bound = false))
    }
}
