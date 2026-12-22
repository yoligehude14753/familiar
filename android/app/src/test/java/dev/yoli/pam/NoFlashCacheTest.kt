// 冷启动「先闪后变」的判定与缓存：模块表三态（未知不显示入口也不显示已关闭）、Bot flags.known、助理名字缓存。
// 跑：cd android && ./gradlew testCnDebugUnitTest --tests dev.yoli.pam.NoFlashCacheTest
package dev.yoli.pam

import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.ModuleStore
import dev.yoli.pam.ui.Modules
import dev.yoli.pam.ui.PlainKv
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class NoFlashCacheTest {
    private class MemKv : PlainKv {
        val m = HashMap<String, String>()
        override fun get(key: String) = m[key]
        override fun put(key: String, value: String) { m[key] = value }
    }

    @Test fun unknownTableHidesEntriesAndOffScreen() {
        val m = Modules()
        assertNull(m.state("workflows"))
        assertFalse(m.isOn("workflows"))   // 入口先不显示
        assertFalse(m.isOff("workflows"))  // 也不显示「此功能已关闭」
        assertFalse(m.isOn("feed"))
    }

    @Test fun knownTableKeepsOldSemantics() {
        val m = Modules.parse(jsonOf("workflows" to jsonOf("enabled" to false), "feed" to jsonOf("enabled" to true)))!!
        assertTrue(m.known)
        assertTrue(m.isOff("workflows")); assertFalse(m.isOn("workflows"))
        assertTrue(m.isOn("feed"))
        assertTrue(m.isOn("not_registered"))  // 表已知时不认识的 id 当开着
    }

    @Test fun storeKnownFromCacheReplaceAndOldCore() {
        val kv = MemKv()
        ModuleStore.resetForTest(null)
        ModuleStore.loadFrom(kv)
        assertFalse(ModuleStore.state.value.known)
        assertFalse(ModuleStore.state.value.isOn("bots"))
        ModuleStore.markKnown()                                  // 旧 Core：hello_ok 没表 → 表已知、全当开着
        assertTrue(ModuleStore.state.value.known)
        assertTrue(ModuleStore.state.value.isOn("bots"))

        ModuleStore.resetForTest(null)
        ModuleStore.loadFrom(kv)
        ModuleStore.replace(jsonOf("bots" to jsonOf("enabled" to false)))
        assertTrue(ModuleStore.state.value.isOff("bots"))
        ModuleStore.resetForTest(null)
        ModuleStore.loadFrom(kv)                                 // 冷启动读回缓存：首帧就已知
        assertTrue(ModuleStore.state.value.known)
        assertTrue(ModuleStore.state.value.isOff("bots"))
        ModuleStore.resetForTest(null)
    }

    @Test fun oldDefaultNeedsConfirmationButAnExplicitNameSurvives() {
        val kv = MemKv()
        kv.put("identity_name", "Familiar")
        assertNull(IdentityCache.load(kv))
        kv.put("identity_name", "小栗")
        assertEquals("小栗", IdentityCache.load(kv)?.name)
        IdentityCache.save(kv, IdentityCache.Entry("Familiar", null))
        assertEquals("Familiar", IdentityCache.load(kv)?.name)
    }

    @Test fun identityCacheRoundTrip() {
        val kv = MemKv()
        assertNull(IdentityCache.load(kv))                       // 首次安装：未知
        IdentityCache.save(kv, IdentityCache.Entry("小可", "🐣"))
        assertEquals(IdentityCache.Entry("小可", "🐣"), IdentityCache.load(kv))
        IdentityCache.save(kv, IdentityCache.Entry("小可", null)) // 去掉 emoji
        assertEquals(IdentityCache.Entry("小可", null), IdentityCache.load(kv))
    }

    @Test fun firstFrameMatchesChatBackground() {
        val res = java.io.File("src/main/res").takeIf { it.exists() } ?: java.io.File("app/src/main/res")
        val theme = res.resolve("values/themes.xml").readText()
        val color = dev.yoli.pam.ui.Muse.bg
        val hex = listOf(color.red, color.green, color.blue).joinToString("") { "%02X".format(kotlin.math.round(it * 255).toInt()) }
        assertTrue("android:windowBackground\">#$hex<" in theme)
        assertTrue("android:forceDarkAllowed\">false<" in theme)
        assertFalse(res.resolve("values-night/themes.xml").exists())
    }
}
