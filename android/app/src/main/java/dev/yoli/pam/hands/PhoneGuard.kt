// 节点树引擎每个动作执行前的护栏（契约「手机无障碍服务」§7）：密码/验证码/实名证件银行卡框不代输交给用户；聊天 App 输入框里回车 = 对外发送；
// 点按的风险只来自模型报的 risk（M62，词表已删）：money / outbound / destructive → 交 Core 审批（phone.task.approve）；none → 放行；缺字段或取值不认识 → 一律审批。
// 系统的权限 / 安全确认框（小米关联启动「Familiar 想要打开 X」只有 拒绝 / 始终允许）和任何「始终允许」类按钮一律交给用户，不替点。
// 来电 / 通话界面（CallGuard.CALL_UI）上点按、滑动、输入都不做：接听挂断只由用户决定（T-169）。
// 密码管理器、验证器、银行类 App（被动观察的拒读名单 ObserveRules.credentialApp）里也不做，交给用户（T-350）。
// entersSend / secretField 来自 nanoMuse guard/TapWords.kt（GPL-3.0-or-later），经 android-hands 已搬到 node/hands/TapWords.kt，这里复用它（只看输入框属性）。纯 Kotlin。
package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.MikaAction
import dev.yoli.pam.hands.mika.ScreenSnapshot
import dev.yoli.pam.hands.mika.UiElement
import dev.yoli.pam.hands.mika.denormalize
import dev.yoli.pam.hands.observe.ObserveRules
import dev.yoli.pam.node.hands.RiskClass
import dev.yoli.pam.node.hands.TapWords

object PhoneGuard {
    sealed class Verdict {
        data object Ok : Verdict()
        data class Handoff(val reason: String) : Verdict()
        /** [unlabeled]：用 ref 点的那个元素在元素表里没有文字（只有类型和坐标），[label] 只有操作器一份说法，没有屏幕上的字对得上。 */
        /** [source]：要审批是谁判的（[RiskSource]）；回车发送这类动作自己没有 risk 字段，记 missing。[reason] 不再拼固定句子，只有回车发送这类没有按钮可写的才有。 */
        data class NeedsApproval(val risk: RiskClass, val label: String, val reason: String = "", val unlabeled: Boolean = false,
                                 val source: String = RiskSource.MISSING) : Verdict()
    }

    /** `phone.task.approve` 的 `risk_source` 取值（Core phone_use.RISK_SOURCES 同一套）。 */
    object RiskSource {
        /** 模型报了合法的 money / outbound / destructive */
        const val MODEL = "model"
        /** 模型没报 risk（或取值不认识）：一律审批 */
        const val MISSING = "missing"
    }

    /** 系统的权限 / 安全确认框所在的包（小米「Familiar 想要打开 X」、运行时权限框、安装确认）：框上的任何按钮都是系统授权，只能用户自己点。 */
    val SYSTEM_DIALOGS = setOf(
        "com.miui.securitycenter", "com.lbe.security.miui", "com.android.permissioncontroller", "com.google.android.permissioncontroller",
        "com.android.packageinstaller", "com.google.android.packageinstaller",
    )

    /** 建立永久规则的按钮：不管在哪个包里都不替用户点（产品硬边界，bugs-0.3.9.2 A6）。 */
    private val permanentAllow = Regex("始终允许|总是允许|一律允许|永久允许|仅在使用中允许|使用时允许|always allow|allow all the time|while using the app", RegexOption.IGNORE_CASE)

    fun check(a: MikaAction, s: ScreenSnapshot): Verdict {
        if (CallGuard.callScreen(s.packageName) && touches(a)) return Verdict.Handoff(CallGuard.UNTOUCHABLE)
        if (ObserveRules.credentialApp(s.packageName) && touches(a)) return Verdict.Handoff(ObserveRules.CREDENTIAL_NOTE)
        systemConfirm(a, s)?.let { return it }
        return when (a) {
            is MikaAction.Type -> typing(field(a.ref, s), a.enter, s)
            is MikaAction.Enter -> typing(field(null, s), enter = true, s, typingText = false)
            else -> Verdict.Ok
        }
    }

