// 轻量 Markdown 渲染（聊天气泡、动态正文、产物预览共用）：标题、段落、列表（续行、嵌套 • ◦ ▪、只读待办 ☐/☑）、引用、代码块、表格（对齐行）、分隔线；
// 行内粗体（中文标点旁也认）、斜体、删除线、行内代码、链接与裸网址（LinkAnnotation，只放行 http(s)/mailto，点开走系统浏览器）。
// 去掉 Core 的卡片 token 与残留分气泡记号；原始 HTML 标签去掉只留文字（chat-messages E17）。cursorAlpha 非空时在末尾画流式光标。
// chat = true 时用聊天气泡的排版（chat-messages E09–E16）：标题映射 cardTitle / 正文加粗、代码块带语言名 + 复制 + 高亮、表格横滑与细分隔线、链接不加下划线。
// 与 web marked 对齐（media-chat-content MC-02 MC-03）：公式原样（块→LaTeX 代码块、行内→行内代码）、无首尾竖线的表格、反斜杠转义、嵌套引用、列表里的代码块、<网址>、***/__/_。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

sealed interface MdBlock {
    data class Para(val text: String) : MdBlock
    data class Heading(val level: Int, val text: String) : MdBlock
    data class Item(val marker: String, val text: String, val indent: Int) : MdBlock
    /** 引用：text 是去掉一层 > 后的 markdown 原文，渲染时递归成子块（嵌套引用、引用里的列表 / 代码，MC-03） */
    data class Quote(val text: String) : MdBlock
    /** indent：挂在第几级列表条目下（列表里缩进的代码块，MC-03）；块公式的 lang 是 "LaTeX"（MC-02） */
    data class Code(val text: String, val lang: String = "", val indent: Int = 0) : MdBlock
    /** 单独一行的图片 ![alt](url)：产物预览 / 聊天交给 image 画（聊天只画 Core 地址），否则显示成链接 */
    data class Image(val alt: String, val url: String) : MdBlock
    /** align：每列 "left" / "center" / "right"（来自 |:--|:-:|--:| 对齐行；没有对齐行就是空） */
    data class Table(val rows: List<List<String>>, val align: List<String> = emptyList()) : MdBlock
    data object Rule : MdBlock
}

object Md {
    // Core 的 embed token 是 [[widget:wgt_xxx]] / [[hatch_widget:…]]（core/src/pam/chat/presentations.py TOKEN）；旧写法 [[wgt_…]] 也兼容
    private val token = Regex("\\[\\[(?:(?:hatch_)?widget:)?(wgt|pres|card)_[^\\]]*]]")
    // 分气泡记号 <message_break/>（Core reply.MARK，docs/design/reply.md）：Core 已按它拆成几条消息，残留的换成空行
    private val messageBreak = Regex("[ \\t]*<message_break\\s*/>[ \\t]*")
    // 原始 HTML 标签：不渲染，去掉只留文字（代码块里不动）
    private val htmlTag = Regex("</?[A-Za-z][A-Za-z0-9-]*(?:\\s[^<>]*)?/?>")
    private val itemRe = Regex("^(\\s*)([-*+]|\\d+[.)])\\s+(.*)$")
    private val ruleRe = Regex("^(?:-{3,}|\\*{3,}|_{3,})$")
    private val alignRe = Regex("^:?-+:?$")
    /** 表格分列：未转义的竖线（\\| 不分列，MC-03） */
    private val pipe = Regex("(?<!\\\\)\\|")
    private fun cellsOf(l: String): List<String> {
        val t = l.trim().let { if (it.startsWith("|")) it.drop(1) else it }.let { if (it.endsWith("|") && !it.endsWith("\\|")) it.dropLast(1) else it }
        return t.split(pipe).map { it.trim() }
    }
    /** 对齐行：每格都是 :?-+:?，至少一格；不带首尾竖线时至少要有一根竖线 */
    private fun isAlignRow(l: String): Boolean {
        val t = l.trim()
        if (t.isEmpty() || (!t.startsWith("|") && !pipe.containsMatchIn(t))) return false
        return cellsOf(t).let { c -> c.isNotEmpty() && c.all { alignRe.matches(it) } }
    }
    // 块公式（MC-02，自定）：单独成段的 $$…$$ / \[…\] 按代码块显示，语言名 LaTeX，去掉定界符
    private val mathOpen = Regex("^(\\$\\$|\\\\\\[)")

