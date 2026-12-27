// node.projects.* contract test: Android is not a project worker node, so get returns empty and writes are unsupported.
package dev.yoli.pam.shell

import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ProjectMappingBridgeTest {
    private val bridge = ProjectMappingBridge()

    private fun call(type: String, vararg extras: Pair<String, String>): kotlinx.serialization.json.JsonObject {
        val msg = buildJsonObject {
            put("type", type)
            for ((k, v) in extras) put(k, v)
        }
        var reply: kotlinx.serialization.json.JsonObject? = null
        bridge.handleMessage(msg) { reply = it as kotlinx.serialization.json.JsonObject }
        return reply!!
    }

    @Test fun getReturnsEmptyProjects() {
        val r = call("node.projects.get")
        assertEquals(true, r.jBool("ok"))
        assertEquals(0, r.jArr("projects")!!.size)
    }

    @Test fun addAndRemoveAreUnsupported() {
        val add = call("node.projects.add", "path" to "/tmp/proj")
        assertEquals(false, add.jBool("ok"))
        assertEquals("unsupported", add.jObj("error")!!.jStr("code"))
        val rm = call("node.projects.remove", "project_id" to "p1")
        assertEquals("unsupported", rm.jObj("error")!!.jStr("code"))
        val unknown = call("node.projects.unknown")
        assertEquals("unsupported", unknown.jObj("error")!!.jStr("code"))
        assertTrue(true)
    }
}
