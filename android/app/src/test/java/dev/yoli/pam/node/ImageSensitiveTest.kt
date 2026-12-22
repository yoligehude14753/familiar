// 读图的敏感规则（docs/design/portrait.md A.4）：验证码、付款码、证件、银行卡、助记词 / 私钥命中就不出设备。
// 正反例读 core/tests/data/image_sensitive_cases.json，和 Core ingest/images.py 的 sensitive 同一份（成人内容只在 Core 拦）。
package dev.yoli.pam.node

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class ImageSensitiveTest {
    private val cases by lazy {
        val f = listOf("../../core/tests/data/image_sensitive_cases.json", "../core/tests/data/image_sensitive_cases.json").map(::File).first { it.isFile }
        Json.parseToJsonElement(f.readText()) as JsonObject
    }

    private fun list(key: String) = cases[key] as JsonArray

    @Test fun sameHitsAsCore() {
        val hit = list("hit").map { it as JsonObject }
        assertTrue(hit.size > 20)
        hit.forEach { assertEquals(it["text"]!!.jsonPrimitive.content, it["why"]!!.jsonPrimitive.content, ImageSensitive.hit(it["text"]!!.jsonPrimitive.content)) }
    }

    @Test fun sameQuietAsCore() {
        val quiet = list("quiet").map { it.jsonPrimitive.content }
        assertTrue(quiet.size > 15)
        quiet.forEach { assertNull(it, ImageSensitive.hit(it)) }
        assertNull(ImageSensitive.hit(null))
    }

    @Test fun adultIsLeftToCore() {
        list("core_only_hit").forEach { assertNull(ImageSensitive.hit((it as JsonObject)["text"]!!.jsonPrimitive.content)) }
    }

    @Test fun idNumberChecksum() {
        assertTrue(ImageSensitive.cnId("11010519491231002X"))
        assertTrue(ImageSensitive.cnId("11010519491231002x"))
        assertTrue(ImageSensitive.cnId("１１０１０５１９４９１２３１００２X")) // 全角数字照样算
        assertFalse(ImageSensitive.cnId("110105194912310021")) // 末位不对
        assertFalse(ImageSensitive.cnId("11010519491231002")) // 17 位
        assertFalse(ImageSensitive.cnId("1101051949123100AX"))
    }

    @Test fun bankCardNeedsLuhn() {
        assertTrue(ImageSensitive.luhn("4539148803436467"))
        assertTrue(ImageSensitive.luhn("4539 1488 0343 6467"))
        assertTrue(ImageSensitive.luhn("6222-0212-3456-7890-128"))
        assertTrue(ImageSensitive.luhn("４５３９１４８８０３４３６４６７"))
        assertFalse(ImageSensitive.luhn("4539148803436468")) // 校验位不过
        assertFalse(ImageSensitive.luhn("453914880343")) // 12 位
        assertFalse(ImageSensitive.luhn("45391488034364674539")) // 20 位
    }
}
