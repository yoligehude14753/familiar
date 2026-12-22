// mili 每日穿搭、回执顺序、离线和旧核行为。
// 运行 testCnDebugUnitTest --tests dev.yoli.pam.WardrobeTest。
// 只用 JUnit、协程与内存中的 RPC 响应，不读取真实账号。
package dev.yoli.pam

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.soul.DailyWear
import dev.yoli.pam.ui.soul.MILI_OUTFITS
import dev.yoli.pam.ui.soul.MOODS
import dev.yoli.pam.ui.soul.SoulPolicy
import dev.yoli.pam.ui.soul.WardrobeDay
import dev.yoli.pam.ui.soul.WardrobeState
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.time.LocalDate

class WardrobeTest {
    private val day = LocalDate.of(2026, 12, 21)
    private val initial = DailyWear("04-gingham", "thinking", rev = 1)
    private val manual = DailyWear("01-bare", "thinking", manual = true, rev = 2)

    @Test fun localDayAndHolidayRotationMatchesCore() {
        assertEquals(DailyWear("08-monochrome", "working"), DailyWear.daily(day))
        assertEquals(DailyWear("10-leopard", "playful"), DailyWear.daily(day.plusDays(1)))
        for (d in 24..25) assertEquals(DailyWear("11-christmas", "excited"), DailyWear.daily(day.withDayOfMonth(d)))
        assertEquals(DailyWear("12-new-year", "excited"), DailyWear.daily(LocalDate.of(2027, 1, 1)))
        assertEquals(13, MILI_OUTFITS.toSet().size)
        for (id in MILI_OUTFITS) {
            val next = manual.copy(outfit = id)
            assertEquals(next, DailyWear.parse(day, next.json(day)))
        }
    }

    @Test fun malformedOrYesterdayNeverWins() {
        val next = day.plusDays(1)
        assertEquals(DailyWear.daily(next), DailyWear.restore(next, manual.json(day).toString()))
        assertEquals(DailyWear.daily(day), DailyWear.restore(day, "{"))
        assertNull(DailyWear.parse(day, manual.copy(outfit = "../other").json(day)))
        assertNull(DailyWear.parse(day, manual.copy(mood = "unknown").json(day)))
        assertNull(DailyWear.parse(day, manual.copy(rev = 0).json(day)))
        assertNull(DailyWear.parse(day, JsonObject(manual.json(day) + jsonOf("manual" to "false"))))
    }

    @Test fun manualWearIsImmediatelyVisibleAndOlderEventsCannotUndoIt() = runBlocking {
        lateinit var ui: WardrobeState
        var saved: String? = null
        val calls = mutableListOf<String>()
        val w = WardrobeDay(day, null, this, { true }, { method, params ->
            assertEquals(day.toString(), params.str("date"))
            calls += method
            if (method == "wardrobe.get") initial.json(day) else {
                assertEquals(manual.outfit, params.str("outfit"))
                manual.json(day)
            }
        }, { saved = it }, { ui = it })
        w.refresh()
        assertFalse(ui.manual)
        ui.wear(manual.outfit)
        assertEquals(manual.outfit, ui.outfit)
        assertTrue(ui.manual)
        yield()
        w.receive(initial.json(day))
        w.receive(initial.copy(rev = 9).json(day.plusDays(1)))
        ui.wear(manual.outfit)
        ui.wear("../bogus")
        yield()
        assertEquals(listOf("wardrobe.get", "wardrobe.wear"), calls)
        assertEquals(manual, DailyWear.restore(day, saved))
        assertEquals(manual.outfit, ui.outfit)
    }