    /** 去掉原始 HTML 标签，反引号里的行内代码不动（`List<String>`、`<div>` 照原样） */
    private val codeSpan = Regex("`[^`]+`")
    private fun stripHtml(s: String): String {
        val out = StringBuilder()
        var last = 0
        for (m in codeSpan.findAll(s)) { out.append(s.substring(last, m.range.first).replace(htmlTag, "")).append(m.value); last = m.range.last + 1 }
        return out.append(s.substring(last).replace(htmlTag, "")).toString()
    }

    /** keepHtml = true（聊天）：正文里像标签的文字原样显示，与 web 转义输出一致（E17）；否则去掉标签只留文字 */
    fun blocks(src: String, keepHtml: Boolean = false): List<MdBlock> {
        val out = mutableListOf<MdBlock>()
        val lines = src.replace(token, "").replace(messageBreak, "\n\n").replace("\r", "").lines()
        val para = StringBuilder()
        fun flush() { if (para.isNotBlank()) out += MdBlock.Para(para.toString().trim()); para.clear() }
        fun clean(s: String) = if (keepHtml) s else stripHtml(s)
        // 嵌套列表：按 CommonMark 记每一级条目文字起始列，缩进到上一级文字列才算下一级（与 web marked 一致，2 空格、4 空格嵌套都对）
        val cols = mutableListOf<Int>()
        var i = 0
        while (i < lines.size) {
            val l = lines[i]
            val t = l.trim()
            val lead0 = l.length - l.trimStart().length
            // 列表外的内容：嵌套层级从头算；缩进到条目文字列的代码块挂在条目下（MC-03）
            val codeDepth = if (t.startsWith("```") && lead0 > 0) cols.count { it <= lead0 } else 0
            if (t.isNotEmpty() && !itemRe.matches(l) && codeDepth == 0) cols.clear()
            when {
                t.startsWith("```") -> {
                    flush()
                    val lang = t.removePrefix("```").trim().substringBefore(' ')
                    val code = StringBuilder()
                    i++
                    while (i < lines.size && !lines[i].trim().startsWith("```")) {
                        val c = lines[i]; val cut = minOf(lead0, c.length - c.trimStart().length)
                        code.appendLine(c.substring(cut)); i++
                    }
                    out += MdBlock.Code(code.toString().trimEnd(), lang, codeDepth)
                }
                mathOpen.containsMatchIn(t) && mathEnd(lines, i) >= 0 -> {
                    flush()
                    val close = if (t.startsWith("$$")) "$$" else "\\]"
                    val end = mathEnd(lines, i)
                    val raw = lines.subList(i, end + 1).joinToString("\n") { it.trim() }
                    out += MdBlock.Code(raw.removePrefix(t.take(2)).removeSuffix(close).trim(), "LaTeX")
                    i = end
                }
                t.isEmpty() -> flush()
                ruleRe.matches(t) -> { flush(); out += MdBlock.Rule }
                image.matches(t) -> { flush(); val m = image.find(t)!!; out += MdBlock.Image(m.groupValues[1], m.groupValues[2]) }
                Regex("^#{1,6}\\s").containsMatchIn(t) -> { flush(); out += MdBlock.Heading(t.takeWhile { it == '#' }.length, clean(t.trimStart('#').trim())) }
                t.startsWith(">") -> {
                    flush()
                    // 只去掉一层 >（后面一个空格），里面的 >>、列表、代码留给递归解析
                    fun peel(x: String) = x.trimStart().removePrefix(">").let { if (it.startsWith(" ")) it.drop(1) else it }
                    val q = StringBuilder(peel(l))
                    while (i + 1 < lines.size && lines[i + 1].trim().startsWith(">")) { i++; q.append('\n').append(peel(lines[i])) }
                    out += MdBlock.Quote(q.toString())
                }
                t.startsWith("|") || (i + 1 < lines.size && pipe.containsMatchIn(t) && isAlignRow(lines[i + 1])) -> {
                    flush()
                    val rows = mutableListOf<List<String>>()
                    var align = emptyList<String>()
                    var j = i
                    while (j < lines.size && lines[j].isNotBlank() && (lines[j].trim().startsWith("|") || pipe.containsMatchIn(lines[j]))) {
                        val cells = cellsOf(lines[j]).map { clean(it) }
                        // 对齐行只能是表头后的第二行（CommonMark）：数据行里整行都是「-」的占位不能被当成对齐行吞掉
                        if (align.isEmpty() && rows.size == 1 && cells.all { alignRe.matches(it) }) align = cells.map { c ->
                            when { c.startsWith(":") && c.endsWith(":") -> "center"; c.endsWith(":") -> "right"; else -> "left" }
                        } else rows += cells
                        j++
                    }
                    i = j - 1
                    out += MdBlock.Table(rows, align)
                }
                itemRe.matches(l) -> {
                    flush()
                    val m = itemRe.find(l)!!
                    val lead = m.groupValues[1].replace("\t", "    ").length
                    while (cols.isNotEmpty() && cols.last() > lead) cols.removeAt(cols.lastIndex)
                    val indent = cols.size
                    cols += lead + (m.groups[3]!!.range.first - m.groupValues[1].length)
                    var marker = m.groupValues[2].let { if (it in setOf("-", "*", "+")) "•" else it }
                    val body = StringBuilder(m.groupValues[3])
                    task.find(body)?.let { tm -> marker = if (tm.groupValues[1].isBlank()) "☐" else "☑"; body.delete(0, tm.range.last + 1) }
                    // 续行：缩进的、不是新条目的下一行接在这一条后面（chat-messages E11）
                    while (i + 1 < lines.size) {
                        val n = lines[i + 1]
                        if (n.isBlank() || !n.startsWith(" ") && !n.startsWith("\t") || itemRe.matches(n) || n.trim().startsWith("```")) break
                        body.append('\n').append(n.trim()); i++
                    }
                    out += MdBlock.Item(marker, clean(body.toString()), indent)
                }
                // 段落中间的 Core 图片（media-images M8）：拆成独立图片块，与 web 一致；外站地址仍按行内链接处理
                coreImg.containsMatchIn(t) -> {
                    var rest = t
                    while (true) {
                        val m = coreImg.find(rest) ?: break
                        val before = rest.substring(0, m.range.first).trim()
                        if (before.isNotEmpty()) { if (para.isNotEmpty()) para.append('\n'); para.append(clean(before)) }
                        flush(); out += MdBlock.Image(m.groupValues[1], m.groupValues[2])
                        rest = rest.substring(m.range.last + 1)
                    }
                    if (rest.isNotBlank()) { if (para.isNotEmpty()) para.append('\n'); para.append(clean(rest.trim())) }
                }
                else -> { if (para.isNotEmpty()) para.append('\n'); para.append(clean(t)) }
            }
            i++
        }
        flush()
        return out
    }

