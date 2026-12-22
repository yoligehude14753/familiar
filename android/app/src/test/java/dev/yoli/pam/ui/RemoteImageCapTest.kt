package dev.yoli.pam.ui

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.ByteArrayInputStream

/** 动态卡的外站图：整份读进内存再解码，超过上限直接放弃 */
class RemoteImageCapTest {
    @Test fun withinCapIsReadWhole() {
        val b = ByteArray(1000) { (it % 251).toByte() }
        assertArrayEquals(b, RemoteImage.readCapped(ByteArrayInputStream(b), 1000)) // 恰好等于上限也收
    }

    @Test fun overCapIsRejected() {
        val big = ByteArray(200_000) { 1 }
        assertThrows(IllegalStateException::class.java) { RemoteImage.readCapped(ByteArrayInputStream(big), 64 * 1024) }
        assertThrows(IllegalStateException::class.java) { RemoteImage.readCapped(ByteArrayInputStream(ByteArray(1001)), 1000) } // 超一个字节也拒
    }

    @Test fun capIsSaneForPhotos() { assertEquals(true, RemoteImage.MAX_BYTES in (4 * 1024 * 1024)..(64 * 1024 * 1024)) }
}
