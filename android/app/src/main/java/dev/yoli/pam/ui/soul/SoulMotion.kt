// mili 的动作、播放序列和代表帧。图集只从打包的动作及造型里选。
// frames 里的值是帧号，往返播放也用帧号索引 msByFrame。
// 与 web/src/components/soul/motion.ts 同步。
package dev.yoli.pam.ui.soul

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.intOrNull

enum class Tier { Full, Lite, Static }

internal data class SoulMotion(val action: String, val frames: List<Int>, val msByFrame: List<Int>, val still: Int) {
    fun delayAt(cursor: Int) = msByFrame[frames[cursor]].toLong()
    fun sheet(outfit: String) = "mili/${outfit.takeIf { it in MILI_OUTFITS } ?: "00-white"}/$action.webp"
    fun animates(tier: Tier) = tier == Tier.Full || (tier == Tier.Lite && action != IDLE)

    companion object {
        private const val IDLE = "00-idle"

        fun tapGesture(mood: String, loop: String?) = when {
            loop == "sleep" || mood == "sleepy" -> "startle"
            mood in listOf("working", "thinking", "concerned", "sad") -> "glance"
            else -> "bounce"
        }

        private fun SoulPolicy.ints(path: String, range: IntRange): List<Int>? {
            val values = at(path) as? JsonArray ?: return null
            return values.map {
                (it as? JsonPrimitive)?.takeUnless { v -> v.isString }?.intOrNull?.takeIf { n -> n in range } ?: return null
            }
        }

        private fun SoulPolicy.clip(action: String, still: Int): SoulMotion? {
            val key = "mili.states.$action"
            val frames = ints("$key.frames", 0..4)?.takeIf { it.isNotEmpty() } ?: return null
            val ms = ints("$key.msByFrame", 1..59999)?.takeIf { it.size == 5 } ?: return null
            return SoulMotion(action, frames, ms, still)
        }

        fun resolve(
            policy: SoulPolicy, bundled: SoulPolicy, mood: String,
            face: String? = null, cue: String? = null, gesture: String? = null, loop: String? = null, offline: Boolean = false,
        ): SoulMotion {
            fun mapped(kind: String, key: String?) = key?.let { policy.s("mili.$kind.$it", "").ifEmpty { null } }
            val name = if (offline) IDLE else mapped("moods", face) ?: mapped("cues", cue)
                ?: mapped("gestures", gesture) ?: mapped("gestures", loop) ?: mapped("moods", mood)
            val action = name?.takeIf { it in bundled.obj("mili.states") } ?: IDLE
            fun still(p: SoulPolicy) = (p.at("mili.stills.$action") as? JsonPrimitive)
                ?.takeUnless { it.isString }?.intOrNull?.takeIf { it in 0..4 }
            val frame = still(policy) ?: still(bundled) ?: 0
            return policy.clip(action, frame) ?: bundled.clip(action, frame)
                ?: SoulMotion(IDLE, listOf(0), listOf(1000), 0)
        }
    }
}
