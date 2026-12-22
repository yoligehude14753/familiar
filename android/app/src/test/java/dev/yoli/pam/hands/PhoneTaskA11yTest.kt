// T-376：手机任务做到一半无障碍被关，按 accessibility_off 报（Core 给打开路径），不按内部错误；无障碍还在、被停下、已报了别的码的不改。
package dev.yoli.pam.hands

import dev.yoli.pam.net.RpcException
import kotlinx.coroutines.CancellationException
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PhoneTaskA11yTest {
    private fun lost(outcome: String? = null, thrown: Throwable? = null, up: Boolean = false) = PhoneTaskCommands.a11yLost(outcome, thrown, up)

    @Test fun serviceGoneTurnsFailureIntoA11yOff() {
        assertTrue(lost(outcome = "failed"))
        assertTrue(lost(outcome = "infeasible"))
        assertTrue(lost(thrown = IllegalStateException("无障碍服务没在运行")))
        assertTrue(lost(thrown = RpcException("unavailable", "无障碍服务没开")))
    }

    @Test fun otherCasesUntouched() {
        assertFalse(lost(outcome = "failed", up = true))  // 无障碍还在：是别的原因
        assertFalse(lost(thrown = IllegalStateException("x"), up = true))
        assertFalse(lost(outcome = "done"))
        assertFalse(lost(outcome = "stopped"))
        assertFalse(lost(thrown = CancellationException("停")))
        assertFalse(lost(thrown = RpcException("busy", "手机上另一件任务还没结束")))
    }
}
