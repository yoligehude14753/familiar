// 关掉无限制模式时收回授权的持久日志：收回要好几步，其中 `pm revoke` 运行时权限会让系统当场杀掉 Familiar 进程，所以整份计划先落盘，每步做完就更新，
// 进程被杀后下次启动从这里接着做，最后给出完整的「还要你自己关」清单，全部做完才删。
// 状态机：先逐条做不杀进程的步骤（stepwise），再把会杀进程的 `pm revoke` 合成一条交给 shell 助手跑（batch，先记 batchStarted 再跑），
// 最后回读 batch 各条。已经做完的步骤不重做；batch 跑过一次（batchStarted）就再也不重跑，重启后只回读，免得反复杀进程。
// 纯逻辑，测试：android/app/src/test/java/dev/yoli/pam/hands/shell/RevokeJournalTest.kt
package dev.yoli.pam.hands.shell

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put

data class RevokeJournal(val steps: List<Step>, val manual: List<String>, val batchStarted: Boolean = false) {
    enum class Status { Pending, Done, Failed }

    /** 收回一个单元。[command] 是反向命令（无障碍是 [GrantLedger.A11Y_DROP] 记号）；[kills] = `pm revoke`，会杀进程，放进最后那一条 */
    data class Step(val unit: GrantUnit, val command: String, val kills: Boolean, val status: Status = Status.Pending)

    sealed interface Action {
        data class RunStep(val index: Int) : Action
        /** [indices] 是 batch 里各步在 [steps] 中的位置；[command] 是合成的那一条 */
        data class RunBatch(val indices: List<Int>, val command: String) : Action
        data class ReadbackBatch(val indices: List<Int>) : Action
        data class Finish(val leftovers: List<String>) : Action
    }

    /** 下一步该做什么 */
    fun next(): Action {
        val stepwise = steps.indexOfFirst { !it.kills && it.status == Status.Pending }
        if (stepwise >= 0) return Action.RunStep(stepwise)
        val batch = steps.indices.filter { steps[it].kills && steps[it].status == Status.Pending }
        return when {
            batch.isEmpty() -> Action.Finish(leftovers())
            batchStarted -> Action.ReadbackBatch(batch)
            else -> Action.RunBatch(batch, batch.joinToString(" ; ") { steps[it].command })
        }
    }

    fun withStatus(index: Int, done: Boolean): RevokeJournal =
        copy(steps = steps.mapIndexed { i, s -> if (i == index) s.copy(status = if (done) Status.Done else Status.Failed) else s })

    fun withBatchStarted(): RevokeJournal = copy(batchStarted = true)

    /** 要用户自己关的行：一开始就收不了的，加上收了没收掉的；按出现顺序去重 */
    fun leftovers(): List<String> = (manual + steps.filter { it.status == Status.Failed }.map { it.unit.item }).distinct()

    /**
     * 进程被杀、重新启动后接着做之前先对一遍系统此刻的状态（[onNow]：这个单元现在开没开，读不到为 null）：
     * 还没记完成、其实已经关了的直接记完成（不重做）；batch 已经跑过的，还没关的记失败（不再重跑，留给用户）。没跑完的 stepwise 留着重试。
     */
    fun resumed(onNow: (GrantUnit) -> Boolean?): RevokeJournal = copy(steps = steps.map { s ->
        if (s.status != Status.Pending) s
        else when {
            onNow(s.unit) == false -> s.copy(status = Status.Done)
            s.kills && batchStarted -> s.copy(status = Status.Failed)
            else -> s
        }
    })

    /** 没有 shell 时还要跑命令的步骤都做不了：记失败、列给用户。batch 已经跑过、只等回读的不算，回读不要 shell */
    fun withoutShell(): RevokeJournal = copy(steps = steps.map {
        val needsCommand = it.status == Status.Pending && !(it.kills && batchStarted)
        if (needsCommand) it.copy(status = Status.Failed) else it
    })

    fun encode(): String = buildJsonObject {
        put("v", 1)
        put("batchStarted", batchStarted)
        put("manual", buildJsonArray { manual.forEach { add(JsonPrimitive(it)) } })
        put("steps", buildJsonArray {
            steps.forEach { s ->
                add(buildJsonObject {
                    put("item", s.unit.item); put("grant", s.unit.grant); put("command", s.command); put("kills", s.kills); put("status", s.status.name)
                })
            }
        })
    }.toString()

    companion object {
        /**
         * 从账上要收回的条目（[entries]）和此刻的状态（[onNow]）定计划。[keptItems] 不碰（不是权限）；此刻已经关着的只清账；
         * 没有 shell、没有反向命令、不确定是不是 Familiar 开的（certain=false）、还开着或读不到的，列给用户自己关；其余逐单元收回。
         */
        fun plan(entries: Collection<LedgerEntry>, onNow: Map<GrantUnit, Boolean?>, shell: Boolean, keptItems: Set<String>): RevokeJournal {
            val manual = mutableListOf<String>()
            val steps = mutableListOf<Step>()
            for (entry in entries) {
                val unit = entry.unit
                if (unit.item in keptItems || onNow[unit] == false) continue
                val command = unit.revoke
                if (!shell || command == null || !entry.certain) manual += unit.item
                else steps += Step(unit, command, kills = command.startsWith("pm revoke "))
            }
            return RevokeJournal(steps, manual.distinct())
        }

        /** 读不懂的（坏数据、以后的新格式）为 null：调用方当成没有日志，旧账已经清过，不会重复收 */
        fun decode(raw: String?): RevokeJournal? = runCatching {
            val root = Json.parseToJsonElement(raw ?: return null).jsonObject
            if (root["v"]?.jsonPrimitive?.content != "1") return null
            val steps = root.getValue("steps").jsonArray.map { element ->
                val o: JsonObject = element.jsonObject
                fun str(key: String) = o.getValue(key).jsonPrimitive.content
                Step(GrantUnit(str("item"), str("grant")), str("command"), o.getValue("kills").jsonPrimitive.boolean, Status.valueOf(str("status")))
            }
            val manual = (root["manual"] as? JsonArray).orEmpty().map { it.jsonPrimitive.content }
            RevokeJournal(steps, manual, root["batchStarted"]?.jsonPrimitive?.boolean == true)
        }.getOrNull()
    }
}
