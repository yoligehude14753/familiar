package dev.yoli.pam.node

import android.content.Context
import android.content.ContextWrapper
import android.content.ContentResolver
import android.content.SharedPreferences
import dev.yoli.pam.BuildConfig
import dev.yoli.pam.R
import dev.yoli.pam.net.ClientConfig
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import dev.yoli.pam.SystemGrantPolicy
import dev.yoli.pam.accessibility.A11yGrant
import dev.yoli.pam.hands.shell.ShellGrants
import dev.yoli.pam.hands.shell.WirelessDebuggingRestore
import dev.yoli.pam.shell.IPamShell
import java.io.File
import java.lang.reflect.Proxy
import javax.xml.parsers.DocumentBuilderFactory
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 授权策略只看无限制模式开关（默认关 = 正式版行为）、合并清单始终声明 WRITE_SECURE_SETTINGS，以及正式版行为下的写入入口。 */
class SystemPermissionConsentTest {
    private fun file(path: String) = File(path).readText()

    @Test fun policyDefaultsToOfficialBehaviorAndFollowsTheSwitch() {
        SystemGrantPolicy.resetForTest()
        ClientConfig.resetForTest(null)
        try {
            assertTrue(SystemGrantPolicy.userOnlySystemGrants)
            assertFalse(SystemGrantPolicy.appMayChangeSystemGrants)
            assertEquals(R.string.pg_title, SystemGrantPolicy.grantText(R.string.pg_title))
            ClientConfig.onSnapshot(buildJsonObject { put("values", buildJsonObject { put("edition", buildJsonObject { put("unrestricted", true) }) }) })
            assertFalse(SystemGrantPolicy.userOnlySystemGrants)
            assertEquals(R.string.pg_title_unrestricted, SystemGrantPolicy.grantText(R.string.pg_title))
            ClientConfig.onSnapshot(buildJsonObject { put("values", buildJsonObject { put("edition", buildJsonObject { put("unrestricted", "true") }) }) })
            assertTrue("字符串 \"true\" 不算开", SystemGrantPolicy.userOnlySystemGrants)
        } finally {
            ClientConfig.resetForTest(null)
            SystemGrantPolicy.resetForTest()
        }
    }

    @Test fun unrestrictedWordingExistsInBothLanguages() {
        val key = Regex("""<string name="([^"]+)"""")
        fun keys(path: String) = key.findAll(file(path)).map { it.groupValues[1] }.toSet()
        val zh = keys("src/main/res/values/strings_perm_guide_unrestricted.xml")
        val en = keys("src/global/res/values/strings_perm_guide_unrestricted.xml")
        assertEquals(SystemGrantPolicy.unrestrictedTextIds.size, zh.size)
        assertEquals(zh, en)
        assertTrue(zh.all { it.endsWith("_unrestricted") })
    }

    @Test fun mergedManifestAlwaysDeclaresSecureSettings() {
        val manifest = File("build/intermediates/merged_manifests/${BuildConfig.FLAVOR}${BuildConfig.BUILD_TYPE.replaceFirstChar { it.uppercase() }}/process${BuildConfig.FLAVOR.replaceFirstChar { it.uppercase() }}${BuildConfig.BUILD_TYPE.replaceFirstChar { it.uppercase() }}Manifest/AndroidManifest.xml")
        assertTrue("缺少当前变体合并清单：$manifest", manifest.isFile)
        val factory = DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
        val nodes = factory.newDocumentBuilder().parse(manifest).getElementsByTagName("uses-permission")
        assertTrue("合并清单没有权限", nodes.length > 0)
        val permissions = (0 until nodes.length).map {
            nodes.item(it).attributes.getNamedItemNS("http://schemas.android.com/apk/res/android", "name").nodeValue
        }.toSet()
        assertTrue(A11yGrant.WRITE_SECURE_SETTINGS in permissions)
    }

    @Test fun officialEditionRefusesAccessibilityAndShellWrites() = runBlocking {
        var contextCalls = 0
        var shellCalls = 0
        fun unexpectedContext(): Nothing { contextCalls++; error("官方版不应进入系统设置访问") }
        val ctx = object : ContextWrapper(null) {
            override fun checkSelfPermission(permission: String): Int = unexpectedContext()
            override fun getApplicationContext(): Context = unexpectedContext()
            override fun getContentResolver(): ContentResolver = unexpectedContext()
            override fun getSharedPreferences(name: String, mode: Int): SharedPreferences = unexpectedContext()
            override fun getPackageName(): String = unexpectedContext()
            override fun getSystemService(name: String): Any = unexpectedContext()
        }
        val shell = Proxy.newProxyInstance(IPamShell::class.java.classLoader, arrayOf(IPamShell::class.java)) { _, _, _ ->
            shellCalls++
            error("官方版不应调用 shell")
        } as IPamShell
        try {
            SystemGrantPolicy.userOnlySystemGrants = true
            assertFalse(A11yGrant.enableSelf(ctx))
            A11yGrant.dropShortcut(ctx)
            A11yGrant.restoreIfRevoked(ctx)
            assertFalse(A11yGrant.repairIfUnbound(ctx, shell))
            assertTrue(ShellGrants.run(ctx, shell).isEmpty())
            assertEquals(0, contextCalls)
            assertEquals(0, shellCalls)
        } finally {
            SystemGrantPolicy.resetForTest()
        }
    }

    @Test fun officialEditionDoesNotReadOrWriteTheWirelessSwitch() {
        var reads = 0
        val writes = mutableListOf<Boolean>()
        val marker = object : WirelessDebuggingRestore.Marker { override var byFamiliar = false }
        val switch = WirelessDebuggingRestore(read = { reads++; false }, write = { writes += it; true }, marked = marker)
        try {
            SystemGrantPolicy.userOnlySystemGrants = true
            assertFalse(switch.turnOn())
            assertEquals(0, reads)
            assertTrue(writes.isEmpty())
            assertFalse(marker.byFamiliar)
            SystemGrantPolicy.userOnlySystemGrants = false
            assertTrue(switch.turnOn())
            assertEquals(1, reads)
            assertEquals(listOf(true), writes)
            assertTrue(marker.byFamiliar)
        } finally {
            SystemGrantPolicy.resetForTest()
        }
    }
}
