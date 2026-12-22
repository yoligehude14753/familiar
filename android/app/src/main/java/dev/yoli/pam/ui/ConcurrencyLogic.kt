// 设置 › 模型「同时能处理几个请求」（pam-muse-ref CONCURRENCY.md，同 web lib/concurrency.ts）：models.list 自己后端那几行的 concurrency
// 和顶层 concurrency{main, background, friends, fixed, editable} → 这一组画成什么字。改动走 models.prefs.set{id, concurrency | background | friends: 1–16 | null}
// （后两项写进运行时覆盖 runs.toml，null = 改回跟着上面），字段见 proto/CONTRACT.md
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

/** value = 他设的（null 没设）；auto = 引擎自报的；set = 现在按的数；now = 门里实际在用几个；why = 降下来的原因（error / slow） */
data class Conc(val value: Int?, val auto: Int?, val set: Int, val now: Int, val why: String?, val min: Int = 1, val max: Int = 16)

/** 跟着变的两件事：background 后台同时几件；friends 分给朋友几个（0 不分，null 不限）；fixed 单独定的、不跟着变；editable 能在这里改（旧 Core 不带时只显示） */
data class ConcDerived(val main: String?, val background: Int, val friends: Int?, val bgFixed: Boolean, val friendsFixed: Boolean,
                       val bgEditable: Boolean = false, val friendsEditable: Boolean = false, val min: Int = 1, val max: Int = 16)

/** 界面上的一行：key = models.prefs.set 的参数名；n = 现在的数（不分 / 不限为 null，按钮上显示 value 那几个字） */
data class ConcDerivedRow(val key: String, val label: Int, val value: ConcLine, val sub: ConcLine, val n: Int?, val fixed: Boolean, val editable: Boolean)

/** 一句字：资源 id + 要填进去的数（没有数为 null） */
data class ConcLine(val res: Int, val arg: Int? = null)

object ConcurrencyLogic {
    fun parse(src: JsonObject): Conc? {
        val c = src.obj("concurrency") ?: return null
        val set = c.long("set")?.toInt() ?: return null
        return Conc(c.long("value")?.toInt(), c.long("auto")?.toInt(), set, c.long("now")?.toInt() ?: set, c.str("why"),
            c.long("min")?.toInt() ?: 1, c.long("max")?.toInt() ?: 16)
    }

    fun derived(view: JsonObject?): ConcDerived? {
        val c = view?.obj("concurrency") ?: return null
        val fixed = c.obj("fixed")
        val ed = c.obj("editable")
        return ConcDerived(c.str("main"), c.long("background")?.toInt() ?: return null, c.long("friends")?.toInt(),
            fixed?.bool("background") == true, fixed?.bool("friends") == true,
            ed?.bool("background") == true, ed?.bool("friends") == true, c.long("min")?.toInt() ?: 1, c.long("max")?.toInt() ?: 16)
    }

    fun rows(d: ConcDerived): List<ConcDerivedRow> = listOf(
        ConcDerivedRow("background", R.string.conc_bg_label, backgroundValue(d), backgroundSub(d), d.background, d.bgFixed, d.bgEditable),
        ConcDerivedRow("friends", R.string.conc_friends_label, friendsValue(d), friendsSub(d), d.friends?.takeIf { it > 0 }, d.friendsFixed, d.friendsEditable),
    )

    fun derivedOptions(d: ConcDerived, n: Int?): List<Int> = (d.min..maxOf(d.max, n ?: 0)).toList()

    fun options(c: Conc): List<Int> = (c.min..maxOf(c.max, c.set)).toList()

    /** 没改过时说现在按的是哪个数；改过不说 */
    fun defaultLine(c: Conc): ConcLine? = when {
        c.value != null -> null
        c.auto != null -> ConcLine(R.string.conc_default_auto_fmt, c.set)
        else -> ConcLine(R.string.conc_default_fmt, c.set)
    }

    /** 降下来时那一行下面的一句（原文那一页）；回到设定的数不说 */
    fun downLine(c: Conc): ConcLine? = when {
        c.why == null || c.now >= c.set -> null
        c.why == "slow" -> ConcLine(R.string.conc_down_slow_fmt, c.now)
        else -> ConcLine(R.string.conc_down_error_fmt, c.now)
    }

    fun backgroundValue(d: ConcDerived) = ConcLine(R.string.conc_bg_value_fmt, d.background)
    fun backgroundSub(d: ConcDerived) = ConcLine(if (d.bgFixed) R.string.conc_fixed else R.string.conc_bg_sub)

    fun friendsValue(d: ConcDerived): ConcLine = when (d.friends) {
        0 -> ConcLine(R.string.conc_friends_none)
        null -> ConcLine(R.string.conc_friends_unlimited)
        else -> ConcLine(R.string.conc_friends_value_fmt, d.friends)
    }

    fun friendsSub(d: ConcDerived) = ConcLine(if (d.friendsFixed) R.string.conc_fixed else R.string.conc_friends_sub)
}
