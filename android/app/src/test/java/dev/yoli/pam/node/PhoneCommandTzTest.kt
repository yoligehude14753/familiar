package dev.yoli.pam.node

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import java.time.Instant
import java.time.ZoneId
import java.util.TimeZone

/** 手机命令的时区（T-374 / G-C8-18）：Core 的所在地在手机在线时就是手机的时区（R3-29）。
 *  带偏移的时间按那一刻，和手机在哪无关；不带偏移的按手机当地；回给模型的本地时间带手机当地的偏移。不读真实时间。 */
class PhoneCommandTzTest {
    private lateinit var saved: TimeZone

    @Before fun save() { saved = TimeZone.getDefault() }
    @After fun restore() { TimeZone.setDefault(saved) }

    private fun at(zone: String) = TimeZone.setDefault(TimeZone.getTimeZone(zone))

    @Test fun offsetTimeIsTheSameMomentWhereverThePhoneIs() {
        val beijing9 = Instant.parse("2026-11-13T01:00:00Z").toEpochMilli()
        at("Asia/Shanghai")
        assertEquals(beijing9, NodeExecutor.parseTime("2026-11-13T09:00+08:00"))
        at("Asia/Tokyo")
        assertEquals(beijing9, NodeExecutor.parseTime("2026-11-13T09:00+08:00"))  // 在北京建的提醒，到东京仍是那一刻（东京 10 点）
    }

    @Test fun localTimeIsThePhonesLocalTime() {
        at("Asia/Tokyo")
        assertEquals(Instant.parse("2026-11-13T00:00:00Z").toEpochMilli(), NodeExecutor.parseTime("2026-11-13T09:00"))
        at("America/New_York")
        assertEquals(Instant.parse("2026-11-13T14:00:00Z").toEpochMilli(), NodeExecutor.parseTime("2026-11-13T09:00"))
    }

    @Test fun dayRangeIsThePhonesLocalDay() {
        at("America/New_York")
        val start = NodeExecutor.parseTime("2026-11-01")!!
        val end = NodeExecutor.parseTime("2026-11-01", endOfDay = true)!!
        assertEquals(Instant.parse("2026-11-01T04:00:00Z").toEpochMilli(), start)  // 夏令时那天的 0 点
        assertEquals(25 * 3600_000L, end - start)  // 回拨那天有 25 小时
    }

    @Test fun localTimesSentBackCarryThePhonesOffset() {
        val ms = Instant.parse("2026-11-13T01:00:00Z").toEpochMilli()
        at("Asia/Tokyo")
        assertEquals("2026-11-13T10:00+09:00", NodeExecutor.iso(ms))
        at("America/New_York")
        assertEquals("2026-11-12T20:00-05:00", NodeExecutor.iso(ms))
        assertEquals(ZoneId.of("America/New_York"), ZoneId.systemDefault())
    }
}