    /** 节点树引擎的护栏：tap 上的 risk 取自动作本身。 */
    fun checkMika(a: MikaAction, s: ScreenSnapshot): Verdict = checkWithRisk(a, s, (a as? MikaAction.Tap)?.risk)

    /**
     * 两种引擎共用的护栏：[check]（系统框、通话、密码、回车发送）之后，点按的风险只看模型报的 [risk]（节点树引擎取自动作，截图引擎取 Core 回的）。
     * money / outbound / destructive → 送审；none → 放行；没报或取值不认识 → 送审（按发送类，没有任何豁免，也不看按钮上写的字）。
     */
    fun checkWithRisk(a: MikaAction, s: ScreenSnapshot, risk: String?): Verdict {
        val v = check(a, s)
        if (a !is MikaAction.Tap || v is Verdict.Handoff) return v
        val shown = a.label.trim().ifBlank { onScreenName(a, s)?.trim().orEmpty() }.take(40).ifBlank { "这个按钮" }
        val unlabeled = (a.ref?.let { s.element(it) })?.let { it.name.isBlank() } == true
        return when (val m = modelRisk(risk)) {
            ModelRisk.Missing -> Verdict.NeedsApproval(RiskClass.OUTBOUND, shown, unlabeled = unlabeled, source = RiskSource.MISSING)
            ModelRisk.None -> v
            is ModelRisk.Reported -> Verdict.NeedsApproval(m.risk, shown, unlabeled = unlabeled, source = RiskSource.MODEL)
        }
    }

    private sealed class ModelRisk {
        data object None : ModelRisk()
        data object Missing : ModelRisk()
        data class Reported(val risk: RiskClass) : ModelRisk()
    }

    private fun modelRisk(raw: String?): ModelRisk = when (raw) {
        "none" -> ModelRisk.None
        else -> RiskClass.entries.firstOrNull { it.wire == raw }?.let { ModelRisk.Reported(it) } ?: ModelRisk.Missing
    }

    /** 这一下点的元素在屏幕上自己的字（ref 或坐标命中的可点元素）；点不到元素或元素没字为 null */
    fun targetName(a: MikaAction.Tap, s: ScreenSnapshot): String? = onScreenName(a, s)?.trim()?.takeIf { it.isNotEmpty() }

    private fun onScreenName(a: MikaAction.Tap, s: ScreenSnapshot): String? = (a.ref?.let { s.element(it) } ?: at(a.x, a.y, s))?.takeUnless { it.editable }?.name

    /** 在系统确认框上点 / 输入 / 滑，或点任何「始终允许」类按钮：交给用户。返回、回桌面、等待照常（不建立任何授权）。 */
    private fun touches(a: MikaAction) =
        a is MikaAction.Tap || a is MikaAction.Type || a is MikaAction.Enter || a is MikaAction.Swipe || a is MikaAction.Scroll || a is MikaAction.Clear

    private fun systemConfirm(a: MikaAction, s: ScreenSnapshot): Verdict? {
        if (!touches(a)) return null
        val target = (a as? MikaAction.Tap)?.let { t -> listOfNotNull(t.label, (t.ref?.let { s.element(it) } ?: at(t.x, t.y, s))?.name).joinToString(" ") }.orEmpty()
        if (s.packageName !in SYSTEM_DIALOGS && !permanentAllow.containsMatchIn(target)) return null
        val shown = s.elements.map { it.name.trim() }.filter { it.isNotEmpty() }.distinct().joinToString(" ").take(60)
        return Verdict.Handoff("手机上弹出了系统确认" + (if (shown.isNotEmpty()) "（$shown）" else "") +
            "。这是系统授权，Familiar 不替你点；请你在手机上自己选，选好告诉我，我接着做。")
    }

    /** 审批卡上给用户看的屏幕要点：输入框里已经写好的内容（评价正文、消息）在前，再补几行屏幕上的文字（商品名、店名）；最多 [max] 字。 */
    fun detail(s: ScreenSnapshot, max: Int = 300): String {
        val typed = s.elements.filter { it.editable && !it.hint && !it.secret && it.name.isNotBlank() }.map { it.name.trim() }
        val text = s.elements.filter { !it.editable && !it.clickable && it.name.trim().length >= 2 }.map { it.name.trim() }
        return join(typed + text, max)
    }

