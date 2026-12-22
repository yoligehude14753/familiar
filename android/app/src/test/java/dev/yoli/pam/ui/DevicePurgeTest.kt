// 设备页「删除这台设备传来的数据」预览（ui/DevicePurge.kt）：只列条数不为 0 的类、固定顺序、Core 新加的类排后面；确认时每类条数都带上
package dev.yoli.pam.ui

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.long
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DevicePurgeTest {
    private val pv: JsonObject = Json.parseToJsonElement(
        """{"node_id":"mac-friend01","total":7,
           "delete":{"goals":{"count":1,"samples":["朋友的事"]},"observations":{"count":4,"samples":["mac.chrome_history：x"]},
                     "raw_files":{"count":0,"samples":[]},"new_kind":{"count":2,"samples":[]}},
           "keep":{"memory_items_mixed":{"count":1,"samples":["条目"]},"goals_kept":{"count":0,"samples":[]}}}""",
    ).jsonObject

    @Test fun rowsSkipEmptyAndKeepOrder() {
        val del = DevicePurge.rows(pv, "delete")
        assertEquals(listOf("observations" to 4L, "goals" to 1L, "new_kind" to 2L), del.map { it.key to it.count })
        assertEquals(listOf("mac.chrome_history：x"), del[0].samples)
        assertNull(del[2].label)
        assertEquals(listOf("memory_items_mixed"), DevicePurge.rows(pv, "keep").map { it.key })
        assertEquals(emptyList<DevicePurge.Cat>(), DevicePurge.rows(null, "delete"))
    }

    @Test fun expectCarriesEveryCount() {
        val e = DevicePurge.expect(pv)
        assertEquals(mapOf("goals" to 1L, "observations" to 4L, "raw_files" to 0L, "new_kind" to 2L), e.mapValues { it.value.jsonPrimitive.long })
        assertEquals(7L, DevicePurge.total(pv))
    }
}
