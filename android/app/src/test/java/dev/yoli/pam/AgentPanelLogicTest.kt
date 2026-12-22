// 状态面板「接下来」：没有 job_id 的任务不列（点开要用 job_id）；暂停 / 关着 / 留意清单不列，最多 3 条
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.AgentPanelLogic
import org.junit.Assert.assertEquals
import org.junit.Test

class AgentPanelLogicTest {
    @Test fun taskWithoutJobIdIsNotListed() {
        val l = AgentPanelLogic.upNext(listOf(jsonOf("name" to "无编号"), jsonOf("name" to "空编号", "job_id" to ""), jsonOf("name" to "有", "job_id" to "j1")))
        assertEquals(listOf("有"), l.map { it["name"].toString().trim('"') })
    }

    @Test fun pausedDisabledHeartbeatSkippedAndCappedAtThree() {
        val l = AgentPanelLogic.upNext(listOf(
            jsonOf("job_id" to "a", "state" to "paused"), jsonOf("job_id" to "b", "enabled" to false), jsonOf("job_id" to "c", "is_heartbeat" to true),
            jsonOf("job_id" to "1"), jsonOf("job_id" to "2"), jsonOf("job_id" to "3"), jsonOf("job_id" to "4")))
        assertEquals(listOf("1", "2", "3"), l.map { it["job_id"].toString().trim('"') })
    }
}
