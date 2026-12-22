// 设置项结果不明的对账（ui/PrefRecon.kt）：超时后以 Core 现在的值为准，Core 明确拒绝才退回。
package dev.yoli.pam.ui

import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Test

class PrefReconTest {
    @Test fun timeoutShowsWhatCoreHasNowNotTheOldValue() = runBlocking {
        // 点了「off」，请求超时，其实 Core 已经改成 off：页面不能退回 all
        assertEquals("off", PrefRecon.settle(RpcException("timeout"), "all") { "off" })
        assertEquals("off", PrefRecon.settle(java.io.IOException("x"), "all") { "off" })
        // 没改成：Core 还是旧值，页面也是旧值
        assertEquals("all", PrefRecon.settle(RpcException("offline"), "all") { "all" })
    }

    @Test fun coreRefusalOrUnreachableFallsBackAndRefusalSkipsReload() = runBlocking {
        var reloads = 0
        assertEquals("all", PrefRecon.settle(RpcException("bad_request", remote = true), "all") { reloads++; "off" })
        assertEquals(0, reloads)
        assertEquals("all", PrefRecon.settle(RpcException("timeout"), "all") { null })
        assertEquals("all", PrefRecon.settle(RpcException("timeout"), "all") { throw java.io.IOException("still down") })
    }
}
