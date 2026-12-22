package dev.yoli.pam.node

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.ZoneId

class SummariesTest {
    private val day = DataBackfill.DAY_MS
    private fun JsonObject.n(k: String) = this[k]!!.jsonPrimitive.int

    @Test fun contactsCountsAndCompanies() {
        val now = 100 * day
        val rows = listOf(
            Summaries.Person("张三", true, now - day, 2, 1, "字节"),
            Summaries.Person("李四", false, now - 40 * day, 1, 0, "字节"),
            Summaries.Person("王五", false, now - 2 * day, 0, 1, "腾讯"),
        )
        val o = Summaries.contacts(rows, now)
        assertEquals(3, o.n("total"))
        assertEquals(1, o.n("starred"))
        assertEquals(2, o.n("with_phone"))
        assertEquals(2, o.n("with_email"))
        assertEquals(2, o.n("updated_30d"))
        val companies = o["companies"] as JsonArray
        assertEquals(1, companies.size) // 只列 ≥2 人的公司
        assertEquals("字节", companies[0].jsonObject["company"]!!.jsonPrimitive.content)
        assertEquals("王五", (o["recently_updated"] as JsonArray)[1].jsonObject["name"]!!.jsonPrimitive.content)
    }

    @Test fun photosBucketsAndPlaces() {
        val zone = ZoneId.of("Asia/Shanghai")
        val t0 = java.time.LocalDate.of(2026, 10, 30).atStartOfDay(zone).toInstant().toEpochMilli()
        val rows = listOf(
            Summaries.Photo(t0, "Camera", "camera", 31.2304, 121.4737),
            Summaries.Photo(t0 + 3_600_000, "Camera", "camera", 31.2310, 121.4740),
            Summaries.Photo(t0 + 3 * day, "Screenshots", "screenshots"),
            Summaries.Photo(t0 + 4 * day, "Camera", "camera", 39.9042, 116.4074),
        )
        val o = Summaries.photos(rows, t0, t0 + 10 * day, zone, locSampled = 3)
        assertEquals(4, o.n("total"))
        val byMonth = o["by_month"] as JsonObject
        assertEquals(2, byMonth["2026-10"]!!.jsonPrimitive.int)
        assertEquals(2, byMonth["2026-11"]!!.jsonPrimitive.int)
        assertTrue(o["by_day"] is JsonObject)
        val places = o["places"] as JsonArray
        assertEquals(2, places.size)
        assertEquals(2, places[0].jsonObject.n("count")) // 上海两张聚成一处
        assertEquals(3, o.n("location_found"))
        assertEquals(3, (o["sources"] as JsonObject)["camera"]!!.jsonPrimitive.int)
        assertEquals("Camera", (o["albums"] as JsonArray)[0].jsonObject["album"]!!.jsonPrimitive.content)
    }

    @Test fun photosLongRangeHasNoByDay() {
        val o = Summaries.photos(emptyList(), 0, 100 * day, ZoneId.of("UTC"), 0)
        assertEquals(JsonNull, o["by_day"])
        assertEquals(0, o.n("total"))
    }

    @Test fun usageSortsAndDropsUnderOneMinute() {
        val rows = listOf(
            Summaries.AppUsage("a", "A", 30_000, 0),
            Summaries.AppUsage("b", "微信", 90 * 60_000L, 1),
            Summaries.AppUsage("c", "C", 5 * 60_000L, 1),
        )
        val o = Summaries.usage(rows, limit = 1)
        assertEquals(95, o.n("total_minutes"))
        assertEquals(2, o.n("app_count"))
        val apps = o["apps"] as JsonArray
        assertEquals(1, apps.size)
        assertEquals("微信", apps[0].jsonObject["app_name"]!!.jsonPrimitive.content)
    }

    @Test fun appsListRecentFirstWithUsage() {
        val launchers = mapOf("com.sankuai.meituan" to "美团", "com.tencent.mm" to "微信", "com.xunmeng.pinduoduo" to "拼多多")
        val use = mapOf(
            "com.tencent.mm" to Summaries.AppUsage("com.tencent.mm", "", 120 * 60_000L, 2_000),
            "com.sankuai.meituan" to Summaries.AppUsage("com.sankuai.meituan", "", 3 * 60_000L, 1_000),
        )
        val o = Summaries.apps(launchers, use, limit = 10)
        assertEquals(3, o.n("count"))
        assertEquals("true", o["usage_access"]!!.jsonPrimitive.content)
        val apps = (o["apps"] as JsonArray).map { it.jsonObject }
        assertEquals(listOf("微信", "美团", "拼多多"), apps.map { it["app_name"]!!.jsonPrimitive.content })
        assertEquals(120, apps[0]["minutes"]!!.jsonPrimitive.int)
        assertEquals(JsonNull, apps[2]["last_used"])
    }

    @Test fun appsListWithoutUsageAccessSortsByName() {
        val o = Summaries.apps(mapOf("b" to "B", "a" to "A"), null, limit = 1)
        assertEquals(2, o.n("count"))
        assertEquals("false", o["usage_access"]!!.jsonPrimitive.content)
        val apps = o["apps"] as JsonArray
        assertEquals(1, apps.size)
        assertEquals("A", apps[0].jsonObject["app_name"]!!.jsonPrimitive.content)
        assertEquals(JsonNull, apps[0].jsonObject["minutes"])
    }
}
