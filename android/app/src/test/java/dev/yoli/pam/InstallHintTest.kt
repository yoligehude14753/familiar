// 互装建议（ui/InstallHint.kt）：只在 Core 说 show 时出、老 Core 缺字段不出；下载地址是公开下载页，英文渠道带 lang=en；
// 发到电脑的加入链接取 devices.pairing.create 的 familiar://join 链接（1 天有效），剩不到 20 分钟就重新生成。
package dev.yoli.pam

import dev.yoli.pam.ui.InstallHintLogic
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class InstallHintTest {
    private fun obj(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject

    @Test fun showsOnlyWhenCoreSaysSo() {
        assertTrue(InstallHintLogic.show(obj("""{"want":"computer","has":false,"dismissed":false,"show":true}""")))
        assertFalse(InstallHintLogic.show(obj("""{"want":"computer","has":true,"dismissed":false,"show":false}""")))
        assertFalse(InstallHintLogic.show(obj("""{"want":"computer","has":false,"dismissed":true,"show":false}""")))
        assertFalse(InstallHintLogic.show(obj("{}")))
        assertEquals("computer", InstallHintLogic.WANT)
    }

    @Test fun downloadUrlIsPublicPage() {
        assertEquals("https://familiar.yoliyoli.uk/download", InstallHintLogic.downloadUrl(english = false))
        assertEquals("https://familiar.yoliyoli.uk/download?lang=en", InstallHintLogic.downloadUrl(english = true))
    }

    @Test fun joinLinkFromPairingAndReuse() {
        assertEquals(86400, InstallHintLogic.LINK_TTL_S) // 24 小时 / 1 天
        val now = 1_000_000L
        val l = InstallHintLogic.link(obj("""{"token":"ppt_x","expires_in":1800,"link":"familiar://join#eyJ2IjoxfQ"}"""), now)!!
        assertEquals("familiar://join#eyJ2IjoxfQ", l.link)
        assertEquals(now + 1_800_000, l.expiresAtMs)
        assertNull(InstallHintLogic.link(obj("""{"expires_in":1800,"link":"https://x"}"""), now))
        assertNull(InstallHintLogic.link(obj("""{"link":"familiar://join#a"}"""), now))
        assertTrue(InstallHintLogic.reuse(l, now + 9 * 60_000))   // 还剩 21 分钟：复用
        assertFalse(InstallHintLogic.reuse(l, now + 11 * 60_000)) // 只剩 19 分钟：重新生成
        assertFalse(InstallHintLogic.reuse(null, now))
    }
}
