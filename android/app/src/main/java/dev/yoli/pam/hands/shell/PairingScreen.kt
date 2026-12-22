// 出处：Mika core/src/main/kotlin/com/wangzan101/mika/core/shell/PairingScreen.kt（Apache-2.0，Copyright 2026 wangzan101，commit 7172c91；见 third_party/mika/）。改动：包名换成 Familiar 的；去掉依赖助手状态机的 attempt（判断挪到 PairingFlow）。
package dev.yoli.pam.hands.shell

/** 从系统配对窗口上读到的配对码和端口;没读到或有歧义时为 null。 */
data class PairingScreenReading(val code: String?, val port: Int?)

/**
 * 从一个窗口的全部文字里认出配对码和「IP:端口」。只看文字的样子,不靠控件 id、界面语言或某种布局:
 * 配对码是整段文字恰好 6 位数字(中间可以有空格);端口取「IPv4:端口」或「[IPv6]:端口」里冒号后的数字。
 * 同一窗口里出现两个不同的码或端口就当没读到,宁可退回让用户手动填。
 */
object PairingScreen {
    private val CODE = Regex("""\d{6}""")
    private val IPV4_PORT = Regex("""(?<![\w.:])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3}):(\d{1,5})(?![\w.:])""")
    private val IPV6_PORT = Regex("""\[[0-9A-Fa-f]*:[0-9A-Fa-f:.]*(?:%[\w.]+)?]:(\d{1,5})(?![\w.:])""")

    fun read(texts: List<String>): PairingScreenReading {
        val codes = texts.mapNotNull { t -> t.filterNot { it.isWhitespace() }.takeIf { CODE.matches(it) } }.toSet()
        val ports = texts.flatMap(::ports).toSet()
        return PairingScreenReading(codes.singleOrNull(), ports.singleOrNull())
    }

    private fun ports(text: String): List<Int> {
        val v4 = IPV4_PORT.findAll(text)
            .filter { m -> (1..4).all { m.groupValues[it].toInt() <= 255 } }
            .map { it.groupValues[5] }
        val v6 = IPV6_PORT.findAll(text).map { it.groupValues[1] }
        return (v4 + v6).mapNotNull { p -> p.toIntOrNull()?.takeIf { it in 1..65535 } }.toList()
    }
}

/**
 * 用户点了「去配对」之后，Familiar 用无障碍替他在系统设置里走到配对窗口（Familiar 自己加的，Mika 要用户自己点）：
 * 开发者选项列表 → 点「无线调试」那一行进去 → 点「使用配对码配对设备」→ 配对窗口出来后由 [PairingScreen] 读码。
 * 系统问「允许在此网络上进行无线调试吗」时先勾「始终允许」再点「允许」（用户点去配对就是同意了这一步）。
 * 只认这几句系统原文（中英），认不出就什么都不点，退回让用户自己点。纯逻辑：给一个窗口的全部文字，回该点哪一句。
 */
object PairingNav {
    val PAIR_WITH_CODE = setOf("使用配对码配对设备", "Pair device with pairing code")
    val WIRELESS_ROW = setOf("无线调试", "Wireless debugging")
    val ALWAYS_ALLOW = setOf("始终允许在此网络上使用", "始终允许使用此网络", "Always allow on this network")
    val ALLOW = setOf("允许", "Allow")
    private val ALLOW_QUESTION = listOf("此网络上进行无线调试", "wireless debugging on this network")

    sealed interface Step {
        /** 点这句文字（找它自己或最近的可点上层）；[check] = 这是复选框，只在没勾上时点 */
        data class Tap(val text: String, val check: Boolean = false) : Step
        data object Nothing : Step
    }

    /** Android's authorization dialog is for the user, even during an active pairing flow. */
    fun navigationOnly(texts: List<String>): Step {
        if (texts.any { text -> ALLOW_QUESTION.any { text.contains(it, ignoreCase = true) } }) return Step.Nothing
        return next(texts)
    }

    /** [texts] 是同一个窗口里的全部文字；[checked] 是窗口里已勾上的复选框文字 */
    fun next(texts: List<String>, checked: Set<String> = emptySet()): Step {
        val t = texts.map { it.trim() }
        if (PairingScreen.read(texts).code != null) return Step.Nothing
        if (t.any { s -> ALLOW_QUESTION.any { s.contains(it, ignoreCase = true) } }) {
            t.firstOrNull { it in ALWAYS_ALLOW && it !in checked }?.let { return Step.Tap(it, check = true) }
            t.firstOrNull { it in ALLOW }?.let { return Step.Tap(it) }
            return Step.Nothing
        }
        t.firstOrNull { it in PAIR_WITH_CODE }?.let { return Step.Tap(it) }
        t.firstOrNull { it in WIRELESS_ROW }?.let { return Step.Tap(it) }
        return Step.Nothing
    }
}
