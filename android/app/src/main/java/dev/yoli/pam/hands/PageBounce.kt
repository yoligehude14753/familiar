package dev.yoli.pam.hands

import dev.yoli.pam.hands.mika.MikaAction

/**
 * 几页之间来回转圈：最近的动作是同一圈（2–[MAX_CYCLE] 步，里面有返回 / 回首页 / 重新打开）连着重复。
 * 没有返回的圈（只有点按）转满第三圈才算（11-16 真机：确认订单页「选择收货地址」弹窗，× / 去选择 来回 6 圈）。
 * 转了第二圈起，每一步都把「来回了几圈、每圈做了什么」放进 [note]，由调用方写进操作器下一步的输入，怎么办它自己定（HARD-RULES T-06）；
 * 圈数超过 [max] 才由程序停下交回——那只是保险，不是替它拿主意的门槛。
 * 多半是任务里的几个目标互相冲突（11-12 真机：「停在确认页」和「去订单页看一眼」，预订 → 返回 → 预订……来回 170 秒）。
 * 和 [MikaLoopWatch] 不同：那个看同一屏上同一个动作；这里每一屏都在变，看的是动作序列在转圈。等待不算一步，用户答复过后从头数。
 */
class PageBounce(private val max: Int) {
    private val sigs = ArrayList<String>()
    private val descs = ArrayList<String>()

    /** 刚记下的这一步让同一圈转满了第几圈（从第 2 圈起有值）：写给操作器看的事实，没在转圈为 null */
    var note: String? = null
        private set

    fun reset() {
        sigs.clear()
        descs.clear()
        note = null
    }

    /** 记下这一步；转圈超过 [max] 圈时返回给用户 / 模型看的那句话，否则 null（转了几圈见 [note]）。[max] ≤ 0 不查。 */
    fun add(a: MikaAction): String? {
        note = null
        if (max <= 0) return null
        val sig = sig(a) ?: return null
        sigs += sig
        descs += a.describe()
        val keep = MAX_CYCLE * (max + 1)
        if (sigs.size > keep) { sigs.removeAt(0); descs.removeAt(0) }
        for (len in 2..MAX_CYCLE) {
            if (sigs.size < len * 2) break
            val loop = sigs.subList(sigs.size - len, sigs.size)
            // 圈里没有返回 / 回首页 / 重新打开的（同一对点按来回开关一个弹窗：点 × → 点「去选择」→ 点 ×……）要连着转满 [TAP_ONLY_ROUNDS] 圈才算
            val needs = if (loop.any(::returns)) 2 else TAP_ONLY_ROUNDS
            if (loop.toSet().size < 2 || (needs > 2 && loop.any { !it.startsWith("tap:") })) continue
            var rounds = 1
            while (sigs.size >= len * (rounds + 1) && (0 until len).all { sigs[sigs.size - len * (rounds + 1) + it] == loop[it] }) rounds++
            if (rounds < needs) continue
            val path = descs.subList(descs.size - len, descs.size).joinToString(" → ")
            if (rounds > max) return message(path, rounds)
            note = seen(path, rounds)
            return null
        }
        return null
    }

    companion object {
        const val MAX_CYCLE = 8
        const val TAP_ONLY_ROUNDS = 3
        private fun returns(sig: String) = sig == "back" || sig == "home" || sig.startsWith("open:")

        /** 写进操作器下一步输入的那句：只说事实和为什么告诉它 */
        fun seen(path: String, rounds: Int) =
            "你已经在这几页之间来回了 $rounds 圈，每圈都是：$path。再做同样的一圈不会有新结果；任务里有两件事互相冲突时，先做完一件，或用 question 问用户先做哪件。"

        fun message(path: String, rounds: Int) =
            "在几页之间来回了 $rounds 圈（$path），停下了。任务里的几个目标多半互相冲突（比如要停在某一页，又要去另一页看），请说先做哪个、停在哪一页。"

        /** 动作的身份：按什么点的、往哪滚、去哪个 App；坐标粗到 50 格，同一个按钮每圈算同一个 */
        fun sig(a: MikaAction): String? = when (a) {
            is MikaAction.Wait, is MikaAction.Look, is MikaAction.Steps -> null
            is MikaAction.Tap -> "tap:${a.label.trim()}:${a.ref.orEmpty()}:${a.x?.div(50)},${a.y?.div(50)}"
            is MikaAction.Back -> "back"
            is MikaAction.Home -> "home"
            is MikaAction.OpenApp -> "open:${a.app}"
            is MikaAction.OpenLink -> "open:${a.uri}"
            is MikaAction.Scroll -> "scroll:${a.direction}"
            is MikaAction.Swipe -> "swipe:${a.x1 / 50},${a.y1 / 50},${a.x2 / 50},${a.y2 / 50}"
            is MikaAction.Type -> "type:${a.text}"
            else -> a.describe()
        }
    }
}
