// 换主机「自动带走当前记忆与聊天」的阶段化执行器（ui/OwnMachineScreen.kt 的 CarryFlow）。
// 现场（P0，真机 2/2）：点「连上这台主机」时，自动带走还在用旧 Core 发 data.export / core.status / data.import，
// 而切主机（Graph.join → forceReconnect）正好在同一拍掐掉旧连接 → CoreClient.requestOnce 抛 RpcException("offline")，
// 没人接，一路穿过 scope.launch 打到 main，进程被 SIGKILL。这里用状态流把那一拍直接造出来，盯三件事：
//   1) 异常一律不抛给调用方（只落 CarryResult）；
//   2) 断开期间 / 没看到旧连接断开时，一个字节都不导入（不许写进旧 Core）；
//   3) 只有真的「离开旧连接 → 新的 Connected」之后才导入。
package dev.yoli.pam.ui

import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class OwnMachineHandoffTest {
    private val oldCore = ConnState.Connected("core-a")
    private val newCore = ConnState.Connected("core-b")

    /** 验收用例：切主机过程中旧 Core 断开（新主机始终没连上）→ 不抛到调用方、落失败态、且没往任何一边写 */
    @Test fun oldCoreDropsDuringSwitchFailsQuietlyAndWritesNothing() = runTest {
        val state = MutableStateFlow<ConnState>(oldCore)
        var exported = 0
        var joined = 0
        var imported = 0
        val flow = CarryFlow(
            state = state,
            export = { exported++; true },                                        // 1) 导出成功（dop_7220f1586134，45 KB）
            confirmJoin = { joined++; state.value = ConnState.Connecting(1); true }, // 2) 切换 = 先断开旧 Core
            importNow = { imported++; true },
            connectWaitMs = 100,
            leaveWaitMs = 100,
        )
        val e = runCatching { flow.run(carry = true) }
        assertNull("不该抛到调用方（抛出去就是 main 上的 FATAL）", e.exceptionOrNull())
        assertEquals(1, exported)
        assertEquals(1, joined)     // 主机切换本身照常发生
        assertEquals(0, imported)   // 断开 / 没连上期间一个字节都不写
        val r = e.getOrThrow()
        assertTrue(r is CarryResult.Kept)
        assertEquals(CarryStage.WAIT, (r as CarryResult.Kept).stage)
    }

    /** 导出这一步撞上断开（RpcException("offline")）：照常切主机，只是说「没带过去」，不许冒泡 */
    @Test fun exportOfflineStillSwitchesAndReportsNotCarried() = runTest {
        val state = MutableStateFlow<ConnState>(oldCore)
        var joined = 0
        var imported = 0
        val flow = CarryFlow(
            state = state,
            export = { throw RpcException("offline", shown = "offline") },
            confirmJoin = { joined++; state.value = ConnState.Connecting(1); true },
            importNow = { imported++; true },
            connectWaitMs = 100,
            leaveWaitMs = 100,
        )
        val r = flow.run(carry = true)
        assertEquals(1, joined)
        assertEquals(0, imported)
        assertEquals(CarryStage.EXPORT, (r as CarryResult.Kept).stage)
    }

    /** 没看到旧连接断开（还挂在旧 Core 上）：宁可判失败，也不拿旧 Core 当新主机把备份导进去 */
    @Test fun neverImportsWhileOldCoreStaysConnected() = runTest {
        val state = MutableStateFlow<ConnState>(oldCore)
        var imported = 0
        val flow = CarryFlow(
            state = state,
            export = { true },
            confirmJoin = { true },   // 链接被接受，但旧连接一直没断开（比如有进行中的回合）
            importNow = { imported++; true },
            connectWaitMs = 100,
            leaveWaitMs = 100,
        )
        val r = flow.run(carry = true)
        assertEquals(0, imported)
        assertEquals(CarryStage.WAIT, (r as CarryResult.Kept).stage)
    }

    /** 正常一路：旧连接断开 → 新主机 hello_ok → 导入成功 */
    @Test fun movedWhenNewCoreComesUp() = runTest {
        val state = MutableStateFlow<ConnState>(oldCore)
        var imported = 0
        val flow = CarryFlow(
            state = state,
            export = { true },
            confirmJoin = {
                // 断开旧 Core，一拍之后新主机连上（runTest 的虚拟时间，delay 不真等）
                launch {
                    delay(1); state.value = ConnState.Connecting(1)
                    delay(1); state.value = newCore
                }
                true
            },
            importNow = { imported++; true },
            connectWaitMs = 1_000,
            leaveWaitMs = 1_000,
        )
        assertEquals(CarryResult.Moved, flow.run(carry = true))
        assertEquals(1, imported)
    }

    /** 导入失败（上传没成 / Core 报错）：落失败态，不抛 */
    @Test fun importFailureIsCarriedAsFailure() = runTest {
        // 进来时已经不在旧 Core 上（先前的连接早就断过）：不必再等「旧连接离开」，直接等新主机连上
        val state = MutableStateFlow<ConnState>(ConnState.Connecting(1))
        val flow = CarryFlow(
            state = state,
            export = { true },
            confirmJoin = { state.value = newCore; true },
            importNow = { throw RpcException("too_large", shown = "too_large") },
            connectWaitMs = 100,
            leaveWaitMs = 100,
        )
        val r = flow.run(carry = true)
        assertEquals(CarryStage.IMPORT, (r as CarryResult.Kept).stage)
        assertEquals("too_large", r.why)
    }

    /** 链接不对：压根没切，缓存原样留着 */
    @Test fun badLinkLeavesCacheAndReportsNotSwitched() = runTest {
        val state = MutableStateFlow<ConnState>(oldCore)
        var imported = 0
        val flow = CarryFlow(
            state = state,
            export = { true },
            confirmJoin = { false },
            importNow = { imported++; true },
            connectWaitMs = 100,
            leaveWaitMs = 100,
        )
        assertEquals(CarryResult.NotSwitched, flow.run(carry = true))
        assertEquals(0, imported)
    }

    /** 关掉「自动带走」：一次导出都不做，只切主机 */
    @Test fun carryOffOnlySwitches() = runTest {
        val state = MutableStateFlow<ConnState>(oldCore)
        var exported = 0
        var joined = 0
        val flow = CarryFlow(
            state = state,
            export = { exported++; true },
            confirmJoin = { joined++; state.value = ConnState.Connecting(1); true },
            importNow = { true },
            connectWaitMs = 100,
            leaveWaitMs = 100,
        )
        assertEquals(CarryResult.Skip, flow.run(carry = false))
        assertEquals(0, exported)
        assertEquals(1, joined)
    }

    /** 新主机被拒（终态）就立刻放弃等，不白等到超时——用户马上就能点「在新主机上导入」 */
    @Test fun terminalStateGivesUpWithoutWaitingFullTimeout() = runTest {
        val state = MutableStateFlow<ConnState>(oldCore)
        val flow = CarryFlow(
            state = state,
            export = { true },
            confirmJoin = { state.value = ConnState.AuthFailed("unauthorized"); true },
            importNow = { true },
            connectWaitMs = 60_000,
            leaveWaitMs = 60_000,
        )
        val r = flow.run(carry = true)
        assertEquals(CarryStage.WAIT, (r as CarryResult.Kept).stage)
        assertTrue("终态要立刻落失败：pumped=${testScheduler.currentTime} ms", testScheduler.currentTime < 60_000)
    }

    /** 取消要能穿透（离开页面 / 上层取消），不能被当成一次「没搬成」吞掉 */
    @Test fun cancellationPropagates() = runTest {
        val state = MutableStateFlow<ConnState>(oldCore)
        val flow = CarryFlow(
            state = state,
            export = { throw CancellationException("leave screen") },
            confirmJoin = { true },
            importNow = { true },
            connectWaitMs = 100,
            leaveWaitMs = 100,
        )
        assertTrue(runCatching { flow.run(carry = true) }.exceptionOrNull() is CancellationException)
    }
}
