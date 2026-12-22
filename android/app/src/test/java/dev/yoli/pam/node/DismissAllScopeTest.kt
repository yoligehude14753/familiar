package dev.yoli.pam.node

import org.junit.Assert.assertEquals
import org.junit.Test

class DismissAllScopeTest {
    private data class N(val key: String, val inScope: Boolean, val clearable: Boolean)

    private fun pick(all: List<N>) = NotificationCommands.pickKeys(all, { it.inScope }, { it.clearable }, { it.key })

    /** 读取范围外的 App（用户排除的）和常驻通知不能被「清除全部」带走 */
    @Test fun onlyInScopeClearableAreDismissed() {
        val all = listOf(N("wx", true, true), N("bank", false, true), N("svc", true, false), N("sms", true, true))
        assertEquals(listOf("wx", "sms"), pick(all))
    }

    @Test fun nothingInScopeDismissesNothing() = assertEquals(emptyList<String>(), pick(listOf(N("a", false, true))))

    @Test fun allInScopeAllDismissed() = assertEquals(listOf("a", "b"), pick(listOf(N("a", true, true), N("b", true, true))))
}
