// 被动观察的降噪渲染（契约「手机无障碍服务」§3，与 Mac AX 摘要同格式）：稀疏编号（深度优先先序号，只打印有意义的节点）、
// 省略空 group（子节点上提）、按被打印的祖先缩进、密码/验证码 [redacted]、限长。结构借 Orca 的 AX 降噪规则，自写。纯 Kotlin。
package dev.yoli.pam.hands.observe

/** 从无障碍节点抽出的、渲染要用的字段（不带 AccessibilityNodeInfo，单测直接构造）。 */
data class ObsNode(
    val className: String?,
    val text: String? = null,
    val desc: String? = null,
    val hint: String? = null,
    val editable: Boolean = false,
    val clickable: Boolean = false,
    val scrollable: Boolean = false,
    val checked: Boolean = false,
    val selected: Boolean = false,
    val enabled: Boolean = true,
    val secret: Boolean = false,
    val children: List<ObsNode> = emptyList(),
    /** 屏幕坐标（聊天页读消息靠它分左右、找标题栏）；摘要渲染不用 */
    val box: ObsBox? = null,
    /** 还能往下滚（列表没到底） */
    val canScrollDown: Boolean = false,
)

data class ObsBox(val l: Int, val t: Int, val r: Int, val b: Int) {
    val w get() = r - l
    val h get() = b - t
    val cx get() = (l + r) / 2
    val area get() = w.toLong() * h
}

data class Rendered(val text: String, val nodes: Int, val printed: Int, val redacted: Int)

object ScreenSummary {
    const val REDACTED = "[redacted]"
    const val MAX_CHARS = 4000
    private const val MAX_LABEL = 120

    fun role(className: String?): String {
        val c = className?.substringAfterLast('.') ?: return "other"
        return when {
            c.endsWith("EditText") || c.endsWith("AutoCompleteTextView") -> "edit"
            c.endsWith("Button") -> "button"
            c.endsWith("CheckBox") -> "check"
            c.contains("Switch") || c.endsWith("ToggleButton") -> "switch"
            c.endsWith("TextView") -> "text"
            c.endsWith("ImageView") -> "image"
            c.endsWith("RecyclerView") || c.endsWith("ListView") || c.endsWith("GridView") -> "list"
            c.endsWith("ScrollView") || c.endsWith("ViewPager") -> "scroll"
            c.endsWith("WebView") -> "web"
            c.endsWith("Tab") || c.endsWith("TabView") -> "tab"
            c.endsWith("Layout") || c == "ViewGroup" || c == "View" -> "group"
            else -> "other"
        }
    }

    private fun clean(s: String?): String? = s?.replace('\n', ' ')?.replace('"', '\'')?.trim()?.takeIf { it.isNotEmpty() }?.let {
        if (it.length > MAX_LABEL) it.take(MAX_LABEL) + "…" else it
    }

    fun render(header: String, roots: List<ObsNode>, maxChars: Int = MAX_CHARS): Rendered {
        val lines = ArrayList<String>()
        var index = 0
        var redacted = 0

        fun visit(n: ObsNode, printedDepth: Int) {
            index++
            val label: String?
            var value: String? = null
            if (n.secret) {
                redacted++
                label = clean(n.desc) ?: clean(n.hint)
                value = REDACTED
            } else if (n.editable) {
                label = clean(n.desc) ?: clean(n.hint)
                value = clean(n.text)?.takeIf { it != label }
            } else {
                label = clean(n.desc) ?: clean(n.text) ?: clean(n.hint)
            }
            val meaningful = label != null || value != null || n.clickable || n.editable || n.scrollable
            var depth = printedDepth
            if (meaningful) {
                val sb = StringBuilder()
                repeat(printedDepth) { sb.append("  ") }
                sb.append(index).append(' ').append(if (n.secret && !n.editable) "edit" else role(n.className))
                label?.let { sb.append(" \"").append(it).append('"') }
                value?.let { sb.append(" = \"").append(it).append('"') }
                val flags = listOfNotNull("checked".takeIf { n.checked }, "selected".takeIf { n.selected }, "disabled".takeIf { !n.enabled })
                if (flags.isNotEmpty()) sb.append(" (").append(flags.joinToString(",")).append(')')
                lines += sb.toString()
                depth++
            }
            n.children.forEach { visit(it, depth) }
        }
        roots.forEach { visit(it, 0) }

        val out = StringBuilder(header)
        var shown = 0
        for (l in lines) {
            val rest = lines.size - shown - 1
            val reserve = if (rest > 0) footer(rest).length + 1 else 0
            if (out.length + 1 + l.length + reserve > maxChars) break
            out.append('\n').append(l)
            shown++
        }
        if (shown < lines.size) out.append('\n').append(footer(lines.size - shown))
        return Rendered(out.toString(), index, lines.size, redacted)
    }

    /** 树上能读到的字数（不算密码框）：少到这个数以下就截图识字补上 */
    fun textChars(n: ObsNode): Int =
        (if (n.secret) 0 else (n.text?.trim()?.length ?: 0) + (n.desc?.trim()?.length ?: 0)) + n.children.sumOf { textChars(it) }

    /** 树的形状（每个节点的类名和位置）：字一样但滚动了、换了一屏图，形状就变了 */
    fun shape(n: ObsNode): Int {
        var h = (n.className?.hashCode() ?: 0) * 31 + (n.box?.hashCode() ?: 0)
        n.children.forEach { h = h * 31 + shape(it) }
        return h
    }

    fun header(app: String?, pkg: String?, title: String?): String =
        "[screen] " + listOf(app, pkg, title).map { it?.trim().orEmpty() }.filter { it.isNotEmpty() }.distinct().joinToString(" · ")

    private fun footer(n: Int) = "…还有 $n 个节点未显示"
}
