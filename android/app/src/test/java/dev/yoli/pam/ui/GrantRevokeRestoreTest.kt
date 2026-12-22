// 「这件事里不再问」撤销失败的回滚（ui/TaskGrants.kt restoreRevoked）：只放回失败的那一条，不覆盖别的已撤销成功的。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Test

class GrantRevokeRestoreTest {
    private fun g(id: String) = JsonObject(mapOf("grant_id" to JsonPrimitive(id)))
    private fun ids(l: List<JsonObject>) = l.map { it.str("grant_id") }

    @Test fun failedRevokeGoesBackToItsPlaceWithoutResurrectingOthers() {
        // 先后点撤销 A、B；B 成功（已从清单划掉），A 失败：A 放回原位，B 不能回来
        val afterBoth = listOf(g("c"))
        assertEquals(listOf("a", "c"), ids(restoreRevoked(afterBoth, 0, g("a"))))
    }

    @Test fun restoringTwiceOrWhenStillListedDoesNotDuplicate() {
        val cur = listOf(g("a"), g("c"))
        assertEquals(listOf("a", "c"), ids(restoreRevoked(cur, 0, g("a"))))
        assertEquals(listOf("a", "c", "z"), ids(restoreRevoked(cur, 99, g("z"))))     // 位置越界放末尾
    }
}