    /** 付款前的审批卡要的整页文字：金额、件数、店名、收货地址常在可点的行里（购物车行、地址条），所以可点的也要；按屏幕从上到下、从左到右排，
     *  Core（pay_facts）从这里读金额、数量、店铺、收货信息（bugs-0.3.9.3 A13）。单个「¥」这类一字的也留着：价格常被拆成「¥」「15.5」两个节点 */
    fun checkoutDetail(s: ScreenSnapshot, max: Int = 1000): String {
        val grouped = mutableListOf<MutableList<UiElement>>()
        for (e in s.elements.filter { !it.secret && !it.hint && it.name.isNotBlank() }.sortedBy { it.centerY }) {
            val last = grouped.lastOrNull()
            if (last != null && e.centerY - last.first().centerY < ROW_PX) last.add(e) else grouped.add(mutableListOf(e))
        }
        val rows = grouped
            .map { row -> row.sortedBy { it.centerX }.map { it.name.trim().replace(Regex("\\s+"), " ") }.distinct().joinToString(" ") }
        val all = rows.filterIndexed { i, r -> i == 0 || r != rows[i - 1] }
        if (all.sumOf { it.length + 1 } <= max) return join(all, max, distinct = false)
        val tail = bottomRows(all, TAIL_CHARS)
        return join(all.dropLast(tail.size), max - TAIL_CHARS, distinct = false).let { head -> if (tail.isEmpty()) head else head + "\n" + tail.joinToString("\n") }
    }

    /** 付款按钮和实付金额在屏幕底栏（美团酒店「¥322 已优惠¥27 极速支付」），整页超长时从上往下取会把它截掉：底部几行单独留一份 */
    private const val TAIL_CHARS = 300

    private fun bottomRows(rows: List<String>, budget: Int): List<String> {
        var used = 0
        val out = ArrayDeque<String>()
        for (r in rows.asReversed()) {
            if (used + r.length + 1 > budget) break
            out.addFirst(r)
            used += r.length + 1
        }
        return out.toList()
    }

    /** 同一行的判定：中心点纵向差不到这么多像素算一行（价格「¥」「15」「.5」常拆成几个节点） */
    private const val ROW_PX = 24

    private fun join(lines: List<String>, max: Int, distinct: Boolean = true): String {
        val out = StringBuilder()
        for (line in if (distinct) lines.distinct() else lines) {
            if (out.length + line.length + 1 > max) break
            if (out.isNotEmpty()) out.append('\n')
            out.append(line)
        }
        return out.toString()
    }

    private fun field(ref: String?, s: ScreenSnapshot): UiElement? =
        ref?.let { s.element(it) } ?: s.elements.firstOrNull { it.editable && it.focused }

    private fun hintOf(e: UiElement?): String = listOfNotNull(e?.placeholder, e?.name, e?.resourceId).joinToString(" ")

    private fun typing(f: UiElement?, enter: Boolean, s: ScreenSnapshot, typingText: Boolean = true): Verdict {
        if (typingText && f != null && (f.secret || TapWords.looksSecret(hintOf(f))))
            return Verdict.Handoff("「${f.placeholder ?: f.name.ifBlank { "这个输入框" }}」要输密码或验证码，请你自己输入，输完点继续")
        if (typingText && f != null && TapWords.looksIdentity(hintOf(f)))
            return Verdict.Handoff("「${f.placeholder ?: f.name.ifBlank { "这个输入框" }}」要填实名、证件号或银行卡号，请你自己填，填完点继续")
        if (enter && TapWords.entersSend(s.packageName, hintOf(f).ifBlank { null }))
            return Verdict.NeedsApproval(RiskClass.OUTBOUND, "回车发送", "在输入框里按回车会把消息发出去")
        return Verdict.Ok
    }

