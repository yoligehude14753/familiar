// 模型编辑页的「思考模式」「识图」两个开关（design-trace.md，同 web lib/modelPrefs.ts）：models.list 每行的 thinking / vision → 开关画成什么样；
// 改动走 models.prefs.set{id, thinking?, vision?}（vision:null = 回到自动判断），字段见 proto/CONTRACT.md models.prefs.set
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.obj
import kotlinx.serialization.json.JsonObject

/** sub = 说明文字的资源 id；manual = 识图手动定过（给「改回自动判断」） */
data class PrefSwitch(val checked: Boolean, val enabled: Boolean, val sub: Int, val manual: Boolean = false)

object ModelPrefs {
    /** 思考模式：认不出怎么开关的灰着写「这个模型不支持」；一直在想、关不掉的灰着打开；旧 Core 不带为 null（不画） */
    fun thinking(src: JsonObject): PrefSwitch? {
        val p = src.obj("thinking") ?: return null
        if (p.bool("available") == true) return PrefSwitch(p.bool("on") == true, true, R.string.mdl_think_sub)
        if (p.bool("always") == true) return PrefSwitch(true, false, R.string.mdl_think_always)
        return PrefSwitch(false, false, R.string.mdl_think_none)
    }

    /** 识图：生效的值为准，不知道（null）时照常送图、画成开着 */
    fun vision(src: JsonObject): PrefSwitch? {
        val p = src.obj("vision") ?: return null
        return PrefSwitch(p.bool("on") != false, true, R.string.mdl_vision_sub, manual = p.bool("manual") != null)
    }
}
