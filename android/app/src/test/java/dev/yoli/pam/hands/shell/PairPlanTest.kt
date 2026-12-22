package dev.yoli.pam.hands.shell

import dev.yoli.pam.hands.shell.PairPlan.Mode
import org.junit.Assert.assertEquals
import org.junit.Test

class PairPlanTest {
    private fun mode(a11y: Boolean, restricted: Boolean = false, skip: Boolean = false, rounds: Int = 0, autoMs: Long = 0) =
        PairPlan.mode(PairPlan.Input(a11y, restricted, skip, rounds, autoMs))

    @Test
    fun a11yOnGoesAutomaticWhateverElse() {
        assertEquals(Mode.Auto, mode(a11y = true))
        assertEquals(Mode.Auto, mode(a11y = true, restricted = true))
        assertEquals(Mode.Auto, mode(a11y = true, skip = true, rounds = 9))
    }

    @Test
    fun a11yOffAndFreeGuidesToTurnItOn() {
        assertEquals(Mode.EnableA11y, mode(a11y = false))
        assertEquals(Mode.EnableA11y, mode(a11y = false, rounds = 3))
    }

    @Test
    fun restrictedLockGuidesToUnlockFirst() {
        assertEquals(Mode.Unlock, mode(a11y = false, restricted = true))
        assertEquals(Mode.Unlock, mode(a11y = false, restricted = true, rounds = 3))
    }

    @Test
    fun decliningOrGettingStuckFallsBackToCodeOnly() {
        assertEquals(Mode.CodeOnly, mode(a11y = false, skip = true))
        assertEquals(Mode.CodeOnly, mode(a11y = false, restricted = true, skip = true))
        assertEquals(Mode.CodeOnly, mode(a11y = false, restricted = true, rounds = PairPlan.STUCK_ROUNDS))
        assertEquals(Mode.CodeOnly, mode(a11y = false, rounds = PairPlan.STUCK_ROUNDS))
    }

    @Test
    fun automaticFlowThatStallsFallsBackToCodeOnly() {
        assertEquals(Mode.Auto, mode(a11y = true, autoMs = PairPlan.AUTO_GIVE_UP_MS))
        assertEquals(Mode.CodeOnly, mode(a11y = true, autoMs = PairPlan.AUTO_GIVE_UP_MS + 1))
    }

    @Test
    fun unlockGoesToAccessibilityFirstThenAppInfo() {
        assertEquals(PairPlan.UnlockPage.Accessibility, PairPlan.unlockPage(0))
        assertEquals(PairPlan.UnlockPage.AppInfo, PairPlan.unlockPage(1))
        assertEquals(PairPlan.UnlockPage.AppInfo, PairPlan.unlockPage(3))
    }

    @Test
    fun notFoundNamesTheMostLikelyReason() {
        assertEquals(PairPlan.NotFound.NoWifi, PairPlan.notFound(developerOptions = true, wifi = false, wirelessDebugging = true))
        assertEquals(PairPlan.NotFound.NoWifi, PairPlan.notFound(developerOptions = false, wifi = false, wirelessDebugging = false))
        assertEquals(PairPlan.NotFound.DeveloperOff, PairPlan.notFound(developerOptions = false, wifi = true, wirelessDebugging = false))
        assertEquals(PairPlan.NotFound.WirelessOff, PairPlan.notFound(developerOptions = true, wifi = true, wirelessDebugging = false))
        assertEquals(PairPlan.NotFound.WindowClosed, PairPlan.notFound(developerOptions = true, wifi = true, wirelessDebugging = true))
    }
}
