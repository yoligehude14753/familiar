// 手机卡小画面每步那一帧传不传（docs/design/phone-speed.md「缩略图跟着步骤走」）：有端在看这张卡时（progress 回 frame=true）每步都传、并接着隔一会儿传；
// 没人看时按网络：不按流量计费（Wi-Fi）用 [unmetered]，按流量计费用 [metered]。取值 every_step（每步都传）/ key_steps（只在第一步、最后一步、等用户时传）/ none。
// 规则由 Core policy `[phone_frames]` 随 phone.task 的 `frames` 下发；没下发（旧 Core）或值认不出时用默认值。纯 Kotlin，单测直接驱动。
package dev.yoli.pam.hands

import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

data class FrameRule(val unmetered: String = EVERY_STEP, val metered: String = KEY_STEPS) {
    private fun mode(metered: Boolean) = if (metered) this.metered else unmetered

    /** 没人看时，做完第 [step] 步（0 = 只是一句状态，不算一步）传不传 */
    fun afterStep(step: Int, metered: Boolean): Boolean = when (mode(metered)) {
        EVERY_STEP -> step > 0
        KEY_STEPS -> step == 1
        else -> false
    }

    /** 没人看时，最后一步、停下等用户（问用户、交给用户、等审批）这几个时刻传不传 */
    fun keyMoment(metered: Boolean): Boolean = mode(metered) != NONE

    companion object {
        const val EVERY_STEP = "every_step"
        const val KEY_STEPS = "key_steps"
        const val NONE = "none"
        private val MODES = setOf(EVERY_STEP, KEY_STEPS, NONE)

        fun parse(o: JsonObject?): FrameRule {
            val d = FrameRule()
            if (o == null) return d
            return FrameRule(o.str("unmetered")?.takeIf { it in MODES } ?: d.unmetered, o.str("metered")?.takeIf { it in MODES } ?: d.metered)
        }
    }
}
