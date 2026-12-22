// 读屏时顺带记下这一屏列表的结构事实（docs/design/screen-msg.md），不替 Core 判断「是不是会话页 / 算不算消息」：
// 最大的那个能滚的列表一条条是什么、各自在哪边（头像在左 / 右，没头像看离哪边近，窄而居中的标 CENTER，宽而两边一样近的标 UNKNOWN）、
// 群里气泡上方左对齐的那行字（发言人）、字下面是不是一块没字的大图（media）、列表上方最靠上那排字里离中间最近的一个（标题）、
// 两边有没有气泡、有没有两条并排（格子页）、列表到没到底、这一屏的列表是不是一个字都读不出来（textless：要截图识字补）。
// 节点树读不到字时 fromOcr 把识字结果按同样的规则排成行。ChatDiff 和同一屏上次读到的比，只给列表末尾新多出来的几行（第一次只记、往上翻不报）。纯 Kotlin。
package dev.yoli.pam.hands.observe

import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

enum class Side { IN, OUT, UNKNOWN, CENTER }

data class ChatRow(val side: Side, val sender: String?, val text: String, val media: Boolean = false) {
    val sig get() = "$side\u0001${sender.orEmpty()}\u0001$text\u0001$media"
}

data class ChatView(
    val title: String?,
    val group: Boolean,
    val bothSides: Boolean,
    val atBottom: Boolean,
    val rows: List<ChatRow>,
    val sideBySide: Boolean = false,
    val textless: Boolean = false,
    val listBox: ObsBox? = null,
)

object ChatScreen {
    private val COUNT_SUFFIX = Regex("\\s*[(（]\\d+[)）]$")

    /** 没有能滚的大列表时为 null（这一屏没有可排成行的东西）。 */
    fun read(root: ObsNode): ChatView? {
        val win = root.box ?: return null
        if (win.w <= 0 || win.h <= 0) return null
        val all = ArrayList<ObsNode>().also { flatten(root, it) }
        val list = all.filter { it.scrollable && it.box != null && it.children.isNotEmpty() && it.box.h >= win.h * 0.3 }
            .maxByOrNull { it.box!!.area } ?: return null
        val lb = list.box!!
        val inList = identitySet().also { s -> list.children.forEach { flatten(it, s) } }
        val items = items(list)
        val rows = items.mapNotNull { row(it, lb, win) }
        val rawTitle = title(all, inList, lb, win)
        val title = rawTitle?.replace(COUNT_SUFFIX, "")?.trim()?.ifEmpty { null }
        val chatRows = rows.map { it.first }
        val textless = items.size >= 2 && chatRows.none { it.side != Side.CENTER && it.text.isNotEmpty() }
        return view(title, rawTitle, chatRows, rows.map { it.second }, !list.canScrollDown, textless, lb)
    }

    /** 节点树读不出字时：识字得到的一行行（屏幕坐标），只取列表范围里的，上下挨着、左边对齐的并成一条，再按同样的规则分边。 */
    fun fromOcr(base: ChatView, lines: List<Pair<String, ObsBox>>, win: ObsBox): ChatView {
        val lb = base.listBox ?: win
        val inside = lines.filter { (t, b) -> t.isNotBlank() && b.t >= lb.t && b.b <= lb.b }.sortedBy { it.second.t }
        val groups = ArrayList<MutableList<Pair<String, ObsBox>>>()
        for (l in inside) {
            val g = groups.lastOrNull()?.takeIf { g ->
                val p = g.last().second
                l.second.t - p.b < p.h * 0.8 && abs(l.second.l - g.first().second.l) < win.w * 0.05
            }
            if (g != null) g += l else groups += mutableListOf(l)
        }
        val rows = groups.map { g ->
            val box = ObsBox(g.minOf { it.second.l }, g.minOf { it.second.t }, g.maxOf { it.second.r }, g.maxOf { it.second.b })
            ChatRow(sideOf(box, lb, win, null), null, g.joinToString("") { it.first.trim() }) to box
        }
        val v = view(base.title, base.title, rows.map { it.first }, rows.map { it.second }, base.atBottom, false, lb)
        return v.copy(group = v.group || base.group)
    }

