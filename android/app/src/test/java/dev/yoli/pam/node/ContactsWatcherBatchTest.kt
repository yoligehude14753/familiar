// 通讯录主动上报分页：水位是最后一行的时间戳、下次只读严格更大的，页尾不能把同一时间戳的行切开，否则批量导入的联系人会丢一截。
package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ContactsWatcherBatchTest {
    private fun page(stamps: List<Long>): Int {
        var n = 0; var last: Long? = null
        for (ts in stamps) { if (!ContactsWatcher.admit(n, last, ts)) break; n++; last = ts }
        return n
    }

    @Test fun pageDoesNotSplitRowsSharingTheLastTimestamp() {
        // 150 个同时间戳（批量导入）：整批一次收下，不留下后 50 个
        assertEquals(150, page(List(150) { 7L }))
        // 前 100 个时间戳各不相同，第 101 个和第 100 个相同：多收这一个，再下一个不同就停
        val stamps = List(100) { it.toLong() } + listOf(99L, 100L, 101L)
        assertEquals(101, page(stamps))
    }

    @Test fun normalPagingAndHardCapStillBound() {
        assertEquals(100, page(List(300) { it.toLong() }))
        assertTrue(ContactsWatcher.admit(5, null, 1L))
        assertFalse(ContactsWatcher.admit(1_000, 9L, 9L))
        assertEquals(1_000, page(List(5_000) { 7L }))
    }
}
