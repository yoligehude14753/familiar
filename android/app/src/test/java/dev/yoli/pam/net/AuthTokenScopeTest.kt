// 卡片数据里的 url 不能把登录令牌送到 Core 以外的主机：相对路径和 Core 自己的入口可以，别的主机、别的端口、别的协议一律不带。
package dev.yoli.pam.net

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AuthTokenScopeTest {
    private val core = "http://192.168.1.5:18810"

    @Test fun relativePathsAndCoreOwnUrlsKeepTheToken() {
        assertTrue(AuthApi.sendsTokenTo(core, "/v1/artifacts/a1/file", emptyList()))
        assertTrue(AuthApi.sendsTokenTo(core, "http://192.168.1.5:18810/v1/files/f1", emptyList()))
        assertTrue(AuthApi.sendsTokenTo("https://familiar.example.org", "https://FAMILIAR.example.org/v1/sites/t/x.mp4", emptyList()))
    }

    @Test fun foreignHostPortOrSchemeNeverGetsTheToken() {
        for (u in listOf(
            "http://evil.example.com/v1/artifacts/a1/file",
            "http://192.168.1.5:9999/v1/files/f1",          // 同主机别的端口
            "https://192.168.1.5:18810/v1/files/f1",        // 同主机别的协议
            "http://192.168.1.5.evil.com:18810/x",           // 前缀相似
            "http://192.168.1.5:18810@evil.com/x",           // userinfo 伪装
            "http:///no-host",
        )) assertFalse(u, AuthApi.sendsTokenTo(core, u, emptyList()))
    }
}