    private fun view(title: String?, rawTitle: String?, rows: List<ChatRow>, boxes: List<ObsBox>, atBottom: Boolean, textless: Boolean, lb: ObsBox): ChatView {
        val bothSides = rows.any { it.side == Side.IN } && rows.any { it.side == Side.OUT }
        val group = (title != null && title != rawTitle) || rows.any { it.side == Side.IN && it.sender != null }
        return ChatView(title, group, bothSides, atBottom, rows, overlapping(boxes.filterIndexed { i, _ -> rows[i].side != Side.CENTER }), textless, lb)
    }

    /** 标题栏：列表上方的字里最靠上的那一排，取离中间最近的一个；纯数字（返回键旁的未读数）不算 */
    private fun title(all: List<ObsNode>, inList: Set<ObsNode>, lb: ObsBox, win: ObsBox): String? {
        val bar = all.asSequence()
            .filter { n -> n !in inList && !n.editable && !n.secret && n.box != null && n.box.b <= lb.t + 4 && n.box.t < win.t + win.h * 0.2 }
            .mapNotNull { n -> clean(n.text)?.takeUnless { s -> s.all { it.isDigit() || it in "()（）+" } }?.let { it to n.box!! } }
            .toList()
        val top = bar.minOfOrNull { it.second.t } ?: return null
        return bar.filter { it.second.t <= top + win.h * 0.04 }.minByOrNull { abs(it.second.cx - win.cx) }?.first
    }

    /** 列表的直接子节点就是一条条；外面包了一层（只有一个孩子）就往里剥。 */
    private fun items(list: ObsNode): List<ObsNode> {
        var kids = list.children
        while (kids.size == 1 && kids[0].children.isNotEmpty()) kids = kids[0].children
        return kids
    }

    private fun row(item: ObsNode, lb: ObsBox, win: ObsBox): Pair<ChatRow, ObsBox>? {
        val nodes = ArrayList<ObsNode>().also { flatten(item, it) }
        val avatars = nodes.filter { avatar(it, lb, win) }
        val isAvatar = identitySet().also { it.addAll(avatars) }
        val contents = nodes.filter { n -> n.box != null && n !in isAvatar && !n.editable && !n.secret && label(n) != null && n.children.none { label(it) != null } }
        if (contents.isEmpty()) {
            // 只有头像和一块没字的大图（单聊里的图片、表情）：记一条读不出内容的
            val pic = nodes.filter { n -> n.box != null && n !in isAvatar && n.children.isEmpty() && n.box.area >= win.area / 100 }.maxByOrNull { it.box!!.area }
            val a = avatars.firstOrNull()
            if (pic == null || a == null) return null
            return ChatRow(sideOf(pic.box!!, lb, win, a.box), null, "", media = true) to pic.box!!
        }
        val body = contents.maxByOrNull { it.box!!.area }!!
        val bb = body.box!!
        val av = avatars.filter { it.box!!.t <= bb.b }.minByOrNull { abs(it.box!!.t - bb.t) }
        val side = sideOf(bb, lb, win, av?.box)
        // 字下面还有一块没字的大图（图片、表情、视频）：读到的字是发言人，内容读不出
        val media = nodes.any { n -> n.box != null && n !in isAvatar && label(n) == null && n.children.isEmpty() &&
            n.box.area >= win.area / 100 && n.box.t >= bb.b - 4 }
        if (media) return ChatRow(side, if (side == Side.OUT) null else label(body), "", media = true) to bb
        val sender = if (side == Side.OUT || side == Side.CENTER) null else contents.asSequence()
            .filter { it !== body && it.box!!.b <= bb.t + 4 && it.box.t < bb.t && abs(it.box.l - bb.l) < win.w * 0.1 }
            .maxByOrNull { it.box!!.b }?.let { label(it) }
        return ChatRow(side, sender, label(body)!!) to bb
    }

