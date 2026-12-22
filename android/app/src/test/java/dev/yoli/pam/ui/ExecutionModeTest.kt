// P16（Android 三挡权限 UI）里不依赖 Compose 的那一层：档位枚举与 RPC 回应解析。
// 契约（跨路契约 2）：[permissions] execution_mode 枚举严格 read_only | workspace | full，默认 workspace；
// 读可以走 permissions.execution_mode.get 或合并式 permissions.list，写走 permissions.set_execution_mode
// （或 permissions.execution_mode.set） —— 所以解析要同时认三种字段位置。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.jsonOf
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ExecutionModeTest {

    @Test fun `三挡的 wire 值与契约完全一致`() {
        assertEquals(listOf("read_only", "workspace", "full"), AgentMode.entries.map { it.wire })
        assertEquals(AgentMode.Workspace, AgentMode.DEFAULT)
        assertEquals("workspace", AgentMode.DEFAULT.wire)
    }

    @Test fun `只认契约里的三个值 大小写与空白宽容`() {
        assertEquals(AgentMode.ReadOnly, AgentMode.of("read_only"))
        assertEquals(AgentMode.Workspace, AgentMode.of(" workspace "))
        assertEquals(AgentMode.Full, AgentMode.of("FULL"))
        // 老 Core 可能会给中文 / 别的写法：不猜，保持「没读到」
        assertNull(AgentMode.of("完全权限"))
        assertNull(AgentMode.of("readonly"))
        assertNull(AgentMode.of(""))
        assertNull(AgentMode.of(null))
    }

    @Test fun `只有 Full 算完全权限`() {
        assertTrue(AgentMode.Full.isFull)
        assertTrue(!AgentMode.Workspace.isFull && !AgentMode.ReadOnly.isFull)
    }

    @Test fun `解析平铺字段 execution_mode`() {
        assertEquals(AgentMode.Full, executionModeOf(jsonOf("execution_mode" to "full")))
        assertEquals(AgentMode.ReadOnly, executionModeOf(jsonOf("execution_mode" to "read_only")))
    }

    @Test fun `解析合并式 permissions list 的嵌套字段`() {
        val o = buildJsonObject {
            put("permissions", buildJsonObject { put("execution_mode", "workspace") })
        }
        assertEquals(AgentMode.Workspace, executionModeOf(o))
    }

    @Test fun `解析 mode 兜底字段`() {
        assertEquals(AgentMode.Full, executionModeOf(jsonOf("mode" to "full")))
    }

    @Test fun `读不到或值不认识时给 null 不瞎猜`() {
        assertNull(executionModeOf(null))
        assertNull(executionModeOf(JsonObject(emptyMap())))
        assertNull(executionModeOf(jsonOf("execution_mode" to "root")))
        assertNull(executionModeOf(jsonOf("other" to "full")))
    }

    @Test fun `平铺优先于嵌套`() {
        val o = buildJsonObject {
            put("execution_mode", "read_only")
            put("permissions", buildJsonObject { put("execution_mode", "full") })
        }
        assertEquals(AgentMode.ReadOnly, executionModeOf(o))
    }
}
