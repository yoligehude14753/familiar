// 分享页两端对齐（share T-266）：详情页算力链接打码同 Web maskCode；「指定的人」名单里的共享 ID 认法同 Web normId。
package dev.yoli.pam

import dev.yoli.pam.ui.maskCode
import dev.yoli.pam.ui.normShareId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ShareParityTest {
    @Test fun codeIsMaskedExceptPrefixAndLastFour() {
        assertEquals("FAMILIAR-••••-••••-••••-R3WB", maskCode("FAMILIAR-7KQ2-M9XD-4HTP-R3WB"))
        assertEquals("not a code", maskCode("not a code"))
    }

    @Test fun shareIdAcceptsDashesSpacesAndCase() {
        assertEquals("k3m7x7qap2wd4hrb", normShareId("K3M7-x7qa p2wd-4HRB"))
        assertNull(normShareId("k3m7-x7qa"))
        assertNull(normShareId("k3m7-x7qa-p2wd-4hr!"))
        assertNull(normShareId("k3m7-x7qa-p2wd-4hr1"))  // 1 不在 base32 里（同 Web normId）
    }
}
