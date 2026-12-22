package dev.yoli.pam.node

import dev.yoli.pam.proto.jsonOf
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DataBackfillTest {
    private class MemStore : DataBackfill.Store {
        val cur = HashMap<String, String>()
        val done = HashSet<String>()
        val part = HashSet<String>()
        val acc = HashMap<String, String>()
        override fun cursor(source: String) = cur[source] ?: ""
        override fun setCursor(source: String, c: String) { cur[source] = c }
        override fun done(source: String) = source in done
        override fun setDone(source: String) { done += source; part -= source; cur.remove(source) }
        override fun partial(source: String) = source in part
        override fun setPartial(source: String) { part += source; cur.remove(source) }
        override fun access(source: String) = acc[source]
        override fun setAccess(source: String, a: String) { acc[source] = a }
        override fun reset(source: String) { done -= source; part -= source; cur.remove(source); acc.remove(source) }
    }

    /** 假数据源：ids 0..total-1，每页 size 条，水位 = 已读条数 */
    private fun pager(total: Int, size: Int): (String) -> DataBackfill.Page = { c ->
        val from = c.toIntOrNull() ?: 0
        val to = minOf(total, from + size)
        DataBackfill.Page((from until to).map { jsonOf("i" to it) }, if (to - from < size) null else to.toString())
    }

    @Test fun reportsAllPagesAndMarksDoneOnLast() = runBlocking {
        val st = MemStore()
        val sent = mutableListOf<Pair<Int, Boolean>>()
        val ok = DataBackfill.runSource("sms", st, pager(250, 100), { items, done, _ -> sent += items.size to done; true }, pauseMs = 0)
        assertTrue(ok)
        assertEquals(listOf(100 to false, 100 to false, 50 to true), sent)
        assertTrue(st.done("sms"))
        assertEquals("", st.cursor("sms"))
    }

    @Test fun exactMultipleSendsEmptyDoneBatch() = runBlocking {
        val st = MemStore()
        val sent = mutableListOf<Pair<Int, Boolean>>()
        DataBackfill.runSource("contacts", st, pager(200, 100), { items, done, _ -> sent += items.size to done; true }, pauseMs = 0)
        assertEquals(listOf(100 to false, 100 to false, 0 to true), sent)
    }

    @Test fun failureKeepsCursorAtLastSuccessAndResumes() = runBlocking {
        val st = MemStore()
        var calls = 0
        val first = DataBackfill.runSource("call_log", st, pager(300, 100), { _, _, _ -> ++calls < 2 }, pauseMs = 0)
        assertFalse(first)
        assertEquals("100", st.cursor("call_log"))
        assertFalse(st.done("call_log"))
        val seen = mutableListOf<Int>()
        val second = DataBackfill.runSource("call_log", st, pager(300, 100), { items, _, _ -> items.firstOrNull()?.let { seen += (it["i"].toString().toInt()) }; true }, pauseMs = 0)
        assertTrue(second)
        assertEquals(listOf(100, 200), seen) // 从失败那批接着报，不重报第一批
    }

    @Test fun doneSourceIsSkipped() = runBlocking {
        val st = MemStore().also { it.done += "calendar" }
        var sent = 0
        assertTrue(DataBackfill.runSource("calendar", st, pager(10, 100), { _, _, _ -> sent++; true }, pauseMs = 0))
        assertEquals(0, sent)
    }

    @Test fun stopsWhenSwitchedOff() = runBlocking {
        val st = MemStore()
        var n = 0
        val ok = DataBackfill.runSource("sms", st, pager(500, 100), { _, _, _ -> true }, keepGoing = { n++ < 2 }, pauseMs = 0)
        assertFalse(ok)
        assertEquals("200", st.cursor("sms"))
    }

    @Test fun emptyMiddlePageIsNotSent() = runBlocking {
        val st = MemStore()
        val pages = mapOf("" to DataBackfill.Page(emptyList(), "1"), "1" to DataBackfill.Page(listOf(JsonObject(emptyMap())), null))
        val sent = mutableListOf<Pair<Int, Boolean>>()
        DataBackfill.runSource("sms", st, { pages.getValue(it) }, { items, done, _ -> sent += items.size to done; true }, pauseMs = 0)
        assertEquals(listOf(1 to true), sent)
    }

    /** 全量：起点时间不设下限（0），从当前最大 _ID 往下读；续读照水位，不再查最大 _ID */
    @Test fun idWindowFirstTimeAndResume() {
        val now = 1_000L * DataBackfill.DAY_MS
        val (since, ceil, below) = DataBackfill.idWindow("", now) { 42L }
        assertEquals(0L, since)
        assertEquals(42L, ceil)
        assertEquals(43L, below)
        assertEquals(Triple(0L, 42L, 17L), DataBackfill.idWindow("$now|42|17", now) { error("不该再查") })
    }

    @Test fun corePacingFromReply() {
        assertEquals(60_000L, DataBackfill.waitMs(kotlinx.serialization.json.Json.parseToJsonElement("""{"accepted":1,"history":{"batch":100,"wait_ms":60000,"yield":true}}""").let { it as kotlinx.serialization.json.JsonObject }))
        assertEquals(DataBackfill.PAUSE_MS, DataBackfill.waitMs(kotlinx.serialization.json.JsonObject(emptyMap())))
    }

    @Test fun nextPauseIsAskedEveryBatch() = runBlocking {
        var asked = 0
        DataBackfill.runSource("sms", MemStore(), pager(250, 100), { _, _, _ -> true }, nextPause = { asked++; 0L })
        assertEquals(2, asked)
    }

    /** T1：短信回填 0 条。短信库的条件不能用 ? 绑定（绑定值是字符串，列没有整数类型时比较恒假），数字直接写进语句 */
    @Test fun smsSelectionsInlineNumbersInsteadOfBinding() {
        assertEquals("_id<5085 AND date>=1786573573000", DataBackfill.smsWindow(5085, 1786573573000))
        assertEquals("_id>5084", DataBackfill.smsAfter(5084))
    }

    @Test fun calendarWindowIsAllPastPlusOneYear() {
        val (a, b) = DataBackfill.calendarWindow(100 * DataBackfill.DAY_MS)
        assertEquals(0L, a)
        assertEquals(465 * DataBackfill.DAY_MS, b)
    }

    @Test fun partialLastBatchIsNotDone() = runBlocking {
        val st = MemStore()
        val sent = mutableListOf<Triple<Int, Boolean, String?>>()
        val ok = DataBackfill.runSource("sms", st, pager(150, 100), { items, done, why -> sent += Triple(items.size, done, why); true },
            pauseMs = 0, partial = { SmsAccess.PARTIAL_HIDDEN })
        assertTrue(ok)
        assertEquals(listOf(Triple(100, false, null), Triple(50, false, SmsAccess.PARTIAL_HIDDEN)), sent)
        assertFalse(st.done("sms"))
        assertTrue(st.partial("sms"))
        // 读取范围没变：不再重跑
        var again = 0
        DataBackfill.runSource("sms", st, pager(150, 100), { _, _, _ -> again++; true }, pauseMs = 0)
        assertEquals(0, again)
    }

    @Test fun partialAskedOnlyOnLastPage() = runBlocking {
        val st = MemStore()
        var asked = 0
        DataBackfill.runSource("sms", st, pager(250, 100), { _, _, _ -> true }, pauseMs = 0, partial = { asked++; null })
        assertEquals(1, asked)
        assertTrue(st.done("sms"))
    }

    @Test fun accessChangeRestartsBackfill() {
        assertFalse(DataBackfill.needsRestart(done = false, partial = false, access = null, now = "a")) // 还没跑过
        assertFalse(DataBackfill.needsRestart(done = true, partial = false, access = "a", now = "a"))
        assertTrue(DataBackfill.needsRestart(done = true, partial = false, access = "a", now = "b"))
        assertTrue(DataBackfill.needsRestart(done = false, partial = true, access = "a", now = "b"))
        assertTrue(DataBackfill.needsRestart(done = true, partial = false, access = null, now = "a")) // 旧版本的 done 没记范围
    }

    @Test fun prepareResetsWhenAccessChangesAndRecordsIt() {
        val st = MemStore()
        assertTrue(DataBackfill.prepare(st, "sms", "sms:1:0:-"))
        assertEquals("sms:1:0:-", st.access("sms"))
        st.setCursor("sms", "1|2|3"); st.setPartial("sms")
        assertFalse(DataBackfill.prepare(st, "sms", "sms:1:0:-")) // 没读全但范围没变：等
        assertTrue(DataBackfill.prepare(st, "sms", "sms:1:1:-")) // 用户开了通知类短信：从头来
        assertFalse(st.partial("sms"))
        assertEquals("", st.cursor("sms"))
        assertEquals("sms:1:1:-", st.access("sms"))
        st.setDone("sms")
        assertFalse(DataBackfill.prepare(st, "sms", "sms:1:1:-"))
    }

    @Test fun backfillSourcesIncludePhotos() {
        assertEquals(setOf("contacts", "calendar", "sms", "call_log", "photos"), DataSources.Source.entries.filter { it.backfill }.map { it.id }.toSet())
        assertTrue(DataSources.DEFAULT_ON)
        assertEquals("phone", DataSources.MODULE)
    }
}
