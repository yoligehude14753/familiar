package dev.yoli.pam.hands.display

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 「我来处理」：先把交出去的那一页带到前台，带不成才把 Familiar 退到后台。 */
class BringHandedPageTest {
    @Test fun `page brought to front means familiar is not sent away`() {
        var away = 0
        assertTrue(AgentScreen.bringHandedPage(front = { true }) { away++ })
        assertEquals(0, away)
    }

    @Test fun `page not brought falls back to sending familiar away once`() {
        var away = 0
        assertFalse(AgentScreen.bringHandedPage(front = { false }) { away++ })
        assertEquals(1, away)
    }

    @Test fun `nothing handed over falls back to sending familiar away`() {
        AgentScreen.current = null
        var away = 0
        assertFalse(AgentScreen.bringHandedPage { away++ })
        assertEquals(1, away)
    }
}
