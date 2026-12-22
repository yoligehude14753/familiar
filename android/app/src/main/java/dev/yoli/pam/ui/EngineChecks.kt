// 引擎自检后五项（Core models.test 第 4–8 项，pam.engine_probe）：输出上限、上下文真实大小、闲置卸载、tool call 后超时取消、提前停止率。
// 都不是必过项；每项 Core 给 state（pass / fail / na / unknown）和一句人话 detail，端上照抄 detail。同 web lib/engineChecks.ts。
package dev.yoli.pam.ui

import dev.yoli.pam.R

object EngineChecks {
    val IDS = listOf("output_limit" to R.string.mdl_eng_output, "context" to R.string.mdl_eng_context,
        "idle_unload" to R.string.mdl_eng_idle, "cancel" to R.string.mdl_eng_cancel,
        "early_stop" to R.string.mdl_eng_early_stop)

    /** 行首标记：pass ✓ / fail !（提醒，不挡保存）/ na 不适用 / unknown 没测出；旧 Core 没 state 时按 ok 推 */
    fun state(state: String?, ok: Boolean?): String = state ?: if (ok == true) "pass" else "fail"

    fun mark(st: String): String = when (st) { "pass" -> "✓"; "na" -> "–"; "unknown" -> "?"; else -> "!" }
}
