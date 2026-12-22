// 任务理解（docs/design/intent.md、CONTRACT「任务理解」）：Brief 解析、「改一下」只带改过的字段、输入框「优化」何时可点与撤销何时有效。
// 与 web/src/lib/brief.ts 同一套规则；不依赖 Compose，BriefLogicTest 覆盖。
package dev.yoli.pam.ui

import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.text
import kotlinx.serialization.json.JsonObject

data class Assumption(val item: String, val default: String)

data class Brief(
    val kind: String, val goal: String,
    val deliverables: List<String>, val acceptance: List<String>, val constraints: List<String>,
    val assumptions: List<Assumption>, val question: String?, val byUser: Boolean,
)

data class BriefEdit(val goal: String, val defaults: List<String>, val note: String)

object BriefLogic {
    fun parse(o: JsonObject?): Brief? {
        val goal = o?.str("goal")?.takeIf { it.isNotBlank() } ?: return null
        fun list(k: String) = o.arr(k).map { it.text() }.filter { it.isNotBlank() }
        return Brief(
            kind = o.str("kind") ?: "other", goal = goal,
            deliverables = list("deliverables"), acceptance = list("acceptance"), constraints = list("constraints"),
            assumptions = o.objs("assumptions").mapNotNull { a -> a.str("item")?.let { Assumption(it, a.str("default").orEmpty()) } },
            question = o.str("question")?.takeIf { it.isNotBlank() }, byUser = o.str("by") == "user",
        )
    }

    fun editOf(b: Brief) = BriefEdit(b.goal, b.assumptions.map { it.default }, "")

    /** brief.revise 的参数：只带改过的；什么都没改返回 null（「按这个重新来」不可点） */
    fun revisePatch(b: Brief, e: BriefEdit): JsonObject? {
        val p = mutableListOf<Pair<String, Any?>>()
        val goal = e.goal.trim()
        if (goal.isNotEmpty() && goal != b.goal) p += "goal" to goal
        val asm = b.assumptions.mapIndexed { i, a -> Assumption(a.item, e.defaults.getOrNull(i)?.trim()?.ifEmpty { null } ?: a.default) }
        if (asm.zip(b.assumptions).any { (x, y) -> x.default != y.default })
            p += "assumptions" to asm.map { jsonOf("item" to it.item, "default" to it.default) }
        val note = e.note.trim()
        if (note.isNotEmpty()) p += "note" to note
        return if (p.isEmpty()) null else jsonOf(*p.toTypedArray())
    }
}
