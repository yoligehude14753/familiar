// 形象 policy 的本机缓存（SoulStore）：缓存往返、服务端结果覆盖缓存、旧 Core 不支持时用打包值、坏缓存兜底、拉取失败不算已知。
// 示例值用 tap.haptic_min_gap_ms；缓存里留着旧形象时期的键（style.name 等）不报错，也不影响画什么（SoulAvatarTest.badPolicyAndUnknownPathsFallBackToBundledMotion）。
// 跑：cd android && ./gradlew testCnDebugUnitTest --tests 'dev.yoli.pam.SoulPolicyCacheTest'
package dev.yoli.pam

import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.ui.ModuleStore
import dev.yoli.pam.ui.PlainKv
import dev.yoli.pam.ui.soul.SoulMotion
import dev.yoli.pam.ui.soul.SoulPolicy
import dev.yoli.pam.ui.soul.SoulStore
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class SoulPolicyCacheTest {
    private class MemKv : PlainKv {
        val m = HashMap<String, String>()
        override fun get(key: String) = m[key]
        override fun put(key: String, value: String) { m[key] = value }
    }

    private val bundled: SoulPolicy = SoulPolicy.parse(
        listOf("src/main/assets/soul_avatar.json", "app/src/main/assets/soul_avatar.json").map(::File).first { it.exists() }.readText()
    )
    private val gap0 = bundled.d("tap.haptic_min_gap_ms", 0.0)

    @Test fun bundledHasOnlyTheNewLook() {
        assertEquals("00-idle", SoulMotion.resolve(bundled, bundled, "idle").action)
        for (k in listOf("style", "shape", "palette", "pose", "mood", "head", "face")) assertFalse(k, bundled.has(k))   // 更早年间的形象表不再打包
    }

    @Test fun moduleStoreKnownFromCacheAndReplace() {
        val kv = MemKv()
        ModuleStore.resetForTest(null)
        ModuleStore.loadFrom(kv)
        assertFalse(ModuleStore.known.value)                                 // 没缓存：未知
        ModuleStore.replace(jsonOf("pupu_avatar" to jsonOf("enabled" to true)))
        assertTrue(ModuleStore.known.value)
        ModuleStore.resetForTest(null)
        ModuleStore.loadFrom(kv)                                             // 冷启动读回缓存
        assertTrue(ModuleStore.known.value)
        assertEquals(true, ModuleStore.state.value.table["pupu_avatar"]?.enabled)
        ModuleStore.resetForTest(null)
    }

    @Test fun policyCacheRoundTripAndServerOverride() {
        val kv = MemKv()
        SoulStore.resetForTest(bundled, kv)
        SoulStore.loadCachedFrom(kv)
        assertFalse(SoulStore.policyKnown)                                   // 无缓存：未知，policy 仍是打包值
        assertEquals(gap0, SoulStore.policy.d("tap.haptic_min_gap_ms", 0.0), 0.0)

        val v0 = SoulStore.policyVer.value
        SoulStore.applyServer(jsonOf("tap" to jsonOf("haptic_min_gap_ms" to 200), "style" to jsonOf("name" to "pupu")))   // 服务端到了：写缓存 + 热切换
        assertTrue(SoulStore.policyVer.value > v0)
        assertTrue(SoulStore.policyKnown)
        assertEquals(200.0, SoulStore.policy.d("tap.haptic_min_gap_ms", 0.0), 0.0)

        SoulStore.resetForTest(bundled, kv)                                  // 冷启动：缓存读回、和打包值深合并
        SoulStore.loadCachedFrom(kv)
        assertTrue(SoulStore.policyKnown)
        assertEquals(200.0, SoulStore.policy.d("tap.haptic_min_gap_ms", 0.0), 0.0)
        assertEquals(1500.0, SoulStore.policy.d("events.listening_release_ms", 0.0), 0.0)   // 打包值的其他键还在
        assertEquals("08-happy", SoulMotion.resolve(SoulStore.policy, bundled, "happy").action)              // 缓存里的旧键（style.name = pupu）不碍事

        SoulStore.applyServer(jsonOf("tap" to jsonOf("haptic_min_gap_ms" to 180)))   // 服务端结果覆盖缓存
        SoulStore.resetForTest(bundled, kv)
        SoulStore.loadCachedFrom(kv)
        assertEquals(180.0, SoulStore.policy.d("tap.haptic_min_gap_ms", 0.0), 0.0)
        SoulStore.resetForTest(bundled)
    }

    @Test fun oldCoreUnsupportedIsKnownWithBundled() {
        val kv = MemKv()
        SoulStore.resetForTest(bundled, kv)
        SoulStore.markUnsupported()
        assertTrue(SoulStore.policyKnown)
        assertEquals(gap0, SoulStore.policy.d("tap.haptic_min_gap_ms", 0.0), 0.0)
        assertNull(kv.get(SoulStore.CACHE_KEY))                              // 不写缓存
        SoulStore.resetForTest(bundled)
    }

    @Test fun corruptCacheFallsBack() {
        val kv = MemKv().apply { put(SoulStore.CACHE_KEY, "{not json"); put(ModuleStore.KEY, "[]") }
        SoulStore.resetForTest(bundled, kv)
        SoulStore.loadCachedFrom(kv)
        assertFalse(SoulStore.policyKnown)
        assertEquals("00-idle", SoulMotion.resolve(SoulStore.policy, bundled, "idle").action)                       // 照样画得出来
        ModuleStore.resetForTest(null)
        ModuleStore.loadFrom(kv)
        assertFalse(ModuleStore.known.value)
        SoulStore.resetForTest(bundled); ModuleStore.resetForTest(null)
    }

    @Test fun pullUnknownMethodMakesPolicyKnown() = runBlocking {
        val kv = MemKv()
        SoulStore.resetForTest(bundled, kv)
        SoulStore.pullPolicyWith { throw RpcException("unknown_method", shown = "unknown_method") }
        assertTrue(SoulStore.policyKnown)
        assertNull(kv.get(SoulStore.CACHE_KEY))                              // 打包值不写缓存
        SoulStore.resetForTest(bundled)
    }

    @Test fun pullFailureStaysUnknown() = runBlocking {
        for (code in listOf("offline", "timeout", "disconnected", "internal")) {
            val kv = MemKv()
            SoulStore.resetForTest(bundled, kv)
            SoulStore.pullPolicyWith { throw RpcException(code, shown = code) }
            assertFalse(code, SoulStore.policyKnown)
            assertNull(code, kv.get(SoulStore.CACHE_KEY))
        }
        val kv = MemKv()
        SoulStore.resetForTest(bundled, kv)
        SoulStore.pullPolicyWith { throw java.io.IOException("socket closed") }
        assertFalse(SoulStore.policyKnown)
        SoulStore.pullPolicyWith { jsonOf("ok" to true) }                    // 回包没有 values：不算已知
        assertFalse(SoulStore.policyKnown)
        SoulStore.resetForTest(bundled)
    }

    @Test fun pullValuesWritesCacheAndKnown() = runBlocking {
        val kv = MemKv()
        SoulStore.resetForTest(bundled, kv)
        SoulStore.pullPolicyWith { jsonOf("values" to jsonOf("tap" to jsonOf("haptic_min_gap_ms" to 200))) }
        assertTrue(SoulStore.policyKnown)
        SoulStore.resetForTest(bundled, kv)
        SoulStore.loadCachedFrom(kv)                                          // 冷启动读回
        assertTrue(SoulStore.policyKnown)
        assertEquals(200.0, SoulStore.policy.d("tap.haptic_min_gap_ms", 0.0), 0.0)
        SoulStore.resetForTest(bundled)
    }

}
