// 追踪里频率文案（ui/TaskTracking.kt TaskLogic.cadence）：Core 给的 schedule_key 有脏值时不能抛，否则目标页整页画不出来。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class TaskCadenceTest {
    @Test fun dirtyKeysFallBackInsteadOfThrowing() {
        for (k in listOf("daily@24:00", "daily@07:75", "weekly@mon-25:00", "monthly@1,15-99:99", "yearly@13:40-09:00", "yearly@2:31-09:00"))
            TaskLogic.cadence(k) // 抛了就红
    }

    @Test fun validKeysAndEmptyStillWork() {
        assertEquals("", TaskLogic.cadence(null))
        assertEquals("", TaskLogic.cadence(" "))
        for (k in listOf("daily@09:00", "weekly@mon,fri-18:30", "monthly@1,15-08:00", "yearly@2:14-09:00", "hourly", "hourly@30", "nonsense"))
            TaskLogic.cadence(k)
    }
}
