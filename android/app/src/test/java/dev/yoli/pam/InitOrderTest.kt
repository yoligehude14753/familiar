// 类里 init 块先于它引用的属性声明 → 属性还是 null / 默认值（0.4.0.1 冷启动崩溃的同一类问题）。
// 扫 app/src/main 全部 Kotlin：每个类体级 init 块，沿着同文件里的函数调用（传递）能碰到的属性，不能声明在这个 init 之后。
// 已审过的例外写在 REVIEWED，写明为什么安全。
package dev.yoli.pam

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class InitOrderTest {
    private val propRe = Regex("""^(\s*)(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:private|internal|protected|public|lateinit|override|const)\s+)*(?:val|var)\s+(\w+)""")
    private val initRe = Regex("""^(\s*)init\s*\{""")
    private val funRe = Regex("""^(\s*)(?:(?:private|internal|protected|public|override|suspend|inline)\s+)*fun\s+(?:<[^>]*>\s*)?(?:\w+\.)?(\w+)\s*\(""")

    /** 文件:属性名 → 为什么安全（init 里只在异步（IO / 事件回调）路径上才碰到它，或已确认不会被同步读到） */
    private val REVIEWED = mapOf(
        // init 里同步执行的只有 deleteSharedPreferences / restoreCached（IO 协程）/ 收集连接状态 / startWatchdog；Connected 时同步触达的 refreshAll、flushReact
        // 只碰 init 之前声明的 reactPending / reactQueued，loadSessions / loadHistory / loadApprovals 都先挂起在 client.request 上，恢复时构造早已结束。
        // 后面声明的 _archived / reloadJob / stopMarked / goneApprovals 只在事件回调和用户操作里读。（2026-11-20 逐个读过）
        "ChatViewModel.kt" to "reviewed",
    )

    private fun mainRoot(): File {
        var d: File? = File("").absoluteFile
        while (d != null) {
            val c = File(d, "src/main/java/dev/yoli/pam"); if (c.isDirectory) return c
            val c2 = File(d, "app/src/main/java/dev/yoli/pam"); if (c2.isDirectory) return c2
            d = d.parentFile
        }
        error("找不到 app/src/main/java")
    }

    /** 从第 [start] 行（含）起、缩进为 [ind] 的块到闭合 } 的行号 */
    private fun blockEnd(L: List<String>, start: Int, ind: String): Int {
        val l = L[start]
        if (l.count { it == '{' } == l.count { it == '}' } && l.contains('{')) return start // 单行块
        var j = start + 1
        while (j < L.size && !L[j].startsWith("$ind}")) j++
        return j
    }

    fun violations(name: String, text: String): List<String> {
        val L = text.split("\n")
        val out = mutableListOf<String>()
        // 同文件函数体：名 → 文本（同名重载合并）
        val funs = HashMap<String, StringBuilder>()
        for (i in L.indices) {
            val m = funRe.find(L[i]) ?: continue
            val end = if (L[i].contains("{")) blockEnd(L, i, m.groupValues[1]) else i
            funs.getOrPut(m.groupValues[2]) { StringBuilder() }.append(L.subList(i, minOf(end + 1, L.size)).joinToString("\n")).append('\n')
        }
        for (i in L.indices) {
            val im = initRe.find(L[i]) ?: continue
            val ind = im.groupValues[1]
            if (ind.length < 4) continue // 顶层写法（如 RpcException 的 init 误扫到文件级）不是类体级，缩进不足 4 的跳过
            val end = blockEnd(L, i, ind)
            // 同一缩进、同一个类体里 init 之后声明的属性（遇到缩进更浅的非空行 = 类结束）
            val later = LinkedHashMap<String, Int>()
            var k = end + 1
            while (k < L.size) {
                if (L[k].isNotBlank() && !L[k].startsWith(ind)) break
                val pm = propRe.find(L[k])
                if (pm != null && pm.groupValues[1] == ind && !L[k].contains(" by lazy")) later.putIfAbsent(pm.groupValues[2], k + 1)
                k++
            }
            if (later.isEmpty()) continue
            // init 体 + 传递可达的同文件函数体
            val seen = HashSet<String>()
            val todo = ArrayDeque<String>()
            val reach = StringBuilder(L.subList(i, end + 1).joinToString("\n"))
            fun scan(t: String) { Regex("""\b(\w+)\s*[({]|::(\w+)""").findAll(t).forEach { m -> val n = m.groupValues[1].ifEmpty { m.groupValues[2] }; if (n in funs && seen.add(n)) todo.add(n) } }
            scan(reach.toString())
            while (todo.isNotEmpty()) { val n = todo.removeFirst(); val b = funs.getValue(n).toString(); reach.append('\n').append(b); scan(b) }
            val r = reach.toString()
            for ((p, line) in later) {
                if (Regex("""(?<![\w.])$p\b""").containsMatchIn(r) && name !in REVIEWED) out += "$name:$p（init 在第 ${i + 1} 行，属性声明在第 $line 行）"
            }
        }
        return out
    }

    @Test fun noInitBlockTouchesAPropertyDeclaredAfterIt() {
        val bad = mainRoot().walkTopDown().filter { it.extension == "kt" }
            .flatMap { f -> violations(f.name, f.readText()).asSequence() }.toList()
        assertEquals("init 先于它会读到的属性声明（把属性挪到 init 之前）：\n" + bad.joinToString("\n"), emptyList<String>(), bad)
    }

    @Test fun detectorFlagsTheColdStartShape() {
        val src = """
            class Vm {
                init { scope.launch { reload() } }
                private val gate = Gate()
                fun reload() { if (!gate.begin()) return }
            }
        """.trimIndent()
        assertTrue(violations("Vm.kt", src).any { "gate" in it })
        val ok = src.lines().let { l -> (listOf(l[0], l[2], l[1]) + l.drop(3)).joinToString("\n") }
        assertTrue(violations("Vm.kt", ok).isEmpty())
    }
}
