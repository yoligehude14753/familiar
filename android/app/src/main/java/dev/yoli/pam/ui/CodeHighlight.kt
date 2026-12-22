// 代码高亮（产物预览 C4/C8，自定）：轻量分词——关键字、字符串、注释、数字、函数名、标签/属性；与 web lib/highlight.ts 同一套规则。
// 代码块使用暖色底和分语义的高对比文字。认不出语言就原样显示。
// 用法：CodeHl.annotate(code, CodeHl.langOf("py")) -> AnnotatedString；CodeHl.isCode(ext) 判断是否走代码视图
package dev.yoli.pam.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontStyle

object CodeHl {
    private class Lang(val kw: Set<String>, val line: List<String> = emptyList(), val block: List<Pair<String, String>> = emptyList(),
                       val str: List<String> = emptyList(), val markup: Boolean = false)

    private val cLike = ("if else for while do switch case default break continue return try catch finally throw new class extends import export from const let var " +
        "function async await yield this super null undefined true false typeof instanceof in of void delete static public private protected interface type enum " +
        "implements package struct func fn impl trait mut pub use mod match val fun object when go defer chan map range int float double char bool string long short " +
        "unsigned final override namespace using as is nil self").split(' ').toSet()
    private val langs = mapOf(
        "c" to Lang(cLike, listOf("//"), listOf("/*" to "*/"), listOf("\"", "'", "`")),
        "py" to Lang(("def class return if elif else for while in not and or is import from as with try except finally raise pass break continue lambda yield " +
            "async await global nonlocal None True False self del assert match case").split(' ').toSet(), listOf("#"), str = listOf("\"\"\"", "'''", "\"", "'")),
        "sh" to Lang("if then else elif fi for while do done case esac in function return export local echo exit set unset source cd readonly".split(' ').toSet(),
            listOf("#"), str = listOf("\"", "'")),
        "yaml" to Lang(setOf("true", "false", "null", "yes", "no", "on", "off"), listOf("#"), str = listOf("\"", "'")),
        "sql" to Lang(("select from where and or not insert into values update set delete create table index drop alter join left right inner outer on group by " +
            "order limit as null is in primary key distinct having union case when then else end").split(' ').toSet(), listOf("--"), listOf("/*" to "*/"), listOf("'", "\"")),
        "css" to Lang(setOf("important", "inherit", "initial", "none", "auto"), block = listOf("/*" to "*/"), str = listOf("\"", "'")),
        "json" to Lang(setOf("true", "false", "null"), str = listOf("\"")),
        "markup" to Lang(emptySet(), block = listOf("<!--" to "-->"), str = listOf("\"", "'"), markup = true),
    )
    private val ext = buildMap {
        "js mjs cjs jsx ts tsx java kt kts swift go rs c h cpp cc hpp cs scala dart php javascript typescript kotlin rust golang csharp".split(' ').forEach { put(it, "c") }
        "py python rb ruby r".split(' ').forEach { put(it, "py") }
        "sh bash zsh shell console".split(' ').forEach { put(it, "sh") }
        "yaml yml toml ini conf env".split(' ').forEach { put(it, "yaml") }
        put("sql", "sql"); "css scss less".split(' ').forEach { put(it, "css") }
        put("json", "json"); put("jsonc", "json"); "xml html htm svg vue".split(' ').forEach { put(it, "markup") }
    }
    /** 预览里按代码视图显示的后缀（log 只等宽不上色） */
    private val codeExt = ("js mjs cjs jsx ts tsx java kt kts swift go rs c h cpp cc hpp cs scala dart php py rb r sh bash zsh yaml yml toml ini conf env sql " +
        "css scss less xml vue log").split(' ').toSet()

    fun isCode(e: String) = e.lowercase() in codeExt
    fun langOf(e: String?): String = ext[(e ?: "").lowercase()] ?: ""

    enum class K { Kw, Str, Com, Num, Fn, Tag, Attr }
    data class Tok(val start: Int, val end: Int, val k: K)

