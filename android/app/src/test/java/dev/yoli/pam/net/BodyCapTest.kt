// 外链图片读取上限：超限不整份读进内存
package dev.yoli.pam.net

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.InputStream

class BodyCapTest {
    @Test fun underTheLimitReadsEverything() {
        val b = ByteArray(1000) { it.toByte() }
        assertArrayEquals(b, BodyCap.read(ByteArrayInputStream(b), -1, 1000))
        assertArrayEquals(b, BodyCap.read(ByteArrayInputStream(b), 1000, 1000))
    }

    @Test fun declaredTooBigIsRefusedWithoutReading() {
        val s = object : InputStream() { override fun read(): Int = error("must not read") }
        assertNull(BodyCap.read(s, 5_000, 1000))
    }

    @Test fun undeclaredButTooBigStopsReadingEarly() {
        var served = 0L
        val endless = object : InputStream() {
            override fun read(): Int { served++; return 1 }
            override fun read(b: ByteArray, off: Int, len: Int): Int { served += len; java.util.Arrays.fill(b, off, off + len, 1); return len }
        }
        assertNull(BodyCap.read(endless, -1, 1000))
        assertEquals(true, served <= 1000 + 16 * 1024) // 最多多读一个缓冲
    }
}
