// 分享算力的状态（ui/ShareScreens.kt ShareCode.state）：模型页入口和分享页同一个来源（bugs-0.3.9.1 Mac 第二轮 M14：
// 模型页写「未开启」而分享页写「已连接」）。新 Core 下发 share.list.status.state 就照用；旧 Core 没有时按中继和进行中分享数推。
package dev.yoli.pam

import dev.yoli.pam.ui.ShareCode
import org.junit.Assert.assertEquals
import org.junit.Test

class ShareStatusTest {
    @Test fun coreStateWins() {
        assertEquals("active", ShareCode.state("active", configured = true, connected = false, activeShares = 0))
    }

    @Test fun fallbackForOldCore() {
        assertEquals("no_relay", ShareCode.state(null, configured = false, connected = null, activeShares = 2))
        assertEquals("offline", ShareCode.state("", configured = true, connected = false, activeShares = 2))
        assertEquals("idle", ShareCode.state(null, configured = true, connected = true, activeShares = 0))
        assertEquals("active", ShareCode.state(null, configured = true, connected = true, activeShares = 1))
    }
}
