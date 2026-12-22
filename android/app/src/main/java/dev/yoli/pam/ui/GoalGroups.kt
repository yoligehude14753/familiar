// 目标页按项目分组（CONTRACT goals.list 的 under / groups，docs/design/work-graph.md）：归得出项目的目标按整条链分成几段，
// 归不出的原样留着（不放进「其它」一类的组）；组名能改（goals.group.rename），目标能放到别的项目、新起一个或不放进任何项目（goals.group.move）。
// 逻辑在 GoalGroupLogic（纯函数，GoalGroupLogicTest），两个对话框在下面；GoalsScreen 只负责摆放。
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.RadioButtonDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

object GoalGroupLogic {
    data class Ref(val id: String, val name: String)
    data class Section(val key: String, val chain: List<Ref>, val goals: List<JsonObject>)

    /** 「放到哪个项目」里「新的项目」那一项 */
    const val NEW = "+new"

    /** 一个目标的整条链（从大到小）；没归过是空 */
    fun chain(goal: JsonObject): List<Ref> = goal.objs("under").mapNotNull { n ->
        val id = n.str("node_id"); val name = n.str("name")
        if (id.isNullOrEmpty() || name.isNullOrEmpty()) null else Ref(id, ShownPath.label(name)) // 旧 Core 的链里可能还是本机路径
    }

    /** 整条链写成一行；「›」和后面的名字之间不折行，放不下时在「›」前折 */
    fun chainText(names: List<String>): String = names.joinToString(" ›\u00A0")

    /** 按整条链分段：同一条链的目标在一段里（段内保持传进来的顺序），同一件大事下面的几段挨着；归不出的留在 second 里、顺序不变 */
    fun split(goals: List<JsonObject>): Pair<List<Section>, List<JsonObject>> {
        val by = LinkedHashMap<String, Pair<List<Ref>, MutableList<JsonObject>>>()
        val rest = ArrayList<JsonObject>()
        for (g in goals) {
            val c = chain(g)
            if (c.isEmpty()) { rest.add(g); continue }
            by.getOrPut(c.joinToString("/") { it.id }) { c to ArrayList() }.second.add(g)
        }
        val sections = by.map { (k, v) -> Section(k, v.first, v.second) }.sortedWith { a, b ->
            val x = a.chain.map { it.name }; val y = b.chain.map { it.name }
            val i = x.indices.firstOrNull { it < y.size && x[it] != y[it] }
            when {
                i != null -> x[i].compareTo(y[i])
                x.size != y.size -> x.size - y.size
                else -> a.key.compareTo(b.key)
            }
        }
        return sections to rest
    }

    /** 目标页上对应这个 key 的是第几组：正好是它，或者它下面的第一组（这一层自己没有直接挂着的目标时）；没有是 -1 */
    fun sectionFor(keys: List<String>, key: String?): Int =
        if (key.isNullOrEmpty()) -1 else keys.indexOf(key).takeIf { it >= 0 } ?: keys.indexOfFirst { it.startsWith("$key/") }

    /** 这个目标现在放在哪个项目（最里面那一层）；没归过是空串 */
    fun current(goal: JsonObject): String = chain(goal).lastOrNull()?.id ?: ""

    /** goals.list 的 groups 里一项的整条路径 */
    fun path(group: JsonObject): List<String> = group.arr("path").mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content }
        .ifEmpty { listOfNotNull(group.str("name")) }

    /** 选中的那一项 → goals.group.move 的参数；新项目没填名字返回 null（不发请求） */
    fun moveParams(goalId: String, pick: String, newName: String): JsonObject? = when {
        pick == NEW -> newName.trim().takeIf { it.isNotEmpty() }?.let { jsonOf("goal_id" to goalId, "name" to it) }
        pick.isNotEmpty() -> jsonOf("goal_id" to goalId, "node_id" to pick)
        else -> jsonOf("goal_id" to goalId)
    }

    /** 改名对话框里改过的那几层：(node_id, 新名字)；没改、改成空的不算 */
    fun renames(chain: List<Ref>, names: List<String>): List<Pair<String, String>> =
        chain.mapIndexedNotNull { i, n -> names.getOrNull(i)?.trim()?.takeIf { it.isNotEmpty() && it != n.name }?.let { n.id to it } }
}