    /** 坐标点按落在哪个元素上：包含该点的最小可点元素。 */
    fun at(x: Int?, y: Int?, s: ScreenSnapshot): UiElement? {
        if (x == null || y == null) return null
        val px = denormalize(x, s.width)
        val py = denormalize(y, s.height)
        return s.elements.filter { e ->
            val l = denormalize(e.bounds[0], s.width); val t = denormalize(e.bounds[1], s.height)
            val r = denormalize(e.bounds[2], s.width); val b = denormalize(e.bounds[3], s.height)
            px in l..r && py in t..b && e.name.isNotBlank()
        }.minByOrNull { (it.bounds[2] - it.bounds[0]) * (it.bounds[3] - it.bounds[1]) }
    }
}

/**
 * 原地打转：最近 [window] 步里，同一屏（界面指纹）上同一个动作做到第 [noteAt] 次提醒模型换做法，第 [stopAt] 次停。
 * 也认几屏之间来回（0.3.9.3 真机：待收货页「滚动 ↓」→ 点进 → 回到同一屏再滚，30 步走满）：不要求连续，只数窗口里出现了几次。
 * 结构与阈值照 nanoMuse hands/HandsLoopWatch.kt（GPL-3.0-or-later，android-hands 已搬为 node/hands/HandsLoopWatch.kt）；
 * 那份按截图网格指纹与像素动作比，这里按节点树指纹与动作的 describe() 比。
 * 另数「不管指纹、连着做同一个动作」（11-11 美团：同一个坐标「订单」连点 12 次，轮播图让每次指纹都变，上面那条拦不住，白走 3 分钟）：
 * 按坐标点第 [tapNoteAt] 次提醒、第 [tapStopAt] 次停；按元素点只提醒（加数量这类本来就要连点）；同向滚动第 [scrollNoteAt] 次提醒。
 */
class MikaLoopWatch(private val noteAt: Int = 3, private val stopAt: Int = 6, private val window: Int = 12,
                    private val tapNoteAt: Int = 3, private val tapStopAt: Int = 5, private val scrollNoteAt: Int = 6) {
    enum class Verdict { FINE, NOTE, STOP }

    private val recent = ArrayDeque<Pair<Long, String>>()
    private var last: String? = null
    private var run = 0
    var streak = 0
        private set
    /** NOTE 时给模型的那句话 */
    var note = NOTE
        private set

    fun step(screenHash: Long, action: MikaAction): Verdict {
        if (action.terminal || action is MikaAction.Wait) { streak = 0; run = 0; last = null; recent.clear(); return Verdict.FINE }
        val desc = action.describe()
        val key = screenHash to desc
        recent.addLast(key)
        while (recent.size > window) recent.removeFirst()
        val same = recent.count { it == key }
        run = if (desc == last) run + 1 else 1
        last = desc
        val byXy = action is MikaAction.Tap && action.ref == null
        // 按元素点又没写 label 的：换了屏 ref 就可能是另一个元素，不算同一件事
        val samePlace = action is MikaAction.Tap && (byXy || action.label.isNotBlank())
        streak = maxOf(same, if (samePlace || action is MikaAction.Scroll) run else 1)
        return when {
            same >= stopAt || (byXy && run >= tapStopAt) -> Verdict.STOP
            same >= noteAt -> Verdict.NOTE.also { note = NOTE }
            samePlace && run >= tapNoteAt -> Verdict.NOTE.also { note = repeatNote(run, desc) }
            action is MikaAction.Scroll && run >= scrollNoteAt -> Verdict.NOTE.also { note = scrollNote(run) }
            else -> Verdict.FINE
        }
    }

    companion object {
        const val NOTE = "你已经在同一屏上把同一个动作做了三次（连着做，或者在几屏之间来回）。不要再重复：要办的事已经做成、要的内容已经在屏幕上就 done 交回来（没看到的信息写一句没看到）；" +
            "否则换一个元素、返回，或者用 infeasible 结束并说明看到了什么。"
        fun repeatNote(n: Int, desc: String) = "你已经连着 $n 次「$desc」。界面虽然有变化，但看上去没有走到想去的地方：本来就要连点（比如加数量）就继续；" +
            "否则这样点没用，换一个元素、返回，或者用 done / infeasible 结束并说明看到了什么。"
        fun scrollNote(n: Int) = "你已经连着往同一个方向滚了 $n 屏。要找的东西在已经看过的屏上就直接用；还没出现就换个入口（搜索、筛选、换个标签），不要一直滚。"
    }
}
