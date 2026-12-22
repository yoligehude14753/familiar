package dev.yoli.pam.adb

import dev.yoli.pam.adb.AdbPairingException.Reason
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class AdbPairPortTest {
    private val tried = mutableListOf<Int>()
    private val timeouts = mutableListOf<Int>()
    private var scanned = 0
    private var scanSkip: Set<Int> = emptySet()

    private fun picker(mdns: List<Int>, scan: List<Int>, mdnsThrows: Boolean = false) = AdbPairPort(
        { _, _ -> if (mdnsThrows) error("nsd unavailable") else mdns },
        { skip -> scanned++; scanSkip = skip; scan.filter { it !in skip } },
    )

    private fun opener(vararg good: Int, wrongCode: Set<Int> = emptySet()): suspend (Int, Int) -> String = { port, timeout ->
        tried += port
        timeouts += timeout
        when (port) {
            in good -> "paired@$port"
            in wrongCode -> throw AdbPairingException(Reason.WRONG_CODE, "wrong code")
            else -> throw AdbPairingException(Reason.CONNECT_FAILED, "refused")
        }
    }

    @Test
    fun knownPortFirstThenNothingElseIsAsked() = runTest {
        assertEquals("paired@4001", picker(listOf(4002), listOf(4003)).pair(4001, opener(4001)))
        assertEquals(listOf(4001), tried)
        assertEquals(0, scanned)
    }

    @Test
    fun mdnsFindsItWithoutScanning() = runTest {
        assertEquals("paired@4002", picker(listOf(4002), listOf(4003)).pair(null, opener(4002)))
        assertEquals(0, scanned)
    }

    @Test
    fun mdnsBlockedFallsBackToLocalScan() = runTest {
        assertEquals("paired@4003", picker(emptyList(), listOf(4003)).pair(null, opener(4003)))
        assertEquals(1, scanned)
        assertEquals(listOf(4003), tried)
    }

    @Test
    fun mdnsThrowingCountsAsNothingFound() = runTest {
        assertEquals("paired@4003", picker(emptyList(), listOf(4003), mdnsThrows = true).pair(null, opener(4003)))
    }

    @Test
    fun scanSkipsPortsAlreadyTriedAndGivesEachScannedPortASmallTimeout() = runTest {
        assertEquals("paired@4005", picker(listOf(4002), listOf(4002, 4004, 4005)).pair(4001, opener(4005)))
        assertEquals(listOf(4001, 4002, 4004, 4005), tried)
        assertEquals(setOf(4001, 4002), scanSkip)
        assertEquals(listOf(15_000, 15_000, 4_000, 4_000), timeouts)
    }

    @Test
    fun wrongCodeStopsAtOnceBecauseThePortIsRight() = runTest {
        try {
            picker(listOf(4002), listOf(4003)).pair(null, opener(wrongCode = setOf(4002)))
            fail()
        } catch (e: AdbPairingException) {
            assertEquals(Reason.WRONG_CODE, e.reason)
        }
        assertEquals(listOf(4002), tried)
        assertEquals(0, scanned)
    }

    @Test
    fun nothingFoundAnywhereIsNotFoundNotAPortQuestion() = runTest {
        try {
            picker(emptyList(), emptyList()).pair(null, opener())
            fail()
        } catch (e: AdbPairingException) {
            assertEquals(Reason.NOT_FOUND, e.reason)
        }
    }

    @Test
    fun scannedPortsThatFailAreNotReportedAsAClosedWindow() = runTest {
        try {
            picker(emptyList(), listOf(4003, 4004)).pair(null, opener())
            fail()
        } catch (e: AdbPairingException) {
            assertEquals(Reason.NOT_FOUND, e.reason)
        }
        assertEquals(listOf(4003, 4004), tried)
    }

    @Test
    fun aPortThatMdnsFoundButRefusedIsReportedAsClosedWindow() = runTest {
        try {
            picker(listOf(4002), emptyList()).pair(null, opener())
            fail()
        } catch (e: AdbPairingException) {
            assertTrue(e.reason == Reason.CONNECT_FAILED)
        }
    }
}
