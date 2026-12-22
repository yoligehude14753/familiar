package dev.yoli.pam.diag

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

class LogRedactTest {
    @Test fun secretsAreMasked() {
        val cases = listOf(
            "hello token=abcd1234efgh5678 ok" to "abcd1234efgh5678",
            """{"run_token":"prun_9f8e7d6c5b4a"}""" to "prun_9f8e7d6c5b4a",
            "Authorization: Bearer eyJhbGciOi.payload.sig" to "eyJhbGciOi",
            "加入 familiar://join#eyJ1cmxzIjpbXX0.AbCd" to "eyJ1cmxzIjpbXX0",
            "口令 FAMILIAR-ABCD-2345-WXYZ-9876 已处理" to "ABCD-2345",
            "GET https://x.y/v1/bulk?ticket=zzzz9999yyyy&a=1" to "zzzz9999yyyy",
            "password: hunter2hunter2" to "hunter2hunter2",
        )
        for ((line, secret) in cases) {
            val out = LogRedact.clean(line)
            assertFalse("$line → $out", out.contains(secret))
            assertEquals(true, out.contains(LogRedact.MASK))
        }
    }

    @Test fun ordinaryDiagnosticsAreUntouched() {
        val lines = listOf(
            "传图 HTTP 409", "这一轮停在 413", "进程启动 pid=123", "加入成功（第 2 次连接）", "取传输连接票据失败（unknown_method），大文件走聊天连接",
            "调模型出错（timeout），1000 ms 后第 1 次重试", "token 过期", "code=404", "配对步骤 a=1 b=2",
        )
        for (l in lines) assertEquals(l, LogRedact.clean(l))
    }
}