    /** 块公式结束行：同一行就闭合（$$x$$）或往下找到闭合行；找不到（流式中）返回 -1，按普通文字显示 */
    private fun mathEnd(lines: List<String>, i: Int): Int {
        val t = lines[i].trim()
        val close = if (t.startsWith("$$")) "$$" else "\\]"
        if (t.length > 2 && t.drop(2).trimEnd().endsWith(close)) return if (t.drop(2).trim().length > close.length) i else -1
        for (j in i + 1 until lines.size) { val n = lines[j].trim(); if (n.isEmpty()) return -1; if (n.endsWith(close)) return j }
        return -1
    }

    private val image = Regex("^!\\[([^\\]]*)]\\(([^)\\s]+)(?:\\s+\"[^\"]*\")?\\)$")
    private val task = Regex("^\\[([ xX])]\\s+")
    private val coreImg = Regex("!\\[([^\\]]*)]\\((/v1/(?:artifacts|files)/[^)\\s]+)(?:\\s+\"[^\"]*\")?\\)")

    // 粗体（同一行内成对的 ** 不管旁边是不是中文标点）、行内代码、图片/链接、删除线、裸网址、斜体；
    // MC-02 行内公式 $…$ / \(…\) 排最前（按行内代码显示，里面的 * _ \ 不参与 markdown；$5 到 $10 不命中）；
    // MC-03 ***粗斜体***、__粗__、_斜_（_ 两侧不是字母数字才算，snake_case 不变）
    private val inline = Regex(
        "\\$(?=\\S)([^\\n$]*?[^\\s$\\\\])\\$(?!\\d)|\\\\\\((.+?)\\\\\\)" +
            "|\\*\\*\\*(?=\\S)(.+?)(?<=\\S)\\*\\*\\*|\\*\\*(?=\\S)(.+?)(?<=\\S)\\*\\*|(?<![\\p{L}\\p{N}_])__(?=\\S)(.+?)(?<=\\S)__(?![\\p{L}\\p{N}_])" +
            "|`([^`]+)`|!?\\[([^\\]]*)]\\(([^)\\s]+)\\)|~~(?=\\S)(.+?)(?<=\\S)~~" +
            "|(https?://[^\\s<>\"'，。；！？、）】]*[^\\s<>\"'，。；！？、）】.,;:!?)\\]])|(?<![*\\w])\\*(?!\\s)(.+?)(?<!\\s)\\*(?!\\w)" +
            "|(?<![\\p{L}\\p{N}_])_(?=\\S)([^_\\n]+?)(?<=\\S)_(?![\\p{L}\\p{N}_])",
    )
    // 反斜杠转义（MC-03）：\ + ASCII 标点先换成私用区占位，排版后还原成该字符；行内代码与公式里不动
    private const val ESC0 = 0xE000
    private val escRe = Regex("\\\\([!-/:-@\\[-`{-~])")
    private val keepRe = Regex("`[^`]+`|\\$(?=\\S)[^\\n$]*?[^\\s$\\\\]\\$(?!\\d)|\\\\\\(.+?\\\\\\)")
    private fun hideEsc(s: String): String {
        val out = StringBuilder(); var last = 0
        fun put(x: String) = out.append(x.replace(escRe) { (ESC0 + it.groupValues[1][0].code).toChar().toString() })
        for (m in keepRe.findAll(s)) { put(s.substring(last, m.range.first)); out.append(m.value); last = m.range.last + 1 }
        put(s.substring(last)); return out.toString()
    }
    private fun showEsc(s: String) = buildString { s.forEach { append(if (it.code in ESC0 + 0x21..ESC0 + 0x7E) (it.code - ESC0).toChar() else it) } }
    private val autolink = Regex("<((?:https?|mailto):[^\\s<>]+)>")
    private fun safe(u: String) = Regex("^(https?:|mailto:)", RegexOption.IGNORE_CASE).containsMatchIn(u)

