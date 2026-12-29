// 错误码文案的唯一入口 ErrorText：哪些码直接显示 Core 原话读 proto/vectors/error_text_raw_shown.json，和 web lib/errors.ts errorText 同一份。
// 资源值在 JVM 单测里读不到（isReturnDefaultValues、无 Robolectric），所以页面文案只断言资源 ID。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class ErrorTextTest {
    private val vector by lazy {
        val f = listOf("../../proto/vectors/error_text_raw_shown.json", "../proto/vectors/error_text_raw_shown.json").map(::File).first { it.isFile }
        Json.parseToJsonElement(f.readText()) as JsonObject
    }

    @Test fun rawShownCodesFollowSharedVector() {
        val cases = vector["cases"] as JsonArray
        assertTrue(cases.size >= 8)
        for (c in cases) {
            val o = c as JsonObject
            val input = o["input"] as JsonObject
            val code = input["code"]!!.jsonPrimitive.content
            val raw = input["raw"]!!.jsonPrimitive.content
            val name = o["name"]!!.jsonPrimitive.content
            when (o["expect"]!!.jsonPrimitive.content) {
                "raw" -> assertEquals(name, raw, ErrorText.raw(code, raw))
                else -> assertNull(name, ErrorText.raw(code, raw))
            }
        }
    }

    @Test fun dataOperationsUseLocalCopyForServerErrors() {
        fun message(code: String) = dataOpError(RpcException(code, "OSError /tmp/data", shown = "x"), R.string.dc_reset_failed)
        assertEquals(R.string.dc_backup_failed, message("backup_failed"))
        assertEquals(R.string.dc_disk_full, message("disk_full"))
        assertEquals(R.string.dc_recovery_pending, message("recovery_pending"))
        assertEquals(R.string.dc_reset_failed, message("internal"))
    }

    @Test fun deleteCodesMapToResources() {
        assertEquals(R.string.msg_delete_not_allowed, ChatLogic.deleteError("not_deletable"))
        assertEquals(R.string.msg_delete_streaming, ChatLogic.deleteError("streaming"))
        assertEquals(R.string.msg_delete_failed, ChatLogic.deleteError("weird_code"))
    }

    @Test fun trashGoneAndNotFoundHaveOwnText() {
        val page = mapOf("gone" to R.string.art_restore_gone, "not_found" to R.string.ap_gone)
        assertEquals(R.string.art_restore_gone, ErrorText.pick("gone", R.string.art_restore_failed, page))
        assertEquals(R.string.ap_gone, ErrorText.pick("not_found", R.string.art_restore_failed, page))
        assertEquals(R.string.art_restore_failed, ErrorText.pick("busy", R.string.art_restore_failed, page))
    }
}
