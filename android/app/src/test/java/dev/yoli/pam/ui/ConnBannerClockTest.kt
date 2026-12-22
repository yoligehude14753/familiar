// ConnBanner「每秒整块重组 → ANR」（D2 trace：ConnBannerKt$ConnBanner$1$1.invokeSuspend(ConnBanner.kt:53)）的量化证据。
// 「重组次数」= 1（首帧）+ 时钟醒来的次数，醒来次数由 ConnBannerClock.connBannerNextWakeMs 决定；
// 这里照 ui/ConnBanner.kt 里 LaunchedEffect 的样子把循环跑一遍来数，不碰 Android、不碰 Compose 运行时。
// 证据边界：JVM 单测（仓库没有 androidTest / 端上重组计数），端上只对比帧数与 CPU（见报告 ④⑥）。
package dev.yoli.pam.ui

import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.Restart
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class ConnBannerClockTest {

    /** 照 ui/ConnBanner.kt 的时钟循环跑 [seconds] 秒，返回重组次数（首帧 + 醒来次数）。
     *  fromMs = 进这段窗口时已经等了多久（模拟「断了一会儿之后才看」）。 */
    private fun composesOver(
        seconds: Int,
        conn: ConnState,
        everUp: Boolean = true,
        online: Boolean = true,
        restarting: Restart? = null,
        fromMs: Long = 0L,
    ): Int {
        var waited = fromMs
        var composes = 1
        val horizon = fromMs + seconds * 1000L
        while (true) {
            val next = connBannerNextWakeMs(waited, conn, everUp, online, restarting) ?: break
            if (waited + next > horizon) break
            waited += next
            composes++
        }
        return composes
    }

    @Test
    fun `断线 120 秒只在两道门槛处重组（旧实现每秒一次 = 121 次）`() {
        // 旧实现：LaunchedEffect { while (true) { delay(1000); tick++ } } + remember(tick) → 120 s 里 120 次重组
        val oldComposes = 1 + 120
        val newComposes = composesOver(120, ConnState.Connecting(0), everUp = true, online = true)
        // 只有 5 s（静默期结束，横幅出现）和 30 s（变成「暂时连不上」+ 重试）两次可见变化
        assertEquals(3, newComposes)
        assertEquals(oldComposes, 121)
        assertEquals(oldComposes - newComposes, 118)
    }

    @Test
    fun `状态本来就不变的 120 秒里重组 0 次（只剩首帧）`() {
        // 鉴权被拒：过了 5 s 静默期以后文案恒定，时间再走也不变
        assertEquals(1, composesOver(120, ConnState.AuthFailed("expired"), fromMs = CONN_QUIET_MS))
        // 已经攒够 5 次失败：本来就按「连不上」显示
        assertEquals(1, composesOver(120, ConnState.Connecting(CONN_UNREACHABLE_FAILS), fromMs = CONN_QUIET_MS))
        // 没联网：恒定文案（网络回来由 ConnectivityManager 回调推，不在这里等时间）
        assertEquals(1, composesOver(120, ConnState.Waiting(0, 500, "no_route"), online = false))
        // 连着：横幅整块不显示
        assertEquals(1, composesOver(120, ConnState.Connected("core-1")))
        // 计划内重启「即将重启」：由 restarting 推送，不看时间
        assertEquals(1, composesOver(120, ConnState.Connected("core-1"), restarting = Restart.Soon))
    }

    @Test
    fun `连上过与没连上过只差文案，不看时间`() {
        // 取两道门槛之间（过 5 s 静默期、还没到 30 s），这时只有「连上过没有」影响文案
        assertEquals(ConnBannerStage.Connecting, connBannerStage(ConnState.Waiting(1, 500, "x"), 10_000, false, true, null))
        assertEquals(ConnBannerStage.Reconnecting, connBannerStage(ConnState.Waiting(1, 500, "x"), 10_000, true, true, null))
        assertEquals(ConnBannerStage.Unreachable, connBannerStage(ConnState.Waiting(1, 500, "x"), CONN_UNREACHABLE_MS, true, true, null))
    }

    @Test
    fun `计划内重启：升级期结束那一刻才醒一次`() {
        val conn = ConnState.Connecting(0)
        assertEquals(CONN_UPGRADE_MS, connBannerNextWakeMs(0, conn, everUp = true, online = true, restarting = Restart.Now))
        // 0 s 显示「正在升级」，300 s 之后按普通断线（此时已过 30 s 门槛 → 暂时连不上）
        assertEquals(2, composesOver(400, conn, everUp = true, online = true, restarting = Restart.Now))
    }

    @Test
    fun `每一次醒来都对应一次可见变化（没有空转的重组）`() {
        data class Case(val conn: ConnState, val online: Boolean, val restarting: Restart?, val wakes: Int)
        // 醒来次数 = 可见变化数，只来自三道门槛：5 s 静默期结束 / 30 s 连不上 / 300 s 升级期结束
        val cases = listOf(
            Case(ConnState.Connecting(0), true, null, 2),
            Case(ConnState.Connecting(0), true, Restart.Soon, 2),
            Case(ConnState.Connecting(0), true, Restart.Now, 1),
            Case(ConnState.Connecting(0), false, null, 0),
            Case(ConnState.Connecting(0), false, Restart.Soon, 0),
            Case(ConnState.Connecting(0), false, Restart.Now, 1),
            Case(ConnState.Connecting(CONN_UNREACHABLE_FAILS), true, null, 1),
            Case(ConnState.Waiting(2, 2_000, "tls"), true, null, 2),
            Case(ConnState.AuthFailed("token"), true, null, 1),
            Case(ConnState.AuthFailed("token"), false, null, 0),
            Case(ConnState.Outdated("client"), true, null, 1),
            Case(ConnState.Removed, true, null, 2),
            Case(ConnState.Connected("core-1"), true, null, 0),
            Case(ConnState.Connected("core-1"), true, Restart.Soon, 0),
        )
        for (c in cases) {
            var waited = 0L
            var wakes = 0
            while (true) {
                val before = connBannerStage(c.conn, waited, everUp = true, online = c.online, restarting = c.restarting)
                val next = connBannerNextWakeMs(waited, c.conn, everUp = true, online = c.online, restarting = c.restarting) ?: break
                assertTrue("醒来间隔必须 > 0：$next", next > 0)
                waited += next
                val after = connBannerStage(c.conn, waited, everUp = true, online = c.online, restarting = c.restarting)
                assertNotEquals("醒来却什么都没变：${c.conn} online=${c.online} restarting=${c.restarting} waited=$waited", before, after)
                wakes++
                assertTrue("醒太多次，疑似空转：${c.conn}", wakes < 100)
            }
            assertEquals("${c.conn} online=${c.online} restarting=${c.restarting}", c.wakes, wakes)
        }
    }

    @Test
    fun `档位与连接门槛函数一致（不会各自漂）`() {
        val conns = listOf(
            ConnState.Connecting(0),
            ConnState.Connecting(CONN_UNREACHABLE_FAILS),
            ConnState.Waiting(3, 4_000, "dns"),
            ConnState.AuthFailed("token"),
            ConnState.Outdated("core"),
        )
        for (conn in conns) for (waited in listOf(0L, CONN_QUIET_MS - 1, CONN_QUIET_MS, CONN_UNREACHABLE_MS - 1, CONN_UNREACHABLE_MS)) {
            val stage = connBannerStage(conn, waited, everUp = true, online = true, restarting = null)
            val unreachable = connUnreachable(conn, waited)
            // 5 s 静默期内一律不显示（原来那行 `if (online && waited < CONN_QUIET_MS) return` 先于一切判断）
            if (waited < CONN_QUIET_MS) {
                assertEquals("$conn waited=$waited 静默期内不该显示", ConnBannerStage.Hidden, stage)
            } else if (conn is ConnState.AuthFailed) {
                // connUnreachable 也把 AuthFailed 算进去，但界面先走「重新登录」那条（不说连不上）
                assertTrue(unreachable)
                assertEquals("鉴权被拒该显示「重新登录」", ConnBannerStage.Rejected, stage)
            } else if (unreachable) {
                assertEquals("$conn waited=$waited 该显示「暂时连不上」", ConnBannerStage.Unreachable, stage)
            } else {
                assertNotEquals("$conn waited=$waited 不该显示「暂时连不上」", ConnBannerStage.Unreachable, stage)
            }
        }
    }

    @Test
    fun `已连接永远不醒`() {
        assertNull(connBannerNextWakeMs(0, ConnState.Connected("c"), true, true, null))
        assertNull(connBannerNextWakeMs(5_000, ConnState.Connected("c"), true, true, Restart.Soon))
    }

    @Test
    fun `waited 不再随秒走：只由 downSince 算`() {
        assertEquals(0L, connBannerWaited(0L, 123_456L)) // 连着（downSince = 0）
        assertEquals(7_000L, connBannerWaited(1_000L, 8_000L))
        assertEquals(0L, connBannerWaited(5_000L, 4_000L)) // 时钟对不上时钳到 0，不出现负数
    }

    @Test
    fun `源码守卫：ConnBanner 里不再有每秒 delay，联网状态走推送`() {
        val src = listOf(
            File("src/main/java/dev/yoli/pam/ui/ConnBanner.kt"),
            File("app/src/main/java/dev/yoli/pam/ui/ConnBanner.kt"),
        ).firstOrNull { it.isFile }
        assertTrue("找不到 ConnBanner.kt（单测工作目录变了？）", src != null)
        val text = src!!.readText()
        assertFalse("ConnBanner.kt 里还有每秒 tick：${src.absolutePath}", text.contains("delay(1000)") || text.contains("delay(1_000)"))
        assertTrue("ConnBanner.kt 没接上 ConnBannerClock", text.contains("connBannerNextWakeMs("))
        assertTrue("联网状态没走 ConnectivityManager 回调", text.contains("registerDefaultNetworkCallback"))
    }
}
