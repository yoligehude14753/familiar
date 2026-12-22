package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.net.Uploads
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.JsonObject

@Composable
internal fun InspirationMaterials(vm: InspirationViewModel, catalogId: String, prerequisites: List<JsonObject>, onSetup: (String) -> Unit, onBindings: (Map<String, String>) -> Unit = {}) {
    val graph = LocalGraph.current
    val snack = LocalSnack.current
    val drafts by Uploads.drafts.collectAsStateWithLifecycle()
    val account = graph.store.session()?.let { "${it.corePub.ifBlank { it.coreUrl }}:${it.ownerId}" }.orEmpty()
    fun uploadKey(prerequisite: String) = "inspiration:$account:$catalogId:$prerequisite"
    var picking by remember(catalogId) { mutableStateOf<String?>(null) }
    // 素材上传：文档选择器为主，没响应自动降级；都不通弹「系统文件选择器没响应」（ui/PickResilience.kt）
    val pick = rememberPicker(
        imageOnly = false, multiple = false, mime = arrayOf("*/*"),
        onPicked = { us ->
            val prerequisite = picking
            val uri = us.firstOrNull()
            if (uri != null && prerequisite != null) {
                val key = uploadKey(prerequisite)
                Uploads.discard(key)
                Uploads.add(graph, key, listOf(uri), snack::show)
            }
            picking = null
        },
        onCancel = { picking = null },
        onNotice = { n -> n.show(snack) },
    )
    val materials = prerequisites.filter { it.str("type") == "material" }
    val bindings = materials.mapNotNull { prerequisite ->
        val id = prerequisite.str("id") ?: return@mapNotNull null
        val file = drafts[uploadKey(id)]?.lastOrNull()?.takeIf { it.status == Uploads.Status.Done }?.att
        file?.fileId?.let { id to it }
    }.toMap()
    androidx.compose.runtime.LaunchedEffect(bindings) { onBindings(bindings) }
    MuseCard {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(tr(R.string.insp_mat_title), style = MuseType.cardTitle)
            Text(tr(R.string.insp_mat_note), style = MuseType.caption, color = Muse.textSecondary)
            materials.forEach { prerequisite ->
                val id = prerequisite.str("id") ?: return@forEach
                val key = uploadKey(id)
                val file = drafts[key]?.lastOrNull()
                Text(prerequisite.str("description") ?: id, style = MuseType.body)
                prerequisite.arr("accepts").takeIf { it.isNotEmpty() }?.let { Text(tr(R.string.insp_mat_format_fmt, it.joinToString(tr(R.string.insp_list_sep)) { value -> value.toString().trim('"') }), style = MuseType.caption, color = Muse.textSecondary) }
                if (file != null) {
                    val state = tr(when (file.status) { Uploads.Status.Done -> R.string.insp_up_done; Uploads.Status.Error -> R.string.insp_up_error; Uploads.Status.Waiting -> R.string.insp_up_waiting; else -> R.string.insp_up_progress })
                    Text(tr(R.string.insp_file_status_fmt, file.name, state), style = MuseType.caption)
                    if (file.status == Uploads.Status.Error) Pill(tr(R.string.insp_retry_upload), { Uploads.retry(graph, key, file.id) })
                }
                Pill(tr(if (file == null) R.string.insp_pick else R.string.insp_replace), { picking = id; pick.launch() }, Modifier.fillMaxWidth())
            }
            Pill(tr(R.string.insp_check), { vm.checkUser(catalogId, bindings) }, Modifier.fillMaxWidth(), enabled = vm.busy["readiness:$catalogId"] != true)
            vm.userReadiness?.let { readiness ->
                Text(tr(if (readiness.bool("ready") == true) R.string.insp_ready else R.string.insp_not_ready), style = MuseType.body)
                readiness.objs("blockers").forEach { blocker ->
                    Text(blocker.str("message") ?: blocker.str("code").orEmpty(), style = MuseType.body, color = Muse.textSecondary)
                    blocker.str("setup")?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.caption) }
                    when (blocker.str("type")) {
                        "connection" -> Pill(tr(R.string.insp_manage_conn), { onSetup("connectors") })
                        "device" -> Pill(tr(R.string.insp_check_device), { onSetup("devices") })
                    }
                }
            }
        }
    }
}