    /** 链接文字就是网址时显示“域名/路径”，过长中间省略（href 不变） */
    fun shortUrl(u: String, max: Int = 48): String {
        val s = u.replace(Regex("^https?://(www\\.)?"), "").removeSuffix("/")
        return if (s.length > max) s.take((max * 0.6).toInt()) + "…" + s.takeLast((max * 0.4).toInt() - 1) else s
    }

    /** 行内样式。underline = false 时链接不加下划线（聊天气泡）。onApp 给了时 #/… 端内链接可点（AppLink），不给只显示文字。 */
    fun inline(src0: String, link: Color, codeBg: Color, underline: Boolean = true, onApp: ((AppLink) -> Unit)? = null): AnnotatedString = buildAnnotatedString {
        val ls = TextLinkStyles(SpanStyle(color = link, textDecoration = if (underline) TextDecoration.Underline else null))
        val src = hideEsc(src0).replace(autolink, "$1")  // <https://a.com> → 裸网址（MC-03）
        val code = SpanStyle(fontFamily = FontFamily.Monospace, background = codeBg, fontSize = 0.92.em())
        fun put(s: String) = append(showEsc(s))
        var last = 0
        for (m in inline.findAll(src)) {
            put(src.substring(last, m.range.first))
            val g = m.groupValues
            when {
                g[1].isNotEmpty() -> withStyle(code) { append(g[1].trim()) }
                g[2].isNotEmpty() -> withStyle(code) { append(g[2].trim()) }
                g[3].isNotEmpty() -> withStyle(SpanStyle(fontWeight = FontWeight.SemiBold, fontStyle = FontStyle.Italic)) { put(g[3]) }
                g[4].isNotEmpty() -> withStyle(SpanStyle(fontWeight = FontWeight.SemiBold)) { put(g[4]) }
                g[5].isNotEmpty() -> withStyle(SpanStyle(fontWeight = FontWeight.SemiBold)) { put(g[5]) }
                g[6].isNotEmpty() -> withStyle(code) { append(g[6]) }
                g[8].isNotEmpty() -> {
                    val url = showEsc(g[8]); val text = showEsc(g[7])
                    val label = text.ifBlank { shortUrl(url) }
                    val app = if (onApp != null) AppLink.parse(url) else null
                    if (safe(url)) withLink(LinkAnnotation.Url(url, ls)) { append(if (text == url) shortUrl(url) else label) }
                    else if (app != null) withLink(LinkAnnotation.Clickable(url, ls) { onApp?.invoke(app) }) { append(label) }
                    else append(label)
                }
                g[9].isNotEmpty() -> withStyle(SpanStyle(textDecoration = TextDecoration.LineThrough)) { put(g[9]) }
                g[10].isNotEmpty() -> showEsc(g[10]).let { u -> withLink(LinkAnnotation.Url(u, ls)) { append(shortUrl(u)) } }
                g[11].isNotEmpty() -> withStyle(SpanStyle(fontStyle = FontStyle.Italic)) { put(g[11]) }
                g[12].isNotEmpty() -> withStyle(SpanStyle(fontStyle = FontStyle.Italic)) { put(g[12]) }
            }
            last = m.range.last + 1
        }
        put(src.substring(last))
    }

