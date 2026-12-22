// 灵感页读类动作的在途账（ui/InspirationViewModel.kt ActionGate）：在途时来的刷新请求不能丢，否则运行卡 / 详情停在旧状态。
package dev.yoli.pam.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ActionGateTest {
    @Test fun readRequestDuringFlightIsReplayedOnceAfterIt() {
        val g = ActionGate()
        assertTrue(g.begin("refresh:r1", coalesce = true))
        assertFalse(g.begin("refresh:r1", coalesce = true)) // 事件说数据变了，但上一次还没回来
        assertFalse(g.begin("refresh:r1", coalesce = true)) // 多次合并成一次补跑
        assertTrue(g.end("refresh:r1")) // 在途那次结束：要补跑
        assertFalse(g.end("refresh:r1")) // 补跑这次结束：释放
        assertTrue(g.begin("refresh:r1", coalesce = true)) // 之后能正常再开
    }

    @Test fun writeActionsAreNotReplayedAndNamesAreIndependent() {
        val g = ActionGate()
        assertTrue(g.begin("adoption:a", coalesce = false))
        assertFalse(g.begin("adoption:a", coalesce = false)) // 重复点「添加」直接忽略，不能补跑成第二次
        assertFalse(g.end("adoption:a"))
        assertTrue(g.begin("adoption:a", coalesce = false))
        assertTrue(g.begin("adoption:b", coalesce = false)) // 别的名字互不影响
        assertFalse(g.end("adoption:b"))
    }
}
