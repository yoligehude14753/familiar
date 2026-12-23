// 切主机 / 主动退出 / 重置时清会话必须把手边票（refresh_token / device_secret）一起清掉，
// 不能让旧主机的票经 CoreClient.nextNoiseToken 继续发给新主机；普通刷新只换 refresh_token、device_secret 沿用。
package dev.yoli.pam.net

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class AuthTicketResetTest {
    @After fun clean() { AuthApi.clearTicket() }

    @Test fun clearTicketDropsRefreshTokenAndDeviceSecret() {
        AuthApi.noteTicket("rt_old", "ds_old")
        assertEquals("rt_old", AuthApi.ticket()?.refreshToken)
        assertEquals("ds_old", AuthApi.ticket()?.deviceSecret)
        AuthApi.clearTicket()
        assertNull("清会话后旧票不能再被 nextNoiseToken 取到", AuthApi.ticket())
    }

    @Test fun refreshOnlyTicketKeepsDeviceSecret() {
        AuthApi.noteTicket("rt_old", "ds_old")
        AuthApi.noteTicket("rt_new", null)
        assertEquals("rt_new", AuthApi.ticket()?.refreshToken)
        assertEquals("ds_old", AuthApi.ticket()?.deviceSecret)
    }
}
