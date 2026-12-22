// 客户端下发配置（net/ClientConfig.kt，同 web test/clientConfig.test.ts）：hello_ok.client_config / config.updated 整份替换并存本机，
// 旧 Core 没带 = 回到本地默认；缺的、不合法的用本地的；下载页链接、选路换线阈值、装电脑卡片文案真的跟着变。
package dev.yoli.pam.net

import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.ui.InstallHintLogic
import dev.yoli.pam.ui.PlainKv
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

class ClientConfigTest {
    private class MemKv : PlainKv {
        val m = mutableMapOf<String, String>()
        override fun get(key: String) = m[key]
        override fun put(key: String, value: String) { m[key] = value }
    }

    private fun obj(s: String): JsonObject = Json.parseToJsonElement(s).jsonObject
    private val kv = MemKv()

    @Before fun setUp() = ClientConfig.resetForTest(kv)
    @After fun tearDown() = ClientConfig.resetForTest(null)

    @Test fun helloOkCarriesConfigAndOldCoreHasNone() {
        val f = FrameCodec.decode("""{"type":"hello_ok","core_id":"c","seq":1,"client_config":{"values":{"links":{"download":"https://example.com/dl"}},"rev":"a"}}""") as Frame.HelloOk
        assertEquals("https://example.com/dl", (f.clientConfig!!["values"] as JsonObject)["links"]!!.jsonObject["download"]!!.toString().trim('"'))
        assertNull((FrameCodec.decode("""{"type":"hello_ok","core_id":"c","seq":1}""") as Frame.HelloOk).clientConfig)
    }

    @Test fun replaceWholeAndCache() {
        ClientConfig.onSnapshot(obj("""{"values":{"links":{"download":"https://example.com/dl"}},"rev":"a"}"""))
        assertEquals("https://example.com/dl", ClientConfig.link("download", "L"))
        assertTrue(kv.m[ClientConfig.KEY]!!.contains("example.com"))
        ClientConfig.onSnapshot(obj("""{"values":{"text":{"zh":{"share.foot":"新的"}}},"rev":"b"}"""))
        assertEquals("L", ClientConfig.link("download", "L")) // 整份替换，不是合并
        assertEquals("新的", ClientConfig.text("share.foot", english = false, local = "本地"))
        ClientConfig.resetForTest(null)
        ClientConfig.loadFrom(kv) // 下次启动：没连上也先用上次的
        assertEquals("新的", ClientConfig.text("share.foot", english = false, local = "本地"))
        ClientConfig.onSnapshot(null) // 旧 Core
        assertEquals("本地", ClientConfig.text("share.foot", english = false, local = "本地"))
        assertEquals("{}", kv.m[ClientConfig.KEY])
    }

    @Test fun invalidFallsBackToLocal() {
        ClientConfig.onSnapshot(obj("""{"values":{"links":{"download":"javascript:alert(1)"},"route":{"switch_down_max_ratio":-1,"switch_down_max_cost_ms":"9"},
            "text":{"zh":{"share.foot":"  "},"en":{"share.foot":"EN"}}}}"""))
        assertEquals("L", ClientConfig.link("download", "L"))
        assertEquals(3.0, ClientConfig.num("switch_down_max_ratio", 3.0), 0.0)
        assertEquals(1000.0, ClientConfig.num("switch_down_max_cost_ms", 1000.0), 0.0)
        assertEquals("本地", ClientConfig.text("share.foot", english = false, local = "本地"))
        assertEquals("EN", ClientConfig.text("share.foot", english = true, local = "local"))
    }

    @Test fun wiredPlaces() {
        assertEquals("https://familiar.yoliyoli.uk/download?lang=en", InstallHintLogic.downloadUrl(english = true))
        assertFalse(AuthApi.shouldSwitch(1, 200.0, 0, 1500.0)) // 默认：更近一档的入口量过贵 3 倍以上且超过 1 s，不换
        ClientConfig.onSnapshot(obj("""{"values":{"links":{"download":"https://example.com/get?from=hint"},"route":{"switch_down_max_ratio":10},
            "text":{"zh":{"install_hint.computer.title":"下发的标题"}}}}"""))
        assertEquals("https://example.com/get?from=hint&lang=en", InstallHintLogic.downloadUrl(english = true))
        assertEquals("https://example.com/get?from=hint", InstallHintLogic.downloadUrl(english = false))
        assertTrue(AuthApi.shouldSwitch(1, 200.0, 0, 1500.0)) // 放宽到 10 倍：换
        assertEquals("下发的标题", ClientConfig.text("install_hint.computer.title", english = false, local = "在电脑上也装 Familiar"))
    }

    @Test fun mediaSectionNumbersAndSwitch() {
        assertEquals(200.0, ClientConfig.mediaNum("prefetch_max_mb", 200.0), 0.0)
        assertFalse(ClientConfig.mediaFlag("prefetch_off"))
        ClientConfig.onSnapshot(obj("""{"values":{"media":{"prefetch_max_mb":80.5,"prefetch_off":true}}}"""))
        assertEquals(80.5, ClientConfig.mediaNum("prefetch_max_mb", 200.0), 0.0)
        assertTrue(ClientConfig.mediaFlag("prefetch_off"))
        // 不合法的（负数、字符串）用本地默认；字符串 "true" 不当开关
        ClientConfig.onSnapshot(obj("""{"values":{"media":{"prefetch_max_mb":-1,"prefetch_off":"true"}}}"""))
        assertEquals(200.0, ClientConfig.mediaNum("prefetch_max_mb", 200.0), 0.0)
        assertFalse(ClientConfig.mediaFlag("prefetch_off"))
    }

    @Test fun unrestrictedTellsUnknownFromOff() {
        assertNull(ClientConfig.unrestrictedOrNull())
        assertFalse(ClientConfig.unrestricted())
        ClientConfig.onSnapshot(obj("""{"values":{"edition":{"unrestricted":"true"}}}"""))
        assertNull(ClientConfig.unrestrictedOrNull())
        ClientConfig.onSnapshot(obj("""{"values":{"edition":{"unrestricted":false}}}"""))
        assertEquals(false, ClientConfig.unrestrictedOrNull())
        ClientConfig.onSnapshot(obj("""{"values":{"edition":{"unrestricted":true}}}"""))
        assertEquals(true, ClientConfig.unrestrictedOrNull())
        assertTrue(ClientConfig.unrestricted())
    }

    @Test fun editionUpdatedMergesIntoCacheAndKeepsTheRest() {
        ClientConfig.onSnapshot(obj("""{"values":{"links":{"download":"https://example.com/dl"},"edition":{"unrestricted":false}}}"""))
        ClientConfig.onEdition(true)
        assertEquals(true, ClientConfig.unrestrictedOrNull())
        assertEquals("https://example.com/dl", ClientConfig.link("download", "x"))
        // 存进本机：重启后读出来还是新值
        ClientConfig.resetForTest(kv)
        ClientConfig.loadFrom(kv)
        assertEquals(true, ClientConfig.unrestrictedOrNull())
    }
}
