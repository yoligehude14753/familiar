// 操作失败时给用户的那一句（唯一入口，和 web lib/errors.ts errorText 同一套规则；用例 proto/vectors/error_text_raw_shown.json）：
// 1. 契约（proto/CONTRACT.md 通用错误码）写明「message 是给用户看的话」的码、且 Core 给了原话 → 原话；
// 2. 这个页面语境下有专门说法的码 → 那一句；3. 其余 → 调用方给的 fallback。Core 原文在别的码上从不上屏。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException

object ErrorText {
    /** 直接显示 Core 原话的码 */
    val RAW_SHOWN: Set<String> = setOf("backup_failed", "rolled_back", "text_too_long", "disk_full", "internal")

    /** 删除（消息、卡片、审批）语境下各码的说法；和 web cardMenu.deleteText 同一组码 */
    val DELETE: Map<String, Int> = mapOf(
        "not_found" to R.string.msg_not_found,
        "streaming" to R.string.msg_delete_streaming,
        "not_deletable" to R.string.msg_delete_not_allowed,
        "in_progress" to R.string.msg_delete_in_progress,
    )

    /** 规则 1：该显示 Core 原话时给原话，否则 null */
    fun raw(code: String?, raw: String?): String? = raw?.takeIf { code in RAW_SHOWN && it.isNotBlank() }

    fun raw(e: Throwable?): String? = (e as? RpcException)?.let { raw(it.code, it.raw) }

    /** 规则 2、3：按页面语境选一句（资源 ID 或已经是字符串的文案都行） */
    fun <T> pick(code: String?, fallback: T, page: Map<String, T> = emptyMap()): T = code?.let(page::get) ?: fallback
}