    @Test fun repeatedPicksAreCoalescedAndFailureRestoresLastAck() = runBlocking {
        val gate = CompletableDeferred<Unit>()
        val sent = mutableListOf<String>()
        lateinit var ui: WardrobeState
        val w = WardrobeDay(day, initial.json(day).toString(), this, { true }, { _, p ->
            sent += p.str("outfit")!!
            gate.await()
            if (sent.size > 1) throw RpcException("timeout", shown = "timeout")
            manual.json(day)
        }, {}, { ui = it })
        w.show()
        ui.wear(manual.outfit)
        yield()
        ui.wear("02-dots")
        ui.wear("05-stars")
        w.receive(manual.json(day))
        assertEquals("05-stars", ui.outfit)
        gate.complete(Unit)
        yield()
        assertEquals(listOf(manual.outfit, "05-stars"), sent)
        assertEquals(manual.outfit, ui.outfit)
        assertTrue(ui.failed)
        assertFalse(ui.localOnly)
    }

    @Test fun reconnectOrChangingAccountInvalidatesTheOldRequest() = runBlocking {
        var active = true
        var saved: String? = null
        lateinit var ui: WardrobeState
        val w = WardrobeDay(day, null, this, { active }, { _, _ ->
            active = false
            manual.json(day)
        }, { saved = it }, { ui = it })
        w.show()
        w.refresh()
        w.receive(manual.json(day))
        assertNull(saved)
        assertFalse(ui.manual)
    }

    @Test fun unknownMethodKeepsOnlyTodaysManualChoiceOnThisDevice() = runBlocking {
        var saved: String? = null
        lateinit var ui: WardrobeState
        val w = WardrobeDay(day, null, this, { true }, { _, _ -> throw RpcException("unknown_method", shown = "unsupported") },
            { saved = it }, { ui = it })
        w.refresh()
        ui.wear("09-stickers")
        yield()
        assertTrue(ui.localOnly)
        assertFalse(ui.failed)
        assertTrue(DailyWear.restore(day, saved).manual)
        assertEquals("09-stickers", DailyWear.restore(day, saved).outfit)
        assertFalse(DailyWear.restore(day.plusDays(1), saved).manual)
    }

    @Test fun freshConnectionReplacesPreResetCacheButDelayedGetCannotBeatPush() = runBlocking {
        val cached = manual.copy(rev = 90).json(day).toString()
        var saved: String? = null
        lateinit var ui: WardrobeState
        val dayOne = WardrobeDay(day, cached, this, { true }, { _, _ -> initial.json(day) }, { saved = it }, { ui = it })
        dayOne.show()
        assertEquals(manual.outfit, ui.outfit)
        dayOne.refresh()
        assertEquals(initial, DailyWear.restore(day, saved))
        val second = WardrobeDay(day, cached, this, { true }, { _, _ -> initial.json(day) }, { saved = it }, { ui = it })
        second.receive(manual.json(day))
        second.refresh()
        assertEquals(manual, DailyWear.restore(day, saved))
    }

    @Test fun offlineShowsLastConfirmedLookWithoutWriting() = runBlocking {
        lateinit var ui: WardrobeState
        val w = WardrobeDay(day, manual.json(day).toString(), this, { true }, { _, _ -> error("offline") },
            { error("offline") }, { ui = it }, online = false)
        w.show()
        assertFalse(ui.online)
        ui.wear("05-stars")
        yield()
        assertEquals(manual.outfit, ui.outfit)
        assertFalse(ui.failed)
    }

    @Test fun bothChannelsHaveEveryOutfitAndMoodInOrder() {
        val root = listOf("src", "app/src").map(::File).first { it.isDirectory }
        val bundled = SoulPolicy.parse(root.resolve("main/assets/soul_avatar.json").readText())
        for (channel in listOf("main", "global")) {
            val xml = root.resolve("$channel/res/values/strings_mili.xml").readText()
            fun labels(name: String): List<String> {
                val body = xml.substringAfter("""<string-array name="$name">""").substringBefore("</string-array>")
                return Regex("<item>([^<]+)</item>").findAll(body).map { it.groupValues[1] }.toList()
            }
            val outfits = labels("mili_outfits")
            assertEquals(MILI_OUTFITS.size, outfits.toSet().size)
            assertEquals(MOODS.size, labels("mili_moods").toSet().size)
            if (channel == "main") assertEquals(MILI_OUTFITS.map { bundled.s("mili.outfits.$it", "") }, outfits)
        }
    }
}