    fun tokens(code: String, lang: String): List<Tok> {
        val l = langs[lang] ?: return emptyList()
        val out = mutableListOf<Tok>()
        val n = code.length
        var i = 0
        fun at(s: String) = code.startsWith(s, i)
        fun nextNonSpaceIsColon(j: Int): Boolean { var k = j; while (k < n && (code[k] == ' ' || code[k] == '\t')) k++; return k < n && code[k] == ':' }
        while (i < n) {
            val ch = code[i]
            val lc = l.line.firstOrNull { at(it) }
            if (lc != null && !(lang == "sh" && i > 0 && !code[i - 1].isWhitespace())) {
                val e = code.indexOf('\n', i).let { if (it < 0) n else it }; out += Tok(i, e, K.Com); i = e; continue
            }
            val bc = l.block.firstOrNull { at(it.first) }
            if (bc != null) {
                val e = code.indexOf(bc.second, i + bc.first.length).let { if (it < 0) n else it + bc.second.length }; out += Tok(i, e, K.Com); i = e; continue
            }
            if (l.markup) {
                if (ch == '<' && i + 1 < n && (code[i + 1].isLetter() || code[i + 1] in "/!?")) {
                    var j = i + 1; if (j < n && code[j] in "/!?") j++
                    while (j < n && (code[j].isLetterOrDigit() || code[j] in ":-_")) j++
                    out += Tok(i, j, K.Tag); i = j
                    while (i < n && code[i] != '>') {
                        val c = code[i]
                        when {
                            c == '"' || c == '\'' -> { val e = code.indexOf(c, i + 1).let { if (it < 0) n else it + 1 }; out += Tok(i, e, K.Str); i = e }
                            c.isLetterOrDigit() || c in ":-_" -> { var e = i; while (e < n && (code[e].isLetterOrDigit() || code[e] in ":-_")) e++; out += Tok(i, e, K.Attr); i = e }
                            else -> i++
                        }
                    }
                    if (i < n) { out += Tok(i, i + 1, K.Tag); i++ }
                } else i = code.indexOf('<', i + 1).let { if (it < 0) n else it }
                continue
            }
            val q = l.str.firstOrNull { at(it) }
            if (q != null) {
                var j = i + q.length
                while (j < n && !code.startsWith(q, j)) { if (code[j] == '\\') j++; if (q.length == 1 && q != "`" && j < n && code[j] == '\n') break; j++ }
                j = minOf(n, j + if (code.startsWith(q, j)) q.length else 0)
                out += Tok(i, j, if ((lang == "json" || lang == "yaml") && nextNonSpaceIsColon(j)) K.Attr else K.Str); i = j; continue
            }
            if (ch.isDigit() && (i == 0 || !(code[i - 1].isLetterOrDigit() || code[i - 1] == '_' || code[i - 1] == '$'))) {
                var j = i + 1; while (j < n && (code[j].isLetterOrDigit() || code[j] == '.' || code[j] == '_')) j++
                out += Tok(i, j, K.Num); i = j; continue
            }
            if (ch.isLetter() || ch == '_' || ch == '$' || ch == '@') {
                var j = i + 1; while (j < n && (code[j].isLetterOrDigit() || code[j] == '_' || code[j] == '$')) j++
                val w = code.substring(i, j)
                val k = when {
                    lang == "yaml" && nextNonSpaceIsColon(j) -> K.Attr
                    (if (lang == "sql") w.lowercase() else w) in l.kw -> K.Kw
                    j < n && code[j] == '(' && lang != "css" -> K.Fn
                    else -> null
                }
                if (k != null) out += Tok(i, j, k)
                i = j; continue
            }
            i++
        }
        return out
    }

    val bg = Muse.fileBg
    val fg = Muse.text
    private fun color(k: K): Color = when (k) {
        K.Kw -> Color(0xFF8A3925)
        K.Str -> Color(0xFF36633B)
        K.Com -> Color(0xFF79604C)
        K.Num -> Color(0xFF995008)
        K.Fn -> Color(0xFF26605B)
        K.Tag -> Color(0xFFA32D36)
        K.Attr -> Color(0xFF794F16)
    }

    fun annotate(code: String, lang: String): AnnotatedString = buildAnnotatedString {
        append(code)
        for (t in tokens(code, lang)) addStyle(SpanStyle(color = color(t.k), fontStyle = if (t.k == K.Com) FontStyle.Italic else null), t.start, t.end)
    }
}
