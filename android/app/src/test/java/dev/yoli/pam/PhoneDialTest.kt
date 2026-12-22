package dev.yoli.pam

import android.Manifest
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.node.CallLogCommands
import dev.yoli.pam.node.NodePolicy
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.assertThrows
import org.junit.Test

class PhoneDialTest {
    @Test fun normalizesFormattedNumbers() {
        assertEquals("+8613812345678", CallLogCommands.normalizePhoneNumber(" +86 (138) 1234-5678 "))
        assertEquals("10086", CallLogCommands.normalizePhoneNumber("10086"))
    }

    @Test fun rejectsInputsThatWouldDialADifferentNumber() {
        listOf(null, "", " ", "+", "++123", "12+34", "123abc456", "*123#", "123;456", "１２３").forEach {
            assertThrows(RpcException::class.java) { CallLogCommands.normalizePhoneNumber(it) }
        }
    }

    @Test fun dialIsAWriteOperationWithMatchingPermissionTag() {
        val spec = CallLogCommands().specs.single { it.name == "phone.dial" }
        assertEquals(listOf("phone_call"), spec.permissions)
        assertEquals(setOf("phone_number"), spec.required.keys)
        assertEquals(NodePolicy.Group.PhoneCall, spec.hitl)
        assertEquals(NodePolicy.Mode.Allow, spec.hitl!!.defaultMode) // Core 发送前已问过，手机不问第二遍
        assertEquals(listOf(Manifest.permission.CALL_PHONE), spec.hitl!!.sysPerms)
        assertEquals(120_000L, spec.timeoutMs)
    }

    @Test fun onlyAnOpenedCallScreenCountsAsDialed() {
        val called = CallLogCommands.dialResult("10086", direct = true, started = true, notified = false)
        assertTrue(called["dialed"]!!.jsonPrimitive.boolean)
        listOf(
            CallLogCommands.dialResult("10086", direct = false, started = true, notified = false) to "dial_screen",
            CallLogCommands.dialResult("10086", direct = true, started = false, notified = true) to "notification",
            CallLogCommands.dialResult("10086", direct = true, started = false, notified = false) to "failed",
        ).forEach { (r, via) ->
            assertFalse(r["dialed"]!!.jsonPrimitive.boolean)
            assertEquals(via, r.str("via"))
            assertFalse(r.str("note")!!.startsWith("已拨出"))
        }
    }
}
