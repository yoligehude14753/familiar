// 干什么：设置 › 设备 的登录安全（ui/LoginSecurity.kt）的纯逻辑——每种登录事件用哪句话（认不出的不显示）、方式 / 路径的说法、auth.* 失败时的话；
//         以及中英文字符串资源里 strings_login_security.xml 两边键一致、没有内部词。
// 恢复码相关的用例随这些 RPC 一起删除（Core 不再提供 auth.recovery.* 这类接口）。
// 怎么跑：ops/release/tools/daheng_android.sh（testCnDebugUnitTest）
package dev.yoli.pam.ui

import dev.yoli.pam.R
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import org.w3c.dom.Element
import javax.xml.parsers.DocumentBuilderFactory

class LoginSecurityTest {
    @Test fun eventLines() {
        assertEquals(R.string.ls_ev_joined_via_fmt, LoginSecurityLogic.eventRes("device_joined", "pairing", true))
        assertEquals(R.string.ls_ev_joined_fmt, LoginSecurityLogic.eventRes("device_joined", null, false))
        assertEquals(R.string.ls_ev_logout_fmt, LoginSecurityLogic.eventRes("logout", null, false))
        assertEquals(R.string.ls_ev_logout_others_fmt, LoginSecurityLogic.eventRes("logout_others", null, false))
        assertEquals(R.string.ls_ev_removed_fmt, LoginSecurityLogic.eventRes("device_removed", null, false))
        assertNull("旧算力链接 / 恢复码事件随 Core 一起删了，不再显示", LoginSecurityLogic.eventRes("passphrase_changed", null, false))
        assertNull(LoginSecurityLogic.eventRes("something_new", null, false)) // 新 Core 加的事件：不显示
        assertEquals(R.string.ls_m_pairing, LoginSecurityLogic.methodRes("pairing"))
        assertEquals(R.string.ls_m_local, LoginSecurityLogic.methodRes("local"))
        assertNull(LoginSecurityLogic.methodRes("bogus"))
        assertEquals(R.string.ls_r_lan, LoginSecurityLogic.routeRes("lan"))
        assertNull(LoginSecurityLogic.routeRes(""))
    }

    @Test fun verifyErrors() {
        assertEquals(R.string.ls_failed, LoginSecurityLogic.verifyError("verify_failed"))
        assertEquals(R.string.ls_failed, LoginSecurityLogic.verifyError("too_many"))
        assertEquals(R.string.ls_failed, LoginSecurityLogic.verifyError("boom"))
        assertEquals(R.string.ls_failed, LoginSecurityLogic.verifyError(null))
    }

    private fun strings(channel: String): Map<String, String> {
        val root = listOf("app/src", "src", "../app/src").map { File(it) }
            .firstOrNull { File(it, "main/res/values/strings_login_security.xml").isFile }
            ?: error("找不到 strings_login_security.xml，不能验证渠道资源")
        val file = File(root, "$channel/res/values/strings_login_security.xml")
        val nodes = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(file).getElementsByTagName("string")
        return (0 until nodes.length).associate { i ->
            val node = nodes.item(i) as Element
            node.getAttribute("name") to node.textContent
        }.also { assertTrue("$file 没有字符串资源", it.isNotEmpty()) }
    }

    @Test fun stringsMatchAcrossChannels() {
        assertEquals(strings("main").keys, strings("global").keys)
    }

    @Test fun displayedStringsContainNoInternalTerms() {
        for (channel in listOf("main", "global")) for ((key, text) in strings(channel)) {
            for (bad in listOf("token", "中继", "Core", "服务端")) {
                assertFalse("$channel/$key 含内部词 $bad", text.contains(bad, ignoreCase = bad == "token"))
            }
        }
    }
}
