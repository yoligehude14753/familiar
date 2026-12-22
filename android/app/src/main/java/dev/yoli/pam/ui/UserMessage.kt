// 错误码 → 用户文案（onboarding-empty §7）：界面不显示 Core 原文、方法名、异常类名；原文只进 Log.w。
// 用法：userMessage(e)；RpcException 构造时已用它生成 message，页面直接用 e.message 也安全。
package dev.yoli.pam.ui

import android.util.Log
import dev.yoli.pam.R
import dev.yoli.pam.net.AuthZException
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.tr

/**
 * 403（AuthZ）各码给用户的一句话：只就地提示，不出现码本身、不出现后端原文；未知码 / 无码给通用句。
 * 码表是 dev.yoli.pam.net.ApiError.AUTHZ_CODES（与 web/src/lib/http.ts 同一份），文案在 strings_authz.xml（cn / global 各一份）。
 * 401（AuthN）不在这里：它保持既有「这台手机还没有加入」/ 重新配对那一套。
 */
fun authzText(code: String?): String = when (code) {
    "fence_denied" -> tr(R.string.authz_fence_denied)
    "role_insufficient" -> tr(R.string.authz_role_insufficient)
    "os_permission_denied" -> tr(R.string.authz_os_permission_denied)
    "cloud_review_disabled" -> tr(R.string.authz_cloud_review_disabled)
    "policy_locked" -> tr(R.string.authz_policy_locked)
    "project_frozen" -> tr(R.string.authz_project_frozen)
    "readonly_admin_violation" -> tr(R.string.authz_readonly_admin_violation)
    // 设备超限（契约 1）：说清下一步去哪做，不说「没权限」也不提错误码；不清登录态（403 一律不清）
    "device_limit" -> tr(R.string.authz_device_limit)
    else -> tr(R.string.authz_other)
}

fun userMessageByCode(code: String?): String = when (code) {
    "offline" -> tr(R.string.err_offline)
    "disconnected" -> tr(R.string.err_disconnected)
    "timeout", "too_large", "overloaded" -> tr(R.string.err_timeout)  // Core 回的三个「稍后重试」码（M58）：同一个现有状态，不新写文案
    "busy" -> tr(R.string.err_busy)
    "not_found" -> tr(R.string.err_not_found)
    // devices.pairing.create 的 no_reachable_entry：名册里一条别的设备能连上的入口都没有（不是「再试一次」能解决的）
    "no_reachable_entry" -> tr(R.string.err_no_reachable)
    // 403 的七个授权码走就地提示那一套文案（与 web authzText 同一批句子）
    "fence_denied", "role_insufficient", "os_permission_denied", "cloud_review_disabled",
    "policy_locked", "project_frozen", "readonly_admin_violation" -> authzText(code)
    // 设备超限也是 403：WS res 帧只带 code 时走这里（HTTP 那几条路走 AuthZException / authzText）
    "device_limit" -> authzText(code)
    else -> tr(R.string.err_generic)
}

/** RpcException 的 message 已是用户文案（含调用方指定的 shown）；其他异常（IOException、SerializationException 等）换成通用文案，原文只进 Log.w */
fun userMessage(e: Throwable?): String {
    if (e is RpcException) { e.message?.let { return it } }
    // AuthZException 自己带着那句权限文案（登录 / 刷新被 403 拒时产生）：原样上屏，不当成「出了点问题」
    if (e is AuthZException) { e.message?.takeIf { it.isNotBlank() }?.let { return it } ?: return authzText(e.code) }
    if (e != null) Log.w("pam", "error: ${e.javaClass.simpleName}: ${e.message}")
    return userMessageByCode(null)
}
