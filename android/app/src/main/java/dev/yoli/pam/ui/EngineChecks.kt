// 模型检查只展示结构化结果。诊断原文可能包含主机路径、请求参数或其他语言的报错。
// 由 ModelsScreen 和 ShareScreens 调用。
// 文案来自 strings_models.xml 和 strings_share.xml。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.dbl
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject

object EngineChecks {
    val IDS = listOf("output_limit" to R.string.mdl_eng_output, "context" to R.string.mdl_eng_context,
        "idle_unload" to R.string.mdl_eng_idle, "cancel" to R.string.mdl_eng_cancel,
        "early_stop" to R.string.mdl_eng_early_stop)

    /** 行首标记：pass ✓ / fail !（提醒，不挡保存）/ na 不适用 / unknown 没测出；旧 Core 没 state 时按 ok 推 */
    fun state(state: String?, ok: Boolean?): String = state ?: if (ok == true) "pass" else "fail"

    fun mark(st: String): String = when (st) { "pass" -> "✓"; "na" -> "–"; "unknown" -> "?"; else -> "!" }

    fun errorRes(kind: String?): Int = when (kind) {
        "auth", "credential_missing", "credential_unreadable" -> R.string.mdl_test_key
        "quota" -> R.string.mdl_cool_quota
        "rate" -> R.string.mdl_test_rate
        "forbidden", "region" -> R.string.mdl_cool_forbidden
        "tools_unsupported" -> R.string.mdl_test_tools
        "empty_reply", "unsupported" -> R.string.mdl_test_empty
        "address", "model", "bad_request", "config" -> R.string.mdl_test_address
        "connect", "network", "proxy", "timeout", "connect_foreign", "connect_proxied" -> R.string.mdl_test_connect
        "context", "too_long" -> R.string.mdl_test_long
        "share_daily" -> R.string.shr_st_daily
        "share_total" -> R.string.shr_st_total
        "share_short" -> R.string.shr_st_quota_short
        "share_offline" -> R.string.shr_st_offline
        "share_busy", "share_owner_busy" -> R.string.shr_st_owner_limit
        "share_kicked" -> R.string.shr_st_kicked
        "share_expired" -> R.string.shr_st_expired
        "share_revoked" -> R.string.shr_st_revoked
        "share_invalid" -> R.string.shr_st_invalid
        "share_relay_down" -> R.string.shr_st_relay_down
        else -> R.string.mdl_test_failed
    }

    fun summary(ck: JsonObject): String? {
        val status = state(ck.str("state"), ck.bool("ok"))
        if (status == "na") return null
        return when (ck.str("id")) {
            "context" -> {
                val probed = ck.long("probed_tokens")?.takeIf { it > 0 }
                val reported = ck.long("engine_ctx")?.takeIf { it > 0 }
                val need = ck.long("need_tokens")?.takeIf { it > 0 }
                listOfNotNull(
                    when {
                        probed != null -> tr(R.string.mdl_ctx_read_fmt, probed)
                        status == "pass" && ck.str("answered_by") == "engine" && need != null -> tr(R.string.mdl_ctx_approx_fmt, need)
                        reported != null -> tr(R.string.mdl_ctx_limit_fmt, reported)
                        else -> null
                    },
                    when {
                        status == "fail" && need != null -> tr(R.string.mdl_ctx_short_fmt, need)
                        status == "fail" -> tr(R.string.mdl_test_long)
                        status == "unknown" && reported == null -> tr(R.string.mdl_ctx_missing)
                        else -> null
                    },
                ).joinToString(" · ").ifEmpty { null }
            }
            "output_limit" -> {
                val cap = ck.long("cap")
                val count = ck.long("tokens")
                when {
                    cap != null && count != null -> tr(R.string.mdl_output_count_fmt, count, cap)
                    status == "fail" -> tr(R.string.mdl_output_failed)
                    else -> null
                }
            }
            "idle_unload" -> when {
                status == "fail" -> tr(R.string.mdl_idle_failed)
                else -> (ck.long("cold_ms") ?: ck.long("first_ms"))?.let { tr(R.string.mdl_first_ms_fmt, it) }
            }
            "cancel" -> when (status) {
                "pass" -> tr(R.string.mdl_cancel_ok)
                "fail" -> tr(R.string.mdl_cancel_failed)
                else -> null
            }
            "early_stop" -> {
                val cut = ck.long("cut")
                val done = ck.long("complete")
                if (cut != null && done != null && cut + done > 0)
                    tr(R.string.mdl_cut_fmt, cut, cut + done)
                else ck.dbl("rate")?.let { tr(R.string.mdl_rate_fmt, it * 100) }
            }
            else -> null
        }
    }
}
