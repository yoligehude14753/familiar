// 「装到我的服务器」进度的纯逻辑（无 Android 依赖，单测 OwnMachineInstallTest）：同 macOS InstallProgressParser.swift / InstallProgressView.swift。
// 协议行（install_core.sh --help「进度」，ASCII，在 stdout 上；编排层把 stdout / stderr 都喂进来）：
//   STEP:start:<id>  STEP:done:<id>  STEP:fail:<id>:<说明>  DETECT_RESULT:<base64-JSON>；其他行是普通日志。
// 脚本执行顺序 preflight → download → install → detect → register → start；id → 页面 6 步的下标：
//   preflight 1 / download 2 / install、detect 3 / register、start 4；第 0 步「连接服务器」由编排层在 ssh 连上后推 done，
//   第 5 步「检测模型引擎」由编排层在 start done、DETECT_RESULT 到了、中继配对好之后推。
// 合并步骤的中间 id（install、register）done 不产生事件：步骤 3 等 detect done、步骤 4 等 start done。
package dev.yoli.pam.ownmachine

import dev.yoli.pam.R
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlin.math.exp

sealed interface StepState {
    data object Running : StepState
    data object Done : StepState
    data class Error(val message: String) : StepState
}

sealed interface InstallEvent {
    data class Step(val index: Int, val state: StepState) : InstallEvent
    /** DETECT_RESULT 解出来的 JSON 原文（已校验是对象） */
    data class Detect(val json: String) : InstallEvent
    data class Log(val line: String) : InstallEvent
}

class InstallProgressParser {
    fun feed(line: String): List<InstallEvent> {
        val t = line.trim(' ', '\t', '\r')
        return when {
            t.startsWith("STEP:") -> step(t)
            t.startsWith("DETECT_RESULT:") -> detect(t)
            else -> listOf(InstallEvent.Log(t))
        }
    }

    private fun step(line: String): List<InstallEvent> {
        val parts = line.removePrefix("STEP:").split(":", limit = 3)
        if (parts.size < 2) return listOf(InstallEvent.Log(line))
        val idx = STEP_INDEX[parts[1]] ?: return listOf(InstallEvent.Log(line))
        return when (parts[0]) {
            "start" -> listOf(InstallEvent.Step(idx, StepState.Running))
            "done" -> if (parts[1] in SILENT_DONE) emptyList() else listOf(InstallEvent.Step(idx, StepState.Done))
            "fail" -> listOf(InstallEvent.Step(idx, StepState.Error(parts.getOrNull(2)?.trim().orEmpty())))
            else -> listOf(InstallEvent.Log(line))
        }
    }

    private fun detect(line: String): List<InstallEvent> {
        val bytes = runCatching { java.util.Base64.getDecoder().decode(line.removePrefix("DETECT_RESULT:").trim()) }.getOrNull()
            ?: return listOf(InstallEvent.Log(line))
        val text = String(bytes, Charsets.UTF_8)
        if (runCatching { Json.parseToJsonElement(text) as JsonObject }.isFailure) return listOf(InstallEvent.Log(line))
        return listOf(InstallEvent.Detect(text))
    }

    companion object {
        private val STEP_INDEX = mapOf("preflight" to 1, "download" to 2, "install" to 3, "detect" to 3, "register" to 4, "start" to 4)
        private val SILENT_DONE = setOf("install", "register")

        /** `STEP:fail:<id>:<说明>` → 说明；不是失败行或没说明返回 null */
        fun stepFailure(line: String): String? {
            if (!line.startsWith("STEP:fail:")) return null
            val rest = line.removePrefix("STEP:fail:")
            val i = rest.indexOf(':').takeIf { it >= 0 } ?: return null
            return rest.substring(i + 1).trim().ifEmpty { null }
        }
    }
}

/** 页面上固定的 6 步：名字、预计用时（同 web AddServer STEP_LABEL、Mac InstallProgressView.estimates）、错误码文案、假进度 */
object InstallSteps {
    const val COUNT = 6
    val LABELS = listOf(R.string.oms_step_0, R.string.oms_step_1, R.string.oms_step_2, R.string.oms_step_3, R.string.oms_step_4, R.string.oms_step_5)
    val ESTIMATES = listOf(R.string.oms_est_0, R.string.oms_est_1, R.string.oms_est_2, R.string.oms_est_3, R.string.oms_est_4, R.string.oms_est_5)

    /** 按错误码给短说明（同 Mac InstallProgressView.errorText）；不认识的码返回 null，页面显示原始说明（脚本给的中文原因） */
    fun errorTextRes(code: String?): Int? = when (code) {
        "hostUnreachable" -> R.string.oms_err_unreachable
        "authFailed" -> R.string.oms_err_auth
        "hostFingerprintMismatch" -> R.string.oms_err_fingerprint
        "permissionDenied" -> R.string.oms_err_sudo
        "pairingExpired" -> R.string.oms_err_pairing
        "claimFailed" -> R.string.oms_err_claim
        else -> null
    }

    /** 假进度（0…1）：前 0.6 s smoothstep 到 0.3，之后指数趋近 0.9（时间常数 8 s），永不超过 0.9；done 时为 1（同 Mac fakeProgress） */
    fun fakeProgress(elapsedS: Double, done: Boolean): Double {
        if (done) return 1.0
        val t = elapsedS.coerceAtLeast(0.0)
        if (t <= 0.6) { val x = t / 0.6; return 0.3 * x * x * (3 - 2 * x) }
        return minOf(0.9, 0.9 - 0.6 * exp(-(t - 0.6) / 8))
    }
}
