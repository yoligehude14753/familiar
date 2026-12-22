// 401（AuthN）与 403（AuthZ）分流：规范 §2.2 契约 A「AuthN(401) vs AuthZ(403) 全栈协议」，与 web/src/lib/http.ts、
// macOS 的 ApiError 同一份码表 —— 三端只有一套判据，端上不许各写一遍 `== 401`。
//
// 两类失败在用户看来都是「不让做」，但处置完全相反：
//   401 = 这台设备 / 这张令牌不再被认（token_invalid / token_expired / device_revoked）→ 清会话 + 回配对（加入）页重新接；
//   403 = 认得出你是谁，只是这件事不归你做（fence_denied / role_insufficient / os_permission_denied /
//         cloud_review_disabled / policy_locked / project_frozen / readonly_admin_violation）→ 只就地提示一句，
//         绝不清登录态、绝不跳配对页、绝不触发重新登录（不然用户以为被踢出去了，其实只是没这个权限）。
//
// 判据是错误码优先、HTTP 状态兜底：Core 的 WS res 帧只有 code 没有状态码，HTTP 端点两样都有。
// 兜底红线：没有 code 的 5xx（502 / 503 / 504）永远不算 AuthN —— 它是对面坏了或正在重启，按「稍后重试」处理；
// 以前 503 被当成「要重新配对」，一次 Core 重启就把所有人踢回加入页。
//
// 本文件不依赖 Android（纯 Kotlin + kotlinx.serialization），单测直接跑 JVM：net/ApiErrorTest.kt。
package dev.yoli.pam.net

import dev.yoli.pam.proto.str
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject

/** 一次失败的三种处置：要重新配对（AuthN）/ 就地提示（AuthZ）/ 都不是（Other：网络、5xx、业务错） */
enum class ApiFailure { AuthN, AuthZ, Other }

object ApiError {
    /** 401 专用码：令牌缺失 / 过期 / 签名无效 / 设备已被吊销。只有这三个该清会话 */
    val AUTHN_CODES: Set<String> = setOf("token_invalid", "token_expired", "device_revoked")

    /** 403 专用码：全部授权类拒绝，一个都不许清会话 */
    val AUTHZ_CODES: Set<String> = setOf(
        "fence_denied", "role_insufficient", "os_permission_denied", "cloud_review_disabled",
        "policy_locked", "project_frozen", "readonly_admin_violation",
        // 设备超限（跨路契约 1）：HTTP 403 + code device_limit。它是「这台 Core 最多 16 台设备，你得先移除一台」，
        // 不是令牌不认 —— 列在这里是为了让只有 code 没有状态码的 WS 错误帧也走 AuthZ 那一档（就地提示、不清会话）。
        DEVICE_LIMIT,
    )

    /** 设备数到顶（契约：HTTP 403 / code device_limit）：提示「已达 16 台设备上限，请先在设置 › 设备移除一台」，不清登录态 */
    const val DEVICE_LIMIT = "device_limit"

    /** 设备被移除（login / refresh 回 403 device_removed，或连接收到 device_removed 错误帧）：保持既有语义，单独抛 [DeviceRemovedException]。
     *  它既不是「令牌过期」也不是「权限不够」，是这台设备在这个 Core 上被删掉了 —— 不走分类器的两档，先于分类器判。 */
    const val DEVICE_REMOVED = "device_removed"

    /** 错误体最大认多大：Core 的 error 对象是几十字节的小 JSON；再大的是网关的 HTML 错误页，不去猜里面的码（同 web MAX_ERROR_BODY） */
    const val MAX_ERROR_BODY = 16 * 1024

    /**
     * 一次失败属于哪一类。顺序：码 > 状态码 > Other。
     * 先看码是因为 WS 的 res 帧没有 HTTP 状态；随后按状态兜底，让老 Core（还不发这些码）也能分对。
     */
    fun classify(status: Int? = null, code: String? = null): ApiFailure {
        if (!code.isNullOrBlank()) {
            if (code in AUTHN_CODES) return ApiFailure.AuthN
            if (code in AUTHZ_CODES) return ApiFailure.AuthZ
        }
        return when (status) {
            401 -> ApiFailure.AuthN
            403 -> ApiFailure.AuthZ
            else -> ApiFailure.Other
        }
    }

    fun isAuthN(status: Int? = null, code: String? = null): Boolean = classify(status, code) == ApiFailure.AuthN
    fun isAuthZ(status: Int? = null, code: String? = null): Boolean = classify(status, code) == ApiFailure.AuthZ

    /**
     * 公网入口上「先去电脑拿一次性加入链接」的两种回应：401（没凭据 / 凭据不认）与 503（Core 还没起 / 入口不免登录）。
     * 只有这两档走 [JoinRequiredException]；403 与 5xx 都不是登录问题，照原样抛给界面（403 就地提示）。
     */
    fun joinRequired(status: Int?): Boolean = status == 503 || classify(status) == ApiFailure.AuthN

    /** 从 Core 的错误体里取码（{error:{code}} 与平铺 {code} 两种都认）；取不到返回 null，交给状态码兜底 */
    fun codeOf(body: JsonObject?): String? =
        (body?.get("error") as? JsonObject)?.str("code") ?: body?.str("code")

    /** 从已经读成字符串的错误体里取码：网关的错误页、半截 JSON、空体一律 null（不去猜） */
    fun codeOfJson(text: String?): String? {
        val t = text?.trim().orEmpty()
        if (t.isEmpty() || !t.startsWith("{")) return null
        return runCatching { codeOf(Json.parseToJsonElement(t) as? JsonObject) }.getOrNull()
    }

    /** HTTP 回应的状态 + 错误体 → 分类：401/403 的判定只走这一条（[FileTransfer]、[ResumableDownload]、[AuthApi] 共用） */
    fun classifyBody(status: Int, body: String?): ApiFailure = classify(status, codeOfJson(body))
}