    /** 哪边：有头像看头像在左右；没有时窄而居中是 CENTER（时间、系统提示），宽而两边一样近是 UNKNOWN，否则看离哪边近 */
    private fun sideOf(bb: ObsBox, lb: ObsBox, win: ObsBox, avatar: ObsBox?): Side {
        if (avatar != null) return if (avatar.cx < lb.cx) Side.IN else Side.OUT
        val lg = bb.l - lb.l
        val rg = lb.r - bb.r
        return when {
            abs(lg - rg) >= win.w * 0.06 -> if (lg < rg) Side.IN else Side.OUT
            bb.w < win.w * 0.6 -> Side.CENTER
            else -> Side.UNKNOWN
        }
    }

    /** 头像：贴着列表左右边、没有字的小方块 */
    private fun avatar(n: ObsNode, lb: ObsBox, win: ObsBox): Boolean {
        val b = n.box ?: return false
        if (n.editable || b.w <= 0 || b.h <= 0 || clean(n.text) != null) return false
        val side = max(b.w, b.h)
        val square = abs(b.w - b.h) <= side * 0.25
        val small = side in (win.w * 0.05).toInt()..(win.w * 0.2).toInt()
        val edge = b.l - lb.l < win.w * 0.15 || lb.r - b.r < win.w * 0.15
        return square && small && edge && n.children.none { clean(it.text) != null }
    }

    /** 两条在竖直方向上大半重叠 = 并排的格子（商品流、相册） */
    private fun overlapping(boxes: List<ObsBox>): Boolean {
        val s = boxes.sortedBy { it.t }
        return s.zipWithNext().any { (a, b) -> min(a.b, b.b) - b.t > min(a.h, b.h) * 0.5 }
    }

    private fun label(n: ObsNode): String? = clean(n.text) ?: clean(n.desc)

    private fun clean(s: String?): String? = s?.replace('\n', ' ')?.trim()?.takeIf { it.isNotEmpty() }

    private fun identitySet(): MutableSet<ObsNode> = java.util.Collections.newSetFromMap(java.util.IdentityHashMap())

    private fun flatten(n: ObsNode, out: MutableCollection<ObsNode>) {
        out += n
        n.children.forEach { flatten(it, out) }
    }
}

/** 每一屏（包名 + 标题）记上次读到的几行；这次列表末尾比上次多出来的就是新来的。第一次看到这一屏只记不报（之前的都是旧的）。 */
class ChatDiff(private val maxConversations: Int = 50, private val keepRows: Int = 60) {
    private val seen = object : LinkedHashMap<String, List<String>>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, List<String>>?) = size > maxConversations
    }

    /** 返回这次新多出来的行在 [view].rows 里的下标。 */
    @Synchronized fun fresh(key: String, view: ChatView): List<Int> {
        val cur = view.rows.map { it.sig }
        val prev = seen[key]
        if (prev == null) {
            seen[key] = cur.takeLast(keepRows)
            return emptyList()
        }
        val end = anchor(prev, cur)
        if (end == null) {
            // 上次的末尾不在这屏里：往上翻旧消息时不动记录；已经到底了还对不上（记录清了、换了设备、识字前后不一样）就从这屏重新记，不报
            if (view.atBottom) seen[key] = cur.takeLast(keepRows)
            return emptyList()
        }
        if (end + 1 < cur.size) seen[key] = (prev + cur.subList(end + 1, cur.size)).takeLast(keepRows)
        return (end + 1 until cur.size).toList()
    }

    /** 上次末尾最长的那段在这屏里出现的位置（取最靠后的一处），返回那段最后一行的下标；对不上返回 null。 */
    private fun anchor(prev: List<String>, cur: List<String>): Int? {
        for (k in min(prev.size, cur.size) downTo 1) {
            val tail = prev.subList(prev.size - k, prev.size)
            for (end in cur.size - 1 downTo k - 1) {
                if (cur.subList(end - k + 1, end + 1) == tail) return end
            }
        }
        return null
    }
}
