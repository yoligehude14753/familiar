// 录音分段 / 原件指纹 / 送成没送成 的纯规则（node/MediaTextParts.kt）：切段计划、段名格式、同一原件各段同一个 origin、原件变了换 origin、
// 只有 200 和「409 已存在」能 mark。不碰 Android，纯 JVM 跑：./gradlew :app:testDebugUnitTest --tests '*MediaTextPartsTest*'
package dev.yoli.pam.node

import dev.yoli.pam.node.MediaTextParts.Verdict
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaTextPartsTest {
    private val nameRe = Regex("^[A-Za-z0-9_-]{1,80}$")

    @Test fun `one recording of 600 s becomes two 300 s parts`() {
        val p = MediaTextParts.plan(600_000L)
        assertEquals(listOf(1 to 2, 2 to 2), p.map { it.no to it.total })
        assertEquals(listOf(0L, 300_000L), p.map { it.startMs })
        assertEquals(listOf(300_000L, 600_000L), p.map { it.endMs })
    }

    @Test fun `parts are contiguous, cover the whole file and never exceed the byte cap`() {
        val dur = 1_234_567L
        val p = MediaTextParts.plan(dur)
        assertEquals(0L, p.first().startMs)
        assertEquals(dur, p.last().endMs)
        p.zipWithNext().forEach { (a, b) -> assertEquals(a.endMs, b.startMs) }
        p.forEach {
            assertTrue("第 ${it.no} 段空了", it.endMs > it.startMs)
            assertTrue("第 ${it.no} 段 ${it.bytes} B 超过上限", it.bytes <= MediaTextParts.PART_BYTES)
        }
        assertEquals(MediaTextParts.PART_BYTES, 9_632_000) // Core 那一侧的 cap 别悄悄改
    }

    @Test fun `exact multiple, one second over, unknown duration`() {
        assertEquals(1, MediaTextParts.plan(300_000L).size)
        val over = MediaTextParts.plan(300_001L)
        assertEquals(2, over.size)
        assertEquals(1L, over[1].endMs - over[1].startMs) // 尾巴一秒也单独成段，不丢
        assertTrue(MediaTextParts.plan(0L).isEmpty())
        assertTrue(MediaTextParts.plan(-5L).isEmpty())
    }

    @Test fun `a maxMs above 300 s is clamped so the byte cap still holds`() {
        val p = MediaTextParts.plan(900_000L, maxMs = 3_600_000L)
        assertEquals(3, p.size)
        assertEquals(300_000L, p[0].endMs - p[0].startMs)
        p.forEach { assertTrue(it.bytes <= MediaTextParts.PART_BYTES) }
    }

    @Test fun `a part width follows Core's max_seconds so a smaller max_seconds never 413s`() {
        // Core 的 cap = max_seconds × 32,000 + 32,000（entry/ingest_http.py）；max_seconds 配成 120 s 时，
        // 固定 300 s 的段（9,600,000 B）必回 413，而 413 不 mark —— 所以段宽要跟着 max_seconds 收
        val p = MediaTextParts.plan(600_000L, maxMs = 120_000L)
        assertEquals(5, p.size)
        val cap = 120 * 32_000 + 32_000
        p.forEach { assertTrue("第 ${it.no} 段 ${it.bytes} B 超过 Core 的 cap $cap", it.bytes <= cap) }
        assertEquals(600_000L, p.last().endMs)
        assertEquals(p.map { it.no to it.total }, p.map { it.no to 5 })
    }

    @Test fun `part names follow file_id-p k of n and stay legal for Core`() {
        val origin = MediaTextParts.originId(MediaTextParts.key(MediaTextRules.RECORDINGS, 12345L), "s1000m2000d600000")
        val p = MediaTextParts.plan(600_000L)
        val names = p.map { MediaTextParts.name(origin, it) }
        assertEquals("$origin-p1of2", names[0])
        assertEquals("$origin-p2of2", names[1])
        assertEquals(2, names.toSet().size)
        names.forEach {
            assertTrue("$it 不合 Core 的正则", nameRe.matches(it))
            assertTrue(it, MediaTextParts.nameOk(it))
        }
    }

    @Test fun `same original keeps one origin for every part, changed original gets a new one`() {
        val key = MediaTextParts.key(MediaTextRules.RECORDINGS, 7L)
        val ver = MediaTextParts.cheapVer(4_000_000L, 1_700_000_000_000L, 600_000L)
        val origin = MediaTextParts.originId(key, MediaTextParts.contentVer(ver, null))
        // 同一原件：每次算都一样（段名稳定，Core 按 name 去重才不会多出第二条）
        assertEquals(origin, MediaTextParts.originId(key, MediaTextParts.contentVer(ver, null)))
        // 原件变了：字节数变 / 修改时间变 / 时长变，任一个都换 origin
        listOf(
            MediaTextParts.cheapVer(4_000_001L, 1_700_000_000_000L, 600_000L),
            MediaTextParts.cheapVer(4_000_000L, 1_700_000_001_000L, 600_000L),
            MediaTextParts.cheapVer(4_000_000L, 1_700_000_000_000L, 601_000L),
        ).forEach { assertNotEquals(origin, MediaTextParts.originId(key, MediaTextParts.contentVer(it, null))) }
        // 换了 sha256 也一样换
        assertNotEquals(origin, MediaTextParts.originId(key, MediaTextParts.contentVer(ver, "ab".repeat(32))))
        assertTrue(origin.length <= 40 + 1 + 8)
        assertTrue(MediaTextParts.nameOk(MediaTextParts.name(origin, MediaTextParts.Part(99, 99, 0, 1))))
    }

    @Test fun `content_ver carries the size, mtime and duration, and a sha256 only when affordable`() {
        assertEquals("s1000m2000d3000", MediaTextParts.cheapVer(1_000L, 2_000L, 3_000L))
        assertEquals("s0m0d0", MediaTextParts.cheapVer(-1L, -1L, -1L))
        assertEquals("s1m2d3", MediaTextParts.contentVer("s1m2d3", null))
        assertTrue(MediaTextParts.contentVer("s1m2d3", "AB".repeat(32)).startsWith("s1m2d3.habab"))
        assertFalse(MediaTextParts.shaAffordable(0L))
        assertTrue(MediaTextParts.shaAffordable(1L))
        assertTrue(MediaTextParts.shaAffordable(MediaTextParts.SHA_MAX_BYTES))
        assertFalse(MediaTextParts.shaAffordable(MediaTextParts.SHA_MAX_BYTES + 1))
    }

    @Test fun `ids are safe for the name regex and never empty`() {
        assertEquals("m", MediaTextParts.safe(""))
        assertEquals("01m4a", MediaTextParts.safe("录音 01.m4a")) // 只留 A-Za-z0-9_-
        assertEquals("a1-2", MediaTextParts.safe("a1-2"))
        assertEquals(20, MediaTextParts.safe("x".repeat(200), 20).length)
        val weird = MediaTextParts.originId(MediaTextParts.safe("C:/录音/01.m4a", 40), "s1m2d3")
        assertTrue(weird, MediaTextParts.nameOk(MediaTextParts.name(weird, MediaTextParts.Part(1, 1, 0, 1))))
    }

    @Test fun `only 200 and a dedup 409 may mark, a read_disabled 409 must stop the round`() {
        assertEquals(Verdict.Done, MediaTextParts.verdict(200, null))
        assertEquals(Verdict.Stop, MediaTextParts.verdict(409, "read_disabled")) // core: err(409, "read_disabled")
        assertEquals(Verdict.Stop, MediaTextParts.verdict(409, null)) // 错误体读不出来：不 mark，下一轮按稳定 name 重投
        assertEquals(Verdict.Exists, MediaTextParts.verdict(409, "duplicate")) // 将来按 content_hash 去重回的 409
    }

    @Test fun `400 413 415 are never marked, they are not retried in the same round`() {
        listOf(400, 413, 415).forEach { assertEquals("HTTP $it", Verdict.Reject, MediaTextParts.verdict(it, "bad_request")) }
        assertEquals(Verdict.Reject, MediaTextParts.verdict(422, null))
    }

    @Test fun `network errors and 5xx are retried, auth and route problems stop the round`() {
        listOf(0, 408, 425, 429, 500, 502, 504, 599).forEach { assertEquals("HTTP $it", Verdict.Retry, MediaTextParts.verdict(it, null)) }
        listOf(401, 403, 404, 499, 503, 507).forEach { assertEquals("HTTP $it", Verdict.Stop, MediaTextParts.verdict(it, null)) }
    }

    @Test fun `core error bodies are parsed, junk is ignored`() {
        assertEquals("read_disabled", MediaTextParts.errCodeOf("""{"error":{"code":"read_disabled","message":"关了"}}"""))
        assertNull(MediaTextParts.errCodeOf("""{"ok":true}"""))
        assertNull(MediaTextParts.errCodeOf("not json"))
        assertNull(MediaTextParts.errCodeOf(null))
        assertNull(MediaTextParts.errCodeOf(""))
    }

    @Test fun `a 300 s part is 9_600_000 bytes of 16 kHz mono pcm`() {
        assertEquals(9_600_000, MediaTextParts.msToBytes(300_000L))
        assertEquals(32, MediaTextParts.msToBytes(1L))
        assertEquals(0, MediaTextParts.msToBytes(-1L))
        assertTrue(MediaTextParts.msToBytes(MediaTextParts.PART_MS) <= MediaTextParts.PART_BYTES)
    }
}