    /** 用户文字（chat-messages E07）：不排版 markdown，只把 http(s) 网址变成链接 */
    fun linkify(src: String, link: Color): AnnotatedString = buildAnnotatedString {
        val ls = TextLinkStyles(SpanStyle(color = link))
        var last = 0
        for (m in Regex("https?://[^\\s<>\"'，。；！？、）】]*[^\\s<>\"'，。；！？、）】.,;:!?)\\]]").findAll(src)) {
            append(src.substring(last, m.range.first))
            withLink(LinkAnnotation.Url(m.value, ls)) { append(shortUrl(m.value)) }
            last = m.range.last + 1
        }
        append(src.substring(last))
    }

    /** 纯文本（复制、预览摘要、读屏用）。 */
    fun plain(src: String): String = src.replace(token, "").replace(messageBreak, "\n\n").replace(htmlTag, "").replace(Regex("\\*\\*(.+?)\\*\\*"), "$1")
        .replace(Regex("~~(.+?)~~"), "$1").replace(Regex("(?m)^#{1,6}\\s*"), "").replace(Regex("`([^`]+)`"), "$1")
        .replace(Regex("!?\\[([^\\]]*)]\\(([^)]+)\\)"), "$1").trim()

    private fun Double.em() = androidx.compose.ui.unit.TextUnit(this.toFloat(), androidx.compose.ui.unit.TextUnitType.Em)
}

