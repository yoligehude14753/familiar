// schedule_key 拆解（ui/LoopLogic.kt schedule）：Core 给的脏值（Int 溢出、24:00、0 间隔）不能抛，也不能被当成合法节奏显示成错的时间。
package dev.yoli.pam.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class LoopScheduleTest {
    @Test fun outOfRangeNumbersAreUnrecognizedNotThrown() {
        for (k in listOf("interval@99999999999s", "interval@0m", "interval@2000000h", "daily@24:00", "daily@09:75", "daily@99:99"))
            assertEquals(k, Sched.Other(k), LoopLogic.schedule(k)) // 抛了或解成别的都红
    }

    @Test fun validKeysUnchanged() {
        assertEquals(Sched.Every(90, 'm'), LoopLogic.schedule("interval@90m"))
        assertEquals(Sched.Daily(0, 0), LoopLogic.schedule("daily@00:00"))
        assertEquals(Sched.Daily(23, 59), LoopLogic.schedule("daily@23:59"))
        assertEquals(Sched.Hourly(15), LoopLogic.schedule("hourly@15"))
    }
}
