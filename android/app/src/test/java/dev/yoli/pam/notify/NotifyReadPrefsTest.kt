// 「设备通知」设置页的同意状态和读取范围对通知读取生效（NotificationCommands.visible 调 NotifyReadPrefs.allows）：纯规则，不需要 Android 环境。
package dev.yoli.pam.notify

import android.content.SharedPreferences
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class NotifyReadPrefsTest {
    private val wx = "com.tencent.mm"
    private val bank = "com.example.bank"
    private fun allows(consent: Boolean = true, enabled: Boolean = true, selectedOnly: Boolean = false, blocked: Set<String> = emptySet(), pkg: String = wx) =
        NotifyReadPrefs.allows(consent, enabled, selectedOnly, blocked, pkg)

    @Test fun noConsentNoNotification() {
        assertFalse(allows(consent = false))
        assertFalse(allows(consent = false, selectedOnly = true))
    }

    @Test fun disconnectedNoNotification() = assertFalse(allows(enabled = false))

    @Test fun allAppsReadsEveryApp() {
        assertTrue(allows(pkg = wx))
        assertTrue(allows(pkg = bank, blocked = setOf(bank))) // 「所有 App」时排除名单不生效（切回「指定的 App」才生效）
    }

    @Test fun selectedAppsSkipsBlockedOnes() {
        assertFalse(allows(selectedOnly = true, blocked = setOf(bank), pkg = bank))
        assertTrue(allows(selectedOnly = true, blocked = setOf(bank), pkg = wx))
    }
}

/** 内存里的 SharedPreferences：只实现 NotifyReadPrefs 用到的读写，让「prefs 缺失 / 只有 tier / 显式关闭」跑真实读写路径，不依赖 Android 环境。 */
private class FakePrefs(init: Map<String, Any> = emptyMap()) : SharedPreferences {
    val m = init.toMutableMap()
    override fun getAll(): MutableMap<String, *> = m
    override fun getString(k: String, d: String?) = m[k] as String? ?: d
    @Suppress("UNCHECKED_CAST") override fun getStringSet(k: String, d: MutableSet<String>?) = m[k] as MutableSet<String>? ?: d
    override fun getInt(k: String, d: Int) = m[k] as Int? ?: d
    override fun getLong(k: String, d: Long) = m[k] as Long? ?: d
    override fun getFloat(k: String, d: Float) = m[k] as Float? ?: d
    override fun getBoolean(k: String, d: Boolean) = m[k] as Boolean? ?: d
    override fun contains(k: String) = m.containsKey(k)
    override fun edit(): SharedPreferences.Editor = object : SharedPreferences.Editor {
        override fun putString(k: String, v: String?) = apply { if (v == null) m.remove(k) else m[k] = v }
        override fun putStringSet(k: String, v: MutableSet<String>?) = apply { if (v == null) m.remove(k) else m[k] = v }
        override fun putInt(k: String, v: Int) = apply { m[k] = v }
        override fun putLong(k: String, v: Long) = apply { m[k] = v }
        override fun putFloat(k: String, v: Float) = apply { m[k] = v }
        override fun putBoolean(k: String, v: Boolean) = apply { m[k] = v }
        override fun remove(k: String) = apply { m.remove(k) }
        override fun clear() = apply { m.clear() }
        override fun commit() = true
        override fun apply() {}
    }
    override fun registerOnSharedPreferenceChangeListener(l: SharedPreferences.OnSharedPreferenceChangeListener?) {}
    override fun unregisterOnSharedPreferenceChangeListener(l: SharedPreferences.OnSharedPreferenceChangeListener?) {}
}

/**
 * 0.4.0 回归 + 0.4.0.1「默认开」：系统通知使用权已授予、用户没在「设备通知」页表过态 → 读通知默认开（新装 / 从没有这道闸门的 461071 升级都一样）；
 * 用户表过态（断开连接 / 显式记过 false）一律保持关，默认值不覆盖；系统没授权永远不默认开。
 */
class NotifyConsentDefaultOnTest {
    private val wx = "com.tencent.mm"
    private fun prefs(init: Map<String, Any> = emptyMap(), granted: Boolean = true) = NotifyReadPrefs(FakePrefs(init), { granted })

    /** 461071→464006：461071 没有这道闸门，pam_channels 里没有 flag_consent / tier（只在系统里授过通知使用权），升级后第一次读 */
    @Test fun upgradePath461071To464006IsNotCutOff() {
        val p = prefs(emptyMap(), granted = true)
        assertTrue(p.consent && p.enabled && p.connected)
        assertTrue(p.allows(wx))
        assertNull(p.blockReason())
    }

    @Test fun prefsMissingAndSystemGrantedIsOnByDefault() = assertTrue(prefs().allows(wx))

    @Test fun prefsMissingAndSystemNotGrantedStaysOff() {
        val p = prefs(granted = false) // 系统授权仍是前提：没授权不默认开，走同意流程
        assertFalse(p.allows(wx))
        assertEquals("consent", p.blockReason())
    }

    @Test fun grantingSystemAccessLaterTurnsItOn() {
        var granted = false // 新装 → 之后在系统里授权（引导 / 权限页）：不用再点设备通知页
        val p = NotifyReadPrefs(FakePrefs(), { granted })
        assertFalse(p.allows(wx))
        granted = true
        assertTrue(p.allows(wx))
    }

    @Test fun tierWithoutConsentFollowsDefaultConsent() {
        assertTrue(prefs(mapOf("tier" to "read")).allows(wx)) // 旧版存过 read / read_and_reply、没有 flag_consent
        assertTrue(prefs(mapOf("tier" to "read_and_reply")).allows(wx))
        assertFalse(prefs(mapOf("tier" to "read"), granted = false).allows(wx))
    }

    @Test fun userDisconnectedStaysOff() {
        val p = prefs(mapOf("tier" to "off")) // 点过「断开连接」：没有 consent 键也不能被默认值覆盖
        assertFalse(p.allows(wx))
        assertEquals("disconnected", p.blockReason())
        val q = prefs(mapOf("flag_consent" to true, "tier" to "off"))
        assertFalse(q.allows(wx))
        assertEquals("disconnected", q.blockReason())
    }

    @Test fun explicitConsentFalseStaysOff() {
        val p = prefs(mapOf("flag_consent" to false))
        assertFalse(p.allows(wx))
        assertEquals("consent", p.blockReason())
        assertFalse(prefs(mapOf("flag_consent" to false, "tier" to "read_and_reply")).allows(wx))
    }

    @Test fun disconnectThenDefaultDoesNotComeBackAndReconnectWorks() {
        val p = prefs()
        assertTrue(p.allows(wx))
        p.enabled = false // 设置页「断开连接」
        assertFalse(p.allows(wx))
        assertEquals("disconnected", p.blockReason())
        p.consent = true; p.enabled = true // 同意流程「继续」
        assertTrue(p.allows(wx))
    }

    @Test fun scopeStillApplies() {
        val p = prefs()
        p.selectedOnly = true; p.blockedApps = setOf("com.example.bank")
        assertFalse(p.allows("com.example.bank"))
        assertTrue(p.allows(wx))
    }

    @Test fun blockReasonNamesTheMissingPiece() {
        assertEquals("consent", NotifyReadPrefs.blockReason(consent = false, enabled = false))
        assertEquals("consent", NotifyReadPrefs.blockReason(consent = false, enabled = true))
        assertEquals("disconnected", NotifyReadPrefs.blockReason(consent = true, enabled = false))
        assertNull(NotifyReadPrefs.blockReason(consent = true, enabled = true))
    }
}
