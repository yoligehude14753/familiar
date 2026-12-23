package dev.yoli.pam.node

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

/** CORE-135：开扫之前先查一次 sources.list，按 Core 的 read_enabled 决定这轮跳不跳。这里只测解析与「查不到就照旧扫」这一层。 */
class DataBackfillCoreOffTest {
    private fun list(json: String): JsonObject = Json.parseToJsonElement(json) as JsonObject

    /** 整源关了读取：跳过。别的设备关着不影响本机（设备行是各管各的） */
    @Test fun wholeSourceOffAndOwnDeviceOff() {
        val r = list(
            """
            {"sources": [
              {"source": "android.sms", "read_enabled": false, "devices": [{"device_id": "phone-1", "read_enabled": true}]},
              {"source": "android.call_log", "read_enabled": true, "devices": [{"device_id": "phone-1", "read_enabled": false}]},
              {"source": "android.photos", "read_enabled": true, "devices": [{"device_id": "phone-2", "read_enabled": false}]},
              {"source": "android.calendar", "read_enabled": true, "devices": [{"device_id": "phone-1", "read_enabled": true}]}
            ]}
            """,
        )
        assertEquals(setOf("sms", "call_log"), DataBackfill.coreOffSources(r, "phone-1"))
        assertEquals(setOf("sms", "photos"), DataBackfill.coreOffSources(r, "phone-2"))
    }

    /** 没登记过的源（第一次回填，Core 那边还没有这一行）不算关着：照旧读、照旧报 */
    @Test fun unregisteredSourceIsNotSkipped() {
        val r = list("""{"sources": [{"source": "android.call_log", "read_enabled": false}]}""")
        val off = DataBackfill.coreOffSources(r, "phone-1")!!
        assertEquals(setOf("call_log"), off)
        assertFalse("sms" in off)
    }

    /** 只认手机的源：电脑上关掉的源不关手机的事 */
    @Test fun otherPlatformsIgnored() {
        val r = list(
            """
            {"sources": [
              {"source": "mac.mail", "read_enabled": false},
              {"source": "agent.codex", "read_enabled": false},
              {"source": "android.sms", "read_enabled": true}
            ]}
            """,
        )
        assertEquals(emptySet<String>(), DataBackfill.coreOffSources(r, "phone-1"))
    }

    /** 查不到（旧 Core 没这个方法 / 回的不是这个形状）：null，调用方按旧行为照常扫，不能因为问不到就把所有源都停了 */
    @Test fun noSourceListMeansKeepOldBehaviour() {
        assertNull(DataBackfill.coreOffSources(null, "phone-1"))
        assertNull(DataBackfill.coreOffSources(JsonObject(emptyMap()), "phone-1"))
        assertNull(DataBackfill.coreOffSources(list("""{"sources": "oops"}"""), "phone-1"))
        assertEquals(emptySet<String>(), DataBackfill.coreOffSources(list("""{"sources": []}"""), "phone-1")!!)
    }

    /** 控制视图（control_only:true）只列单项：cursor 摘要仍在、devices 只列关着的设备（缺行 = 开） */
    @Test fun controlOnlyShapeListsOnlyDisabledDevices() {
        val r = list(
            """
            {"sources": [
              {"source": "android.sms", "read_enabled": true, "sync_enabled": true, "cursor": null, "devices": []},
              {"source": "android.call_log", "read_enabled": true, "sync_enabled": false, "cursor": {"at": "x"}, "devices": [{"device_id": "phone-1", "read_enabled": false}]},
              {"source": "android.photos", "read_enabled": false, "sync_enabled": true, "cursor": null, "devices": []}
            ]}
            """,
        )
        assertEquals(setOf("call_log", "photos"), DataBackfill.coreOffSources(r, "phone-1"))
        assertEquals(setOf("photos"), DataBackfill.coreOffSources(r, "phone-2"))
    }

    /** 只有一条空的 devices 段 / 没有 devices 段：按整源开关判断，不炸 */
    @Test fun missingDeviceRowsFallBackToSourceSwitch() {
        val r = list(
            """
            {"sources": [
              {"source": "android.photos", "read_enabled": false},
              {"source": "android.sms", "read_enabled": true},
              {"source": "android.contacts"}
            ]}
            """,
        )
        assertEquals(setOf("photos"), DataBackfill.coreOffSources(r, "phone-1"))
    }
}
