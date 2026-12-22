package dev.yoli.pam.net

import dev.yoli.pam.R
import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.ui.diskHintRes
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DiskLevelTest {
    @Test fun helloOkCarriesDiskLevel() {
        fun disk(raw: String) = (FrameCodec.decode(raw) as Frame.HelloOk).disk
        assertNull(disk("""{"type":"hello_ok","core_id":"x","seq":1}"""))
        assertEquals("low", disk("""{"type":"hello_ok","core_id":"x","seq":1,"disk":{"level":"low","free":1,"profile":"desktop"}}"""))
    }

    @Test fun unknownOrMissingLevelIsOk() {
        assertEquals("ok", diskLevelOf(null))
        assertEquals("ok", diskLevelOf("weird"))
        assertEquals("readonly", diskLevelOf("readonly"))
    }

    @Test fun oneHintPerNonOkTier() {
        assertNull(diskHintRes("ok"))
        assertEquals(R.string.disk_low, diskHintRes("low"))
        assertEquals(R.string.disk_critical, diskHintRes("critical"))
        assertEquals(R.string.disk_readonly, diskHintRes("readonly"))
    }

    @Test fun helloOkCarriesDepsOk() {
        fun deps(raw: String) = (FrameCodec.decode(raw) as Frame.HelloOk).depsOk
        assertEquals(true, deps("""{"type":"hello_ok","core_id":"x","seq":1}"""))
        assertEquals(false, deps("""{"type":"hello_ok","core_id":"x","seq":1,"deps":{"ok":false,"missing":["mcp==1.2.0"]}}"""))
        assertEquals(true, deps("""{"type":"hello_ok","core_id":"x","seq":1,"deps":{"ok":true,"missing":[]}}"""))
    }

    @Test fun depsStatusEventClearsTheHint() {
        val ev = FrameCodec.decode("""{"type":"event","event":"deps.status","payload":{"ok":true,"missing":[]}}""") as Frame.Event
        assertEquals(true, depsOkOf(ev.payload))
        assertEquals(false, depsOkOf(kotlinx.serialization.json.buildJsonObject { put("ok", kotlinx.serialization.json.JsonPrimitive(false)) }))
        assertEquals(true, depsOkOf(null))
    }
}
