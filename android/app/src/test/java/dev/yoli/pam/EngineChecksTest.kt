// 引擎自检四项在模型页的状态标记（同 web lib/engineChecks.ts）：Core 的 state 优先，旧 Core 没 state 时按 ok 推。
package dev.yoli.pam

import dev.yoli.pam.ui.EngineChecks
import org.junit.Assert.assertEquals
import org.junit.Test

class EngineChecksTest {
    @Test fun failuresSelectLocalMessagesInsteadOfDisplayingProviderText() {
        assertEquals(R.string.mdl_test_key, EngineChecks.errorRes("credential_unreadable"))
        assertEquals(R.string.mdl_test_tools, EngineChecks.errorRes("tools_unsupported"))
        assertEquals(R.string.mdl_test_connect, EngineChecks.errorRes("timeout"))
        assertEquals(R.string.shr_st_daily, EngineChecks.errorRes("share_daily"))
        assertEquals(R.string.mdl_test_failed, EngineChecks.errorRes("HTTP 500"))
        assertEquals(R.string.mdl_test_failed, EngineChecks.errorRes(null))
    }

    @Test fun stateAndMark() {
        assertEquals(listOf("output_limit", "context", "idle_unload", "cancel", "early_stop"), EngineChecks.IDS.map { it.first })
        assertEquals("na", EngineChecks.state("na", true))
        assertEquals("pass", EngineChecks.state(null, true))
        assertEquals("fail", EngineChecks.state(null, false))
        assertEquals(listOf("✓", "!", "–", "?"), listOf("pass", "fail", "na", "unknown").map(EngineChecks::mark))
    }
}