private val BULLETS = listOf("•", "◦", "▪")

@Composable
fun MarkdownText(
    src: String,
    modifier: Modifier = Modifier,
    color: Color = Muse.text,
    style: TextStyle = MaterialTheme.typography.bodyLarge,
    cursorAlpha: Float? = null,
    /** 产物预览的文档模式（C5）：代码块按语言高亮、表格横滑不挤压、单独一行的图片交给 image 画 */
    doc: Boolean = false,
    /** 聊天气泡的排版（chat-messages E09–E16） */
    chat: Boolean = false,
    image: (@Composable (MdBlock.Image) -> Unit)? = null,
    /** 引用嵌套层数（递归用）：最多画 3 道竖条 */
    quoteDepth: Int = 0,
) {
    val blocks = remember(src, chat) { Md.blocks(src, keepHtml = chat) }
    val link = if (chat) Muse.link else Muse.accent
    // 行内代码底色：聊天气泡上叠一层黑 5% / 白 10%（MC-07，与 web --fill-elevated 同向）；其余场景照旧
    val codeBg = if (chat) Muse.text.copy(alpha = .06f) else Muse.fill
    val onApp = LocalAppLink.current
    fun inl(s: String) = Md.inline(s, link, codeBg, underline = !chat, onApp = onApp)
    // 流式光标（MC-05）：accent 竖块，只画在最后一个文字块（段落、标题、列表项、引用里的文字）末尾；代码块、表格、图片、分隔线后不画
    fun withCursor(a: AnnotatedString, last: Boolean): AnnotatedString =
        if (!last || cursorAlpha == null) a else buildAnnotatedString { append(a); withStyle(SpanStyle(color = Muse.accent.copy(alpha = cursorAlpha))) { append("\u200A▌") } }
    // 聊天：块与块 8、连续列表条目之间 4（spacedBy 4 + 非列表块前补 4）
    Column(modifier, verticalArrangement = Arrangement.spacedBy(if (chat) 4.dp else 6.dp)) {
        if (blocks.isEmpty() && cursorAlpha != null) Text(withCursor(AnnotatedString(""), true), style = style, color = color)
        blocks.forEachIndexed { i, b ->
            val last = i == blocks.lastIndex
            val top = if (chat && i > 0 && !(b is MdBlock.Item && blocks[i - 1] is MdBlock.Item)) 4.dp else 0.dp
            Box(Modifier.padding(top = top, start = if (b is MdBlock.Code) (b.indent * 16 + if (b.indent > 0) 16 else 0).dp else 0.dp)) { when (b) {
                is MdBlock.Para -> Text(withCursor(inl(b.text), last), style = style, color = color)
                is MdBlock.Heading -> if (chat) Text(
                    withCursor(inl(b.text), last), color = color,
                    style = if (b.level <= 2) MuseType.cardTitle.copy(color = color) else style.copy(fontWeight = FontWeight.SemiBold),
                    modifier = Modifier.padding(top = if (i > 0) 4.dp else 0.dp),
                ) else Text(
                    withCursor(inl(b.text), last), color = color,
                    style = style.copy(fontWeight = FontWeight.SemiBold, fontSize = style.fontSize * (if (b.level <= 1) 1.25f else if (b.level == 2) 1.12f else 1.02f)),
                    modifier = Modifier.padding(top = if (i > 0) 4.dp else 0.dp),
                )
                is MdBlock.Item -> Row(Modifier.padding(start = (b.indent * 16).dp)) {
                    val mk = if (b.marker == "•") BULLETS[b.indent.coerceIn(0, 2)] else b.marker
                    Text(mk, style = style, color = Muse.textSecondary, textAlign = if (mk.first().isDigit()) TextAlign.End else TextAlign.Start,
                        modifier = Modifier.width(if (mk.length == 1) 16.dp else 24.dp).padding(end = if (mk.first().isDigit()) 4.dp else 0.dp))
                    Text(withCursor(inl(b.text), last), style = style, color = color)
                }
                // 引用：去掉一层 > 后递归排版（嵌套引用多一道竖条，最多 3 道；引用里的列表 / 代码照常，MC-03）
                is MdBlock.Quote -> Row(Modifier.height(IntrinsicSize.Min)) {
                    val bar = quoteDepth < 3
                    if (bar) Box(Modifier.width(3.dp).fillMaxHeight().clip(RoundedCornerShape(2.dp)).background(Muse.divider))
                    MarkdownText(
                        b.text, Modifier.padding(start = if (bar) 12.dp else 0.dp), color = Muse.textSecondary, style = style,
                        cursorAlpha = if (last) cursorAlpha else null, doc = doc, chat = chat, image = image, quoteDepth = quoteDepth + 1,
                    )
                }
                is MdBlock.Rule -> Box(Modifier.fillMaxWidth().padding(vertical = 4.dp).height(1.dp).background(Muse.divider))
                is MdBlock.Code -> if (chat) ChatCode(b, color) else if (doc) Text(
                    CodeHl.annotate(b.text, CodeHl.langOf(b.lang)), color = CodeHl.fg, softWrap = false,
                    style = MuseType.body.copy(fontFamily = FontFamily.Monospace),
                    modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(CodeHl.bg).horizontalScroll(rememberScrollState()).padding(12.dp),
                ) else Text(
                    AnnotatedString(b.text), color = color,
                    style = MuseType.body.copy(fontFamily = FontFamily.Monospace),
                    modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(Muse.fill).horizontalScroll(rememberScrollState()).padding(10.dp),
                )
                is MdBlock.Image -> if (image != null) image(b) else if (Regex("^https?:").containsMatchIn(b.url)) Text(
                    Md.inline("[${b.alt.ifBlank { Md.shortUrl(b.url) }}](${b.url})", link, codeBg, underline = !chat), style = style, color = color,
                ) else Text(b.alt, style = style, color = Muse.textSecondary)
                is MdBlock.Table -> if (chat) ChatTable(b, style, color, ::inl) else if (doc) Column(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(Muse.fill).horizontalScroll(rememberScrollState()).padding(8.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    b.rows.forEachIndexed { r, cells ->
                        Row {
                            cells.forEach { c ->
                                Text(inl(c), style = style, color = color, fontWeight = if (r == 0) FontWeight.SemiBold else null,
                                    modifier = Modifier.width(140.dp).padding(horizontal = 4.dp))
                            }
                        }
                    }
                } else Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(Muse.fill).padding(8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    b.rows.forEachIndexed { r, cells ->
                        Row {
                            cells.forEach { c ->
                                Text(inl(c), style = MaterialTheme.typography.bodySmall, color = color,
                                    fontWeight = if (r == 0) FontWeight.SemiBold else null, modifier = Modifier.weight(1f).padding(horizontal = 4.dp))
                            }
                        }
                    }
                }
            } }
        }
    }
}

/** 聊天代码块（E12）：圆角 12、左上语言名、右上「复制代码」→「已复制」、按语言高亮、横滑不折行 */
@Composable
private fun ChatCode(b: MdBlock.Code, color: Color) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var copied by remember { mutableStateOf(false) }
    val lang = CodeHl.langOf(b.lang)
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Muse.fill)) {
        Row(Modifier.fillMaxWidth().padding(start = 12.dp, end = 4.dp, top = 2.dp), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Text(b.lang, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.weight(1f))
            Text(
                tr(if (copied) R.string.copied_short else R.string.copy_code), style = MuseType.caption.copy(color = Muse.textSecondary),
                modifier = Modifier.clickable(onClickLabel = tr(R.string.copy_code)) {
                    runCatching { copyText(ctx, b.text) }.onSuccess { copied = true; scope.launch { delay(1500); copied = false } }
                }.padding(horizontal = 8.dp, vertical = 6.dp),
            )
        }
        // 13/19 等宽（MC-07，与 web .md-code 一致）
        Text(
            if (lang.isNotEmpty()) CodeHl.annotate(b.text, lang) else AnnotatedString(b.text), color = if (lang.isNotEmpty()) CodeHl.fg else color, softWrap = false,
            style = MuseType.section.copy(fontFamily = FontFamily.Monospace, fontWeight = FontWeight.Normal, lineHeight = 19.sp, color = color),
            modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(start = 12.dp, end = 12.dp, bottom = 10.dp),
        )
    }
}

