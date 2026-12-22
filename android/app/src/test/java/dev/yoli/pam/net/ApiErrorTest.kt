// 401（AuthN）与 403（AuthZ）分流的判据：规范 §2.2 契约 A，与 web/src/lib/http.ts 的 classifyFailure 同一份码表。
// 这一层必须是纯 Kotlin（不碰 Android Context）：tr() 在单测里返回空串，判据绝不能依赖资源。
package dev.yoli.pam.net

import dev.yoli.pam.proto.jsonOf
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ApiErrorTest {

    // ---------- 401 三码 → AuthN ----------

    @Test fun `401 三码都判 AuthN`() {
        for (code in listOf("token_invalid", "token_expired", "device_revoked")) {
            assertEquals("$code 应该判 AuthN", ApiFailure.AuthN, ApiError.classify(401, code))
            assertTrue(ApiError.isAuthN(code = code))
        }
    }

    @Test fun `无码的 401 也判 AuthN（老 Core 状态码兜底）`() {
        assertEquals(ApiFailure.AuthN, ApiError.classify(401))
        assertEquals(ApiFailure.AuthN, ApiError.classify(401, null))
        assertEquals(ApiFailure.AuthN, ApiError.classify(401, ""))
    }

    @Test fun `码优先于状态码：401 上带着 403 的码，按码判 AuthZ`() {
        // 代理层塞错状态码时，Core 的码更可信
        assertEquals(ApiFailure.AuthZ, ApiError.classify(401, "fence_denied"))
    }

    // ---------- 403 授权码 → AuthZ ----------

    @Test fun `403 授权码全部判 AuthZ且一个都不许清会话`() {
        // 七个授权码 + 设备超限（契约 1：HTTP 403 / code device_limit，RC6 W09 新增）
        val codes = listOf(
            "fence_denied", "role_insufficient", "os_permission_denied", "cloud_review_disabled",
            "policy_locked", "project_frozen", "readonly_admin_violation",
            "device_limit",
        )
        assertEquals(8, codes.size)
        assertEquals(ApiError.AUTHZ_CODES, codes.toSet())
        for (code in codes) {
            assertEquals("$code 应该判 AuthZ", ApiFailure.AuthZ, ApiError.classify(403, code))
            assertTrue(ApiError.isAuthZ(code = code))
            assertFalse("$code 不许判 AuthN", ApiError.isAuthN(code = code))
        }
    }

    @Test fun `无码的 403 判 AuthZ（老 Core 兜底）`() {
        assertEquals(ApiFailure.AuthZ, ApiError.classify(403))
        assertEquals(ApiFailure.AuthZ, ApiError.classify(403, null))
    }

    // ---------- 无 code 的 5xx / 网络错 → Other ----------

    @Test fun `无 code 的 503 是 Other——Core 重启不许把人踢回加入页`() {
        assertEquals(ApiFailure.Other, ApiError.classify(503))
        assertEquals(ApiFailure.Other, ApiError.classify(502))
        assertEquals(ApiFailure.Other, ApiError.classify(504))
        assertEquals(ApiFailure.Other, ApiError.classify(500))
        assertFalse(ApiError.isAuthN(503))
        assertFalse(ApiError.isAuthZ(503))
    }

    @Test fun `没有状态码也没有码（网络错）是 Other`() {
        assertEquals(ApiFailure.Other, ApiError.classify(null, null))
        assertEquals(ApiFailure.Other, ApiError.classify())
        assertEquals(ApiFailure.Other, ApiError.classify(200))
        assertEquals(ApiFailure.Other, ApiError.classify(429))
    }

    @Test fun `不认识的码按状态码兜底`() {
        assertEquals(ApiFailure.AuthN, ApiError.classify(401, "unknown_code"))
        assertEquals(ApiFailure.AuthZ, ApiError.classify(403, "unknown_code"))
        assertEquals(ApiFailure.Other, ApiError.classify(400, "bad_request"))
    }

    // ---------- device_removed 走自己的路 ----------

    @Test fun `device_removed 不在这两档里：它是设备被移除，保持既有语义`() {
        assertFalse(ApiError.DEVICE_REMOVED in ApiError.AUTHN_CODES)
        assertFalse(ApiError.DEVICE_REMOVED in ApiError.AUTHZ_CODES)
        assertEquals("device_removed", ApiError.DEVICE_REMOVED)
    }

    @Test fun `403 device_removed 不靠分类器：它在分类器之前就有自己的异常`() {
        // device_removed 不在七码里，按状态码兜底会被判成 AuthZ——所以 AuthApi.post 必须先看它、先抛 DeviceRemovedException。
        // 真正的端到端断言在 net/LoginFlowTest.removedDeviceGetsRemovedNotRetry（MockWebServer 回 403 device_removed）。
        val body = jsonOf("error" to jsonOf("code" to ApiError.DEVICE_REMOVED))
        assertEquals(ApiError.DEVICE_REMOVED, ApiError.codeOf(body))
        assertEquals("码表里没有它 → 只能按 403 兜底，所以必须先判", ApiFailure.AuthZ, ApiError.classify(403, ApiError.codeOf(body)))
    }

    // ---------- 错误体取码 ----------

    @Test fun `错误体两种形状都认`() {
        assertEquals("fence_denied", ApiError.codeOf(jsonOf("error" to jsonOf("code" to "fence_denied"))))
        assertEquals("policy_locked", ApiError.codeOf(jsonOf("code" to "policy_locked")))
        assertNull(ApiError.codeOf(jsonOf("error" to "not an object")))
        assertNull(ApiError.codeOf(null))
    }

    @Test fun `字符串错误体：HTML 错误页与半截 JSON 都不猜`() {
        assertNull(ApiError.codeOfJson(null))
        assertNull(ApiError.codeOfJson(""))
        assertNull(ApiError.codeOfJson("<html><body>502 Bad Gateway</body></html>"))
        assertNull(ApiError.codeOfJson("{\"error\":"))
        assertNull(ApiError.codeOfJson("{}"))
        assertEquals("role_insufficient", ApiError.codeOfJson("{\"error\":{\"code\":\"role_insufficient\"}}"))
        assertEquals("project_frozen", ApiError.codeOfJson("  {\"code\":\"project_frozen\"}  "))
    }

    @Test fun `状态加错误体一起判：401 体里是 AuthN，403 体里是 AuthZ`() {
        assertEquals(ApiFailure.AuthN, ApiError.classifyBody(401, "{\"error\":{\"code\":\"token_expired\"}}"))
        assertEquals(ApiFailure.AuthZ, ApiError.classifyBody(403, "{\"error\":{\"code\":\"cloud_review_disabled\"}}"))
        assertEquals(ApiFailure.Other, ApiError.classifyBody(503, "{\"error\":{\"code\":\"core_starting\"}}"))
        assertEquals(ApiFailure.AuthN, ApiError.classifyBody(401, "<html>401</html>"))
    }

    // ---------- 公网入口「先去拿加入链接」 ----------

    @Test fun `只有 401 与 503 要加入链接，403 与 5xx 都不是登录问题`() {
        assertTrue(ApiError.joinRequired(401))
        assertTrue(ApiError.joinRequired(503))
        assertFalse("403 授权失败不是登录失效", ApiError.joinRequired(403))
        assertFalse(ApiError.joinRequired(502))
        assertFalse(ApiError.joinRequired(500))
        assertFalse(ApiError.joinRequired(null))
    }

    // ---------- 设备超限（跨路契约 1：HTTP 403 / code device_limit） ----------

    @Test fun `device_limit 判 AuthZ 绝不清会话`() {
        assertEquals(ApiFailure.AuthZ, ApiError.classify(403, ApiError.DEVICE_LIMIT))
        assertTrue(ApiError.isAuthZ(403, "device_limit"))
        assertFalse("设备超限不是令牌不认", ApiError.isAuthN(403, "device_limit"))
        assertFalse("设备超限不是登录问题，别把人送回加入页", ApiError.joinRequired(403))
        // WS 错误帧只有 code、没有状态码：也得按 AuthZ 走（就地提示、不清凭据）
        assertEquals(ApiFailure.AuthZ, ApiError.classify(null, "device_limit"))
        assertTrue(ApiError.AUTHZ_CODES.contains("device_limit"))
    }

    @Test fun `device_limit 的错误体走同一条判据`() {
        assertEquals(ApiFailure.AuthZ, ApiError.classifyBody(403, "{\"error\":{\"code\":\"device_limit\"}}"))
        assertEquals(ApiFailure.AuthZ, ApiError.classifyBody(403, "{\"code\":\"device_limit\"}"))
    }
}
