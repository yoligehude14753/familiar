// Noise_XX_25519_AESGCM_SHA256：对官方测试向量（core/tests/data/noise_xx_aesgcm_sha256.json）逐条比对，和 Core、web 同一份。
package dev.yoli.pam.net

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.File

class NoiseVectorTest {
    private fun hex(s: String) = ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }
    private fun hex(b: ByteArray) = b.joinToString("") { "%02x".format(it) }

    @Test fun officialVector() {
        val f = listOf("../../core/tests/data/noise_xx_aesgcm_sha256.json", "../core/tests/data/noise_xx_aesgcm_sha256.json").map(::File).first { it.isFile }
        val v = (Json.parseToJsonElement(f.readText()) as JsonArray)[0] as JsonObject
        fun s(k: String) = v[k]!!.jsonPrimitive.content
        val i = NoiseXX.Handshake(true, hex(s("init_static")), hex(s("init_prologue")), hex(s("init_ephemeral")))
        val r = NoiseXX.Handshake(false, hex(s("resp_static")), hex(s("resp_prologue")), hex(s("resp_ephemeral")))
        var it: NoiseXX.CipherState? = null; var ir: NoiseXX.CipherState? = null; var rt: NoiseXX.CipherState? = null; var rr: NoiseXX.CipherState? = null
        (v["messages"] as JsonArray).forEachIndexed { n, m ->
            m as JsonObject
            val p = hex(m["payload"]!!.jsonPrimitive.content); val want = m["ciphertext"]!!.jsonPrimitive.content
            if (n < 3) {
                val (a, b) = if (n % 2 == 0) i to r else r to i
                val ct = a.write(p)
                assertEquals("msg${n + 1}", want, hex(ct))
                assertArrayEquals(p, b.read(ct))
                if (n == 2) {
                    assertEquals(s("handshake_hash"), hex(i.h))
                    i.split().let { (x, y) -> it = x; ir = y }; r.split().let { (x, y) -> rt = x; rr = y }
                }
            } else {
                val (tx, rx) = if (n % 2 == 0) it!! to rr!! else rt!! to ir!!
                val ct = tx.encrypt(ByteArray(0), p)
                assertEquals("transport $n", want, hex(ct))
                assertArrayEquals(p, rx.decrypt(ByteArray(0), ct))
            }
        }
    }
}