/** 聊天表格（E13）：横滑；表头 600 灰字；表头下与行间 1dp 分隔线、无竖线；单元格 6/10；按对齐行对齐。
 *  各行共用列宽（同一列取各格内容宽的最大值，每列最小 72、最大 240），表头与数据列对齐，与 web 的 <table> 一致。 */
@Composable
private fun ChatTable(b: MdBlock.Table, style: TextStyle, color: Color, inl: (String) -> AnnotatedString) {
    val cols = b.rows.maxOfOrNull { it.size } ?: 0
    val rows = b.rows.size
    if (cols == 0) return
    val divider = Muse.divider
    val lines = remember { mutableListOf<Float>() }  // 行间分隔线的 y：测量时写、绘制时读（绘制总在测量之后）
    Box(Modifier.horizontalScroll(rememberScrollState())) {
        Layout(
            content = {
                b.rows.forEachIndexed { r, cells ->
                    for (c in 0 until cols) {
                        val a = when (b.align.getOrNull(c)) { "center" -> TextAlign.Center; "right" -> TextAlign.End; else -> TextAlign.Start }
                        Text(
                            inl(cells.getOrElse(c) { "" }), textAlign = a,
                            style = if (r == 0) style.copy(fontWeight = FontWeight.SemiBold, color = Muse.textSecondary) else style.copy(color = color),
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                        )
                    }
                }
            },
            modifier = Modifier.drawBehind {
                // 行间分隔线：由 Layout 记下的行底坐标画
                lines.forEach { y -> drawRect(divider, topLeft = androidx.compose.ui.geometry.Offset(0f, y), size = androidx.compose.ui.geometry.Size(size.width, 1.dp.toPx())) }
            },
        ) { ms, _ ->
            val minW = 72.dp.roundToPx(); val maxW = 240.dp.roundToPx(); val gap = 1.dp.roundToPx()
            val w = IntArray(cols) { c -> (0 until rows).maxOf { r -> ms[r * cols + c].maxIntrinsicWidth(Int.MAX_VALUE) }.coerceIn(minW, maxW) }
            val ps = ms.mapIndexed { i, m -> m.measure(Constraints.fixedWidth(w[i % cols])) }
            val h = IntArray(rows) { r -> (0 until cols).maxOf { c -> ps[r * cols + c].height } }
            val ys = IntArray(rows); var y = 0
            for (r in 0 until rows) { if (r > 0) y += gap; ys[r] = y; y += h[r] }
            lines.clear(); for (r in 1 until rows) lines += (ys[r] - gap).toFloat()
            layout(w.sum(), y) {
                for (r in 0 until rows) { var x = 0; for (c in 0 until cols) { ps[r * cols + c].place(x, ys[r]); x += w[c] } }
            }
        }
    }
}
