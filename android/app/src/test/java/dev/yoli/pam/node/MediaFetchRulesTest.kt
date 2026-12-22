// 按需取回（D14）的两条纯规则（node/MediaTextRules.kt）：原件 id 稳定、分段名按 media_origins / media_parts 契约、长录音分批投。
package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaFetchRulesTest {
    @Test fun `origin id is stable per file and follows the contract`() {
        val a = MediaTextRules.originOf(101, 20_480_000, 1_700_000_000_000)
        assertEquals(a, MediaTextRules.originOf(101, 20_480_000, 1_700_000_000_000))
        assertTrue(Regex("^a101-[0-9a-f]{8}$").matches(a))
        assertNotEquals(a, MediaTextRules.originOf(101, 20_480_000, 1_700_000_001_000)) // 文件改过就是新原件
    }

    @Test fun `640 seconds becomes three parts named per the contract`() {
        val origin = "a101-1a2b3c4d"
        val parts = MediaTextRules.partsOf(origin, durationMs = 640_000, sizeBytes = 20_480_000, maxSeconds = 300)
        assertEquals(listOf("a101-1a2b3c4d-p001of003", "a101-1a2b3c4d-p002of003", "a101-1a2b3c4d-p003of003"), parts.map { it.name })
        assertEquals(listOf(0L, 300_000L, 600_000L), parts.map { it.startMs })
        assertEquals(listOf(300_000L, 600_000L, 640_000L), parts.map { it.endMs })
        assertTrue(parts.all { Regex("^[A-Za-z0-9_-]{1,80}$").matches(it.name) }) // Core 的 media_text.NAME_RE
    }

    @Test fun `short recording is one part and unknown duration falls back to bytes`() {
        assertEquals(listOf("a9-deadbeef-p001of001"), MediaTextRules.partsOf("a9-deadbeef", 61_000, 2_048_000, 300).map { it.name })
        val byBytes = MediaTextRules.partsOf("a9-deadbeef", durationMs = 0, sizeBytes = 600L * 32_000, maxSeconds = 300)
        assertEquals(2, byBytes.first().total)
    }

    @Test fun `one fetch posts at most twelve parts and can continue`() {
        val first = MediaTextRules.partsOf("a7-00000001", durationMs = 4 * 3600_000, sizeBytes = 0, maxSeconds = 300)
        assertEquals(MediaTextRules.PARTS_PER_FETCH, first.size)
        assertEquals(48, first.first().total)
        val next = MediaTextRules.partsOf("a7-00000001", durationMs = 4 * 3600_000, sizeBytes = 0, maxSeconds = 300, fromPart = 13)
        assertEquals(13, next.first().no)
        assertEquals(12, next.size) // 13..24
        assertEquals(24, next.last().no)
    }
}
