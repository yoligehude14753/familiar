package dev.yoli.pam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** Android 正则兼容的静态检查。
 *  背景：0.3.9.83 的 GoalViewLogic 写了 Regex("(?U)\\s+")，JVM 单测能过，真机（Android 的 ICU 正则）类初始化抛异常，点「目标」页闪退。
 *  JVM 单测跑不出两个引擎的差异，所以这里不编译正则，只扫 src/main 等非测试源码的文本：出现已知不兼容写法就红。
 *  规则：内联标志只许 i m s x（(?U) (?u) (?d) (?c) 都不行）；不用命名分组、原子组、占有量词、\h \R \X \k<name> \N{…}、UNICODE_CHARACTER_CLASS / CANON_EQ；
 *  \p{…} 只用通用类别（L N Nd Z Lu Ll …）和 POSIX 名（Cntrl Alpha …），不用 Is* / In* / java* 这类引擎各有各的属性名；要认 Unicode 空白就像 GoalViewLogic.SPACES 那样显式列出码点。 */
class RegexCompatTest {
    private val root: File = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "android/app/src/main").isDirectory }
    private val srcDirs = listOf("main", "cn", "global").map { File(root, "android/app/src/$it/java") }.filter { it.isDirectory }

    private data class Rule(val name: String, val re: Regex, val onlyInRegexLiteral: Boolean = false, val stripClasses: Boolean = false)

    private val rules = listOf(
        // 内联标志另行检查（见 badFlags）；(?:  (?=  (?!  (?<=  (?<! 不是标志
        Rule("命名分组 (?<name>…) / (?P<name>…)（旧 API 不支持）", Regex("""\(\?P?<[A-Za-z]""")),
        Rule("原子组 (?>…)", Regex("""\(\?>""")),
        Rule("UNICODE_CHARACTER_CLASS / CANON_EQ", Regex("""UNICODE_CHARACTER_CLASS|CANON_EQ""")),
        Rule("\\p{…} 用了引擎相关的属性名（Is* / In* / java*）", Regex("""\\{1,2}[pP]\{(?:Is|In|java)[A-Za-z_]*\}""")),
        Rule("\\p{…} 属性名不在通用类别 / POSIX 白名单里", Regex("""\\{1,2}[pP]\{(?!(?:[A-Z][a-z]?|Cntrl|Alpha|Digit|Alnum|Punct|Space|Upper|Lower|Graph|Print|Blank|XDigit|ASCII)\})[^}]*\}""")),
        Rule("占有量词 *+ ++ ?+ }+", Regex("""(?:[*+?]|\{\d+(?:,\d*)?})\+"""), onlyInRegexLiteral = true, stripClasses = true),
        Rule("\\h \\R \\X \\k<name> \\N{…} \\G", Regex("""\\{1,2}(?:[hRXG]|k<|N\{)"""), onlyInRegexLiteral = true),
    )

    private val inlineFlag = Regex("""\(\?([a-zA-Z-]+)[):]""")
    private val literal = Regex("""(?:Regex|Pattern\.compile|toRegex)\(\s*(?:\""\"(.*?)\""\"|"((?:[^"\\]|\\.)*)")""", RegexOption.DOT_MATCHES_ALL)

    /** 去掉整行注释（// … 和 /* … */ 的行，不碰行内字符串里的 //） */
    private fun codeOnly(text: String): String {
        var inBlock = false
        return text.lines().joinToString("\n") { line ->
            val t = line.trim()
            when {
                inBlock -> { if (t.contains("*/")) inBlock = false; "" }
                t.startsWith("//") -> ""
                t.startsWith("/*") -> { if (!t.contains("*/")) inBlock = true; "" }
                t.startsWith("*") -> ""
                else -> line
            }
        }
    }

    /** 去掉转义对（\\* \\+ …）和字符类 […]，剩下的 *+ ++ ?+ }+ 才是真占有量词（[-*+] 里的 *+ 不是） */
    private fun plain(l: String) = l.replace(Regex("""\\{1,2}."""), "E").replace(Regex("""\[(?:[^\]])*]"""), "C")

    private fun violations(name: String, text: String): List<String> {
        val code = codeOnly(text)
        val literals = literal.findAll(code).map { (it.groups[1] ?: it.groups[2])!!.value }.toList()
        val out = mutableListOf<String>()
        inlineFlag.findAll(code).forEach { m -> if (m.groupValues[1].any { it !in "imsx-" }) out += "$name: 内联标志只许 i m s x（(?U) 等在 Android 上编译失败）→ ${m.value}" }
        for (r in rules) {
            val hits = if (r.onlyInRegexLiteral) literals.map { if (r.stripClasses) plain(it) else it }.flatMap { l -> r.re.findAll(l).map { it.value }.toList() } else r.re.findAll(code).map { it.value }.toList()
            hits.forEach { out += "$name: ${r.name} → $it" }
        }
        return out
    }

    @Test fun mainSourcesHaveNoKnownIncompatibleRegex() {
        val files = srcDirs.flatMap { d -> d.walkTopDown().filter { it.isFile && (it.extension == "kt" || it.extension == "java") }.toList() }
        assertTrue("没扫到源码，路径不对：$srcDirs", files.size > 100)
        val bad = files.flatMap { violations(it.relativeTo(root).path, it.readText()) }
        assertEquals("这些正则写法在 Android 上编译失败或行为不同，改成显式字符类 / 手写判断：\n" + bad.joinToString("\n"), emptyList<String>(), bad)
    }

    @Test fun goalViewLogicCollapsesEachSupportedWhitespace() {
        val whitespace = listOf(0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x20, 0xA0, 0x1680,
            0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF) + (0x2000..0x200A)
        for (code in whitespace) {
            val space = code.toChar()
            assertEquals("U+${code.toString(16)}", "a b",
                dev.yoli.pam.ui.GoalViewLogic.oneLine("a${space}${space}b", 99.0))
        }
        // 零宽空格不是 JS 的空白字符，不应被悄悄吞掉。
        assertEquals("a\u200Bb", dev.yoli.pam.ui.GoalViewLogic.oneLine("a\u200Bb", 99.0))
    }

    @Test fun spacesCollapseUnicodeWhitespaceLikeWeb() {
        assertEquals("a b c d", dev.yoli.pam.ui.GoalViewLogic.oneLine("  a\u3000\u00A0 b\n\t c\u2003d\uFEFF ", 99.0))
    }

    @Test fun checkerCatchesKnownBadPatterns() {
        fun bad(src: String) = violations("x.kt", src).isNotEmpty()
        assertTrue(bad("""val a = Regex("(?U)\\s+")"""))
        assertTrue(bad("""val a = Regex("(?iu)abc")"""))
        assertTrue(bad("""val a = Regex("(?i-U)abc")"""))
        assertTrue(bad("""val a = Regex("(?<year>\\d{4})")"""))
        assertTrue(bad("""val a = Regex("(?>a+)b")"""))
        assertTrue(bad("""val a = Regex("a++b")"""))
        assertTrue(bad("""val a = Regex("\\p{IsHan}+")"""))
        assertTrue(bad("""val a = Regex("\\p{javaLowerCase}")"""))
        assertTrue(bad("""val a = Regex("\\R")"""))
        assertTrue(bad("""val a = java.util.regex.Pattern.compile("a", Pattern.UNICODE_CHARACTER_CLASS)"""))
        // 常见安全写法不误报
        assertTrue(!bad("""val a = Regex("(?m)^\\s*(?:[-*+]|\\d+\\.)\\s+")"""))
        assertTrue(!bad("""val a = Regex("(?<![A-Za-z0-9_])\\p{L}+(?=\\S)(?<=\\S)(?!x)", RegexOption.IGNORE_CASE)"""))
        assertTrue(!bad("""val a = Regex("[\\p{L}\\p{N}\\s\\p{Z}\\p{Nd}]")"""))
        assertTrue(!bad("// Regex(\"(?U)\\\\s+\") 注释里提到不算"))
    }
}
