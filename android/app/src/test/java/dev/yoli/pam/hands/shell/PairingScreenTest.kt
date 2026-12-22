// 出处：Mika core/src/test/kotlin/com/wangzan101/mika/core/shell/PairingScreenTest.kt（Apache-2.0，Copyright 2026 wangzan101，commit 7172c91；见 third_party/mika/）。改动：包名换成 Familiar 的，去掉 Familiar 没搬的部分。
package dev.yoli.pam.hands.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PairingScreenTest {
    private fun read(vararg texts: String) = PairingScreen.read(texts.toList())

    @Test
    fun readsCodeAndPortFromATypicalPairingWindow() {
        val r = read("Pair with device", "Wi-Fi pairing code", "482 913", "IP address & Port", "192.168.1.23:37145", "Cancel")
        assertEquals(PairingScreenReading("482913", 37145), r)
    }

    @Test
    fun codeMustBeTheWholeTextExactlySixDigits() {
        assertEquals("123456", read("123456").code)
        assertEquals("123456", read("  12 34 56 ").code)
        assertEquals("123456", read("123 456").code)
        assertNull(read("12345").code)
        assertNull(read("1234567").code)
        assertNull(read("代码 123456").code)
        assertNull(read("123-456").code)
        assertNull(read("20241024").code)
        assertNull(read("12:30").code)
        assertNull(read("13").code)
    }

    @Test
    fun ignoresVersionNumbersTimesAndOtherNumbers() {
        val r = read("Android 13", "12:30", "Version 13.0.1", "100%", "482913", "Build 1234567", "10.0.0.5:5555")
        assertEquals(PairingScreenReading("482913", 5555), r)
    }

    @Test
    fun twoDifferentCodesOnOneWindowAreAmbiguous() {
        assertNull(read("111111", "222222", "10.0.0.2:40000").code)
        // 同一个码出现两次(比如标题和正文)不算歧义
        assertEquals("111111", read("111111", "111 111").code)
    }

    @Test
    fun portPatterns() {
        assertEquals(37000, read("192.168.0.4:37000").port)
        assertEquals(37000, read("IP 地址和端口\n192.168.0.4:37000").port)
        assertEquals(41001, read("[fe80::1c2d:3eff:fe4f:5a6b]:41001").port)
        assertEquals(41001, read("[fe80::1%wlan0]:41001").port)
        assertEquals(1, read("10.0.0.1:1").port)
        assertEquals(65535, read("10.0.0.1:65535").port)
        assertNull(read("10.0.0.1:0").port)
        assertNull(read("10.0.0.1:65536").port)
        assertNull(read("10.0.0.1:123456").port)
        assertNull(read("300.1.1.1:4000").port)
        assertNull(read("12:30").port)
        assertNull(read("1.2.3:4000").port)
        assertNull(read("fe80::1:4000").port)
        assertNull(read("v1.2.3.4:5000a").port)
    }

    @Test
    fun twoDifferentPortsOnOneWindowAreAmbiguous() {
        assertNull(read("192.168.0.4:37000", "192.168.0.4:41000").port)
        assertEquals(37000, read("192.168.0.4:37000", "192.168.0.4:37000").port)
    }

    @Test
    fun nothingToRead() {
        assertEquals(PairingScreenReading(null, null), read())
        assertEquals(PairingScreenReading(null, null), read("", "  ", "Wireless debugging"))
    }
}