/** 一个分组的整条链，每一层一个输入框；改过的那几层各发一次改名。改成和另一个项目一样的名字 = 两个并成一个 */
@Composable
fun RenameGroupDialog(chain: List<GoalGroupLogic.Ref>, onDismiss: () -> Unit, onDone: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val names = remember(chain) { mutableStateListOf<String>().apply { addAll(chain.map { it.name }) } }
    var busy by remember { mutableStateOf(false) }
    val can = !busy && names.none { it.isBlank() }
    fun submit() {
        if (!can) return
        val todo = GoalGroupLogic.renames(chain, names)
        if (todo.isEmpty()) { onDismiss(); return }
        busy = true
        scope.launch {
            try {
                var merged = false
                for ((id, name) in todo) merged = (g.client.request("goals.group.rename", jsonOf("node_id" to id, "name" to name)).bool("merged") == true) || merged
                if (merged) snack.show(tr(R.string.gg_merged))
                onDone(); onDismiss()
            } catch (e: CancellationException) { throw e } catch (_: Exception) { snack.show(tr(R.string.gg_rename_failed)); busy = false }
        }
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(tr(R.string.gg_rename_title), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                chain.forEachIndexed { i, _ ->
                    OutlinedTextField(names[i], { if (it.length <= 40) names[i] = it }, Modifier.fillMaxWidth(), singleLine = true, textStyle = MuseType.body,
                        keyboardOptions = KeyboardOptions(imeAction = if (i == chain.lastIndex) ImeAction.Done else ImeAction.Next))
                }
                Text(tr(R.string.gg_rename_hint), style = MuseType.caption, color = Muse.textSecondary)
            }
        },
        confirmButton = { TextButton({ submit() }, enabled = can) { Text(tr(R.string.save), color = if (can) Muse.accent else Muse.textTertiary) } },
        dismissButton = { TextButton(onDismiss) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}

/** 把一个目标放到现有的项目、新起一个项目，或者不放进任何项目 */
@Composable
fun MoveGoalDialog(goal: JsonObject, groups: List<JsonObject>, onDismiss: () -> Unit, onDone: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val id = goal.str("goal_id") ?: return
    val cur = remember(goal) { GoalGroupLogic.current(goal) }
    var pick by remember(goal) { mutableStateOf(cur) }
    var name by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val params = GoalGroupLogic.moveParams(id, pick, name)
    val can = !busy && params != null
    fun submit() {
        val p = params ?: return
        if (busy) return
        if (pick == cur) { onDismiss(); return }
        busy = true
        scope.launch {
            try { g.client.request("goals.group.move", p); onDone(); onDismiss() }
            catch (e: CancellationException) { throw e } catch (_: Exception) { snack.show(tr(R.string.gg_move_failed)); busy = false }
        }
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(tr(R.string.gg_move_title_fmt, goal.str("title") ?: ""), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()).selectableGroup()) {
                val opt: @Composable (String, String) -> Unit = { key, label ->
                    Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).selectable(selected = pick == key, role = Role.RadioButton) { pick = key }, verticalAlignment = Alignment.CenterVertically) {
                        RadioButton(pick == key, null, colors = RadioButtonDefaults.colors(selectedColor = Muse.accent, unselectedColor = Muse.textTertiary))
                        Text(label, style = MuseType.body, modifier = Modifier.padding(start = 8.dp))
                    }
                }
                groups.forEach { x -> x.str("node_id")?.let { nid -> opt(nid, GoalGroupLogic.chainText(GoalGroupLogic.path(x))) } }
                opt("", tr(R.string.gg_none))
                opt(GoalGroupLogic.NEW, tr(R.string.gg_new))
                if (pick == GoalGroupLogic.NEW) OutlinedTextField(name, { if (it.length <= 40) name = it }, Modifier.fillMaxWidth().padding(top = 4.dp), singleLine = true, textStyle = MuseType.body,
                    placeholder = { Text(tr(R.string.gg_new_name), style = MuseType.body, color = Muse.textTertiary) })
                Text(tr(R.string.gg_move_hint), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(top = 8.dp))
            }
        },
        confirmButton = { TextButton({ submit() }, enabled = can) { Text(tr(R.string.done), color = if (can) Muse.accent else Muse.textTertiary) } },
        dismissButton = { TextButton(onDismiss) { Text(tr(R.string.cancel), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}
