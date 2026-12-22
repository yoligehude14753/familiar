// 表单「服务器」一格的解析（ownmachine/SshTarget.kt）：每种写法各一条，非法输入返回 null。
package dev.yoli.pam.ownmachine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SshTargetTest {
    private fun p(s: String) = SshTarget.parse(s)

    @Test fun sshCommandForms() {
        assertEquals(SshTarget("203.0.113.10", 2222, "ubuntu"), p("ssh ubuntu@203.0.113.10 -p 2222"))
        assertEquals(SshTarget("203.0.113.10", 2222, "ubuntu"), p("ssh -p 2222 ubuntu@203.0.113.10"))
        assertEquals(SshTarget("my.server.com", 22, "root"), p("ssh root@my.server.com"))
        assertEquals(SshTarget("my.server.com", 22, "root"), p("ssh my.server.com"))
        // 前后空白、多个空格、输入法把首字母变大写
        assertEquals(SshTarget("h", 2222, "u"), p("  \tSsh   u@h   -p  2222 \n"))
        // 没写 ssh 也认 -p
        assertEquals(SshTarget("h", 2222, "u"), p("u@h -p 2222"))
    }

    @Test fun shortForms() {
        assertEquals(SshTarget("203.0.113.10", 2222, "ubuntu"), p("ubuntu@203.0.113.10:2222"))
        assertEquals(SshTarget("203.0.113.10", 22, "ubuntu"), p("ubuntu@203.0.113.10"))
        assertEquals(SshTarget("203.0.113.10", 22, "root"), p("203.0.113.10"))
        assertEquals(SshTarget("my-box.example.com", 2222, "root"), p("my-box.example.com:2222"))
        assertEquals(SshTarget("h", 22, "root"), p(" h "))
        // 主机就叫 ssh
        assertEquals(SshTarget("ssh", 22, "root"), p("ssh"))
        // -p 和 host:端口 都写了：以 -p 为准
        assertEquals(SshTarget("h", 2222, "root"), p("ssh h:22 -p 2222"))
    }

    @Test fun ipv6() {
        assertEquals(SshTarget("::1", 22, "root"), p("[::1]:22"))
        assertEquals(SshTarget("::1", 22, "root"), p("[::1]"))
        assertEquals(SshTarget("2001:db8::7", 2222, "ubuntu"), p("ssh ubuntu@[2001:db8::7]:2222"))
        assertEquals(SshTarget("2001:db8::7", 2222, "ubuntu"), p("ssh -p 2222 ubuntu@[2001:db8::7]"))
        // 没带方括号：整段当主机
        assertEquals(SshTarget("fe80::1", 22, "root"), p("fe80::1"))
    }

    @Test fun invalidInput() {
        for (bad in listOf(
            "", "   ", "ssh -p 22",
            "h:0", "h:65536", "h:99999", "h:123456", "h:", "h:abc", "ssh h -p 70000", "ssh h -p", "ssh h -p x", "[::1]:0", "[::1]:x",
            "my host", "ssh u@my host", "u@h extra",
            "user@", "ssh user@", "@h", "user@:22", ":22",
            "[::1", "[::1]22", "[]",
            "-oProxyCommand=x", "ssh -i key u@h", "-l@h", "u@-h", "u;rm@h", "h/path", "u@h:22:33x]",
        )) assertNull(bad, p(bad))
    }

    @Test fun passwordStaysOutOfParseAndToString() {
        assertEquals("", p("u@h")!!.password)
        assertEquals("SshTarget(u@h:22)", p("u@h")!!.copy(password = "s3cret").toString())
    }
}
