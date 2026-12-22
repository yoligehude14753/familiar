// 输入框发送前的密码 / 验证码提醒：正反例读 core/tests/data/credential_cases.json，和 Core credentials.py、web credentialHint.ts 同一份。
package dev.yoli.pam.ui

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class CredentialHintTest {
    private val cases by lazy {
        val f = listOf("../../core/tests/data/credential_cases.json", "../core/tests/data/credential_cases.json").map(::File).first { it.isFile }
        Json.parseToJsonElement(f.readText()) as JsonObject
    }

    @Test fun credentialsAreHinted() {
        val hint = (cases["hint"] as JsonArray).map { (it as JsonObject)["text"]!!.jsonPrimitive.content }
        assertTrue(hint.size > 5)
        hint.forEach { assertTrue(it, CredentialHint.looksLike(it)) }
    }

    @Test fun ordinaryNumbersAreQuiet() {
        val quiet = (cases["quiet"] as JsonArray).map { it.jsonPrimitive.content }
        assertTrue(quiet.size > 5)
        quiet.forEach { assertFalse(it, CredentialHint.looksLike(it)) }
        assertFalse(CredentialHint.looksLike(null))
    }
}
