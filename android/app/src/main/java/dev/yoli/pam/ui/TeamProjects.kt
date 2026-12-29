// 设置中的团队项目、交付版本和检视结论。
// 从「设置 → 团队项目」进入，或打开成员邀请并确认。
// 依赖已配对的 Core，分别使用 team、project、iteration、review 模块。
package dev.yoli.pam.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.net.JoinLink
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

internal const val TEAM_PROJECTS_PAGE = "team-projects"
private const val PAGE_SIZE = 20

private fun teamTitle(label: String?, id: String): String =
    label?.takeIf { it.isNotBlank() && it != id } ?: tr(R.string.sr_untitled)

private fun fileLabel(path: String?): String =
    path.orEmpty().substringAfterLast('/').substringAfterLast('\\').ifBlank { tr(R.string.sr_untitled) }

@Composable
internal fun TeamProjectsPage(onBack: () -> Unit, onOpen: (String) -> Unit) {
    val snack = LocalSnack.current
    var project by rememberSaveable { mutableStateOf<String?>(null) }
    var iteration by rememberSaveable { mutableStateOf<String?>(null) }
    var projectOffset by rememberSaveable { mutableIntStateOf(0) }
    var versionOffset by rememberSaveable(project) { mutableIntStateOf(0) }
    var revision by remember { mutableIntStateOf(0) }
    // 邀请只在这个页面存活期间保留，不进入 SavedInstanceState 或导航历史。
    var invite by remember { mutableStateOf<String?>(null) }
    val incoming by PendingTeamInvite.collectAsStateWithLifecycle()
    LaunchedEffect(incoming, invite == null) {
        val link = incoming ?: return@LaunchedEffect
        if (invite == null && PendingTeamInvite.compareAndSet(link, null)) invite = link
    }
    fun up() {
        when {
            iteration != null -> iteration = null
            project != null -> project = null
            else -> onBack()
        }
    }
    BackHandler(enabled = project != null) { up() }
    val pid = project
    val iid = iteration
    val title = tr(when {
        iid != null -> R.string.tp_version
        pid != null -> R.string.tp_project
        else -> R.string.tp_title
    })
    key(pid, iid, revision) {
        CenteredSettingsShell(title, ::up, right = {
            TextButton({ revision++ }) { Text(tr(R.string.tp_refresh), color = Muse.accent) }
        }) {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                if (pid == null) {
                    if (LocalModules.current.isOff("team")) FeatureOff("team", onOpen)
                    else Pill(tr(R.string.tp_invite), { invite = "" }, kind = PillKind.Primary)
                    ProjectPages(null, projectOffset, { projectOffset = it }, { project = it }, onOpen)
                } else if (iid == null) {
                    TeamProject(pid, versionOffset, { versionOffset = it }, { iteration = it }, onOpen)
                } else {
                    TeamVersion(pid, iid, onOpen)
                }
            }
        }
    }
    invite?.let { link ->
        TeamJoinDialog(link, onDismiss = { invite = null }) { role ->
            invite = null
            iteration = null
            project = null
            projectOffset = 0
            revision++ // 换身份立即丢弃旧角色下的数据
            snack.show(tr(if (role == "write") R.string.tp_joined_write else R.string.tp_joined_read))
        }
    }
}

@Composable
private fun TeamJoinDialog(link: String, onDismiss: () -> Unit, joined: (String) -> Unit) {
    val client = LocalGraph.current.client
    val scope = rememberCoroutineScope()
    val off = LocalModules.current.isOff("team")
    var input by remember { mutableStateOf(link) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val token = remember(input) {
        val text = input.trim()
        val scheme = text.substringBefore("://")
        if (scheme in JoinLink.ACCEPTED_SCHEMES && text.startsWith("$scheme://invite#")) {
            text.substringAfter('#').takeIf { it.matches(Regex("[A-Za-z0-9_-]+")) }
        } else null
    }
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(tr(R.string.tp_invite), style = MuseType.cardTitle) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(tr(if (off) R.string.tp_team_off else R.string.tp_confirm_note), style = MuseType.body)
                OutlinedTextField(input, { input = it; error = null }, modifier = Modifier.fillMaxWidth(),
                    label = { Text(tr(R.string.tp_link)) }, singleLine = true, enabled = !busy,
                    visualTransformation = PasswordVisualTransformation(), textStyle = MuseType.body)
                val issue = error ?: if (token == null && input.isNotBlank()) tr(R.string.team_invite_incomplete) else null
                if (issue != null) Text(issue, color = Muse.destructive, style = MuseType.body)
            }
        },
        confirmButton = {
            TextButton(enabled = token != null && !busy && !off, onClick = {
                if (busy || token == null) return@TextButton
                busy = true
                error = null
                scope.launch {
                    try {
                        val result = client.request("member.join", jsonOf("token" to token))
                        joined(result.str("role").orEmpty())
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        error = when ((e as? RpcException)?.code) {
                            "invite_expired", "invite_used" -> tr(R.string.tp_unavailable)
                            "wrong_team", "wrong_core" -> tr(R.string.tp_wrong_team)
                            "member_suspended", "member_left" -> tr(R.string.tp_disabled)
                            "module_disabled", "unknown_method" -> tr(R.string.tp_team_off)
                            else -> userMessage(e)
                        }
                    } finally { busy = false }
                }
            }) { Text(tr(if (busy) R.string.tp_joining else R.string.tp_join)) }
        },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(tr(R.string.cancel)) } },
        containerColor = Muse.surface,
    )
}

@Composable
private fun FeatureOff(id: String, onOpen: (String) -> Unit) {
    val mods = LocalModules.current
    Text(tr(R.string.tp_off, mods.names(listOf(id), "")), style = MuseType.body)
    Pill(tr(R.string.tp_settings), { onOpen("feature:$id") })
}

@Composable
private fun TeamRow(title: String, caption: String, onOpen: (() -> Unit)? = null) {
    Row(Modifier.fillMaxWidth().heightIn(min = 56.dp)
        .then(if (onOpen != null) Modifier.clickable(role = Role.Button, onClick = onOpen) else Modifier)
        .padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(title, style = MuseType.cardTitle)
            if (caption.isNotBlank()) Text(caption, style = MuseType.caption, color = Muse.textSecondary)
        }
        if (onOpen != null) Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary)
    }
}

/** 项目列表和版本列表共用 offset/limit 分页，翻页时移除上一页的内容。 */
@Composable
private fun ProjectPages(pid: String?, offset: Int, page: (Int) -> Unit, open: (String) -> Unit, onOpen: (String) -> Unit) {
    val module = if (pid == null) "project" else "iteration"
    if (LocalModules.current.isOff(module)) return FeatureOff(module, onOpen)
    val client = LocalGraph.current.client
    key(pid, offset) {
        val loader = rememberLoader(pid, offset) {
            val args = jsonOf("limit" to PAGE_SIZE, "offset" to offset)
            if (pid == null) {
                requireNotNull(client.request("projects.page", args).obj("projects"))
            } else {
                requireNotNull(client.request("iterations.list", JsonObject(args + jsonOf("project_id" to pid))).obj("iterations"))
            }
        }
        ReloadOn(loader, "project.updated", "iteration.recorded")
        val empty = tr(if (pid == null) R.string.tp_empty else R.string.tp_no_versions)
        if (loader.error != null) ErrorState(loader.error.orEmpty(), loader::reload)
        else LoaderBox(loader, empty, { it.objs("items").isEmpty() }) { result ->
            val items = result.objs("items")
            MuseCard(padding = PaddingValues(0.dp)) {
                items.forEachIndexed { i, item ->
                    if (i > 0) HorizontalDivider(color = Muse.divider)
                    val id = item.str(if (pid == null) "project_id" else "it_id").orEmpty()
                    val title = teamTitle(item.str(if (pid == null) "name" else "version"), id)
                    val caption = if (pid == null) fmtTime(item.str("updated_at"))
                    else listOf(item.str("summary").orEmpty(), fmtTime(item.str("at"))).filter { it.isNotBlank() }.joinToString(" · ")
                    TeamRow(title, caption) { open(id) }
                }
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            if (offset > 0) Pill(tr(R.string.tp_previous), { page((offset - PAGE_SIZE).coerceAtLeast(0)) })
            if ((loader.data?.long("total") ?: 0L) > offset + PAGE_SIZE) {
                Pill(tr(R.string.tp_next), { page(offset + PAGE_SIZE) })
            }
        }
    }
}

@Composable
private fun TeamProject(pid: String, offset: Int, page: (Int) -> Unit, open: (String) -> Unit, onOpen: (String) -> Unit) {
    val mods = LocalModules.current
    if (mods.isOff("project")) return FeatureOff("project", onOpen)
    val client = LocalGraph.current.client
    val loader = rememberLoader(pid) { requireNotNull(client.request("projects.get", jsonOf("project_id" to pid)).obj("project")) }
    ReloadOn(loader, "project.updated", "iteration.recorded")
    if (loader.error != null) return ErrorState(loader.error.orEmpty(), loader::reload)
    LoaderBox(loader, tr(R.string.tp_empty), { false }) { project ->
        Text(teamTitle(project.str("name"), pid), style = MuseType.groupTitle)
        Text(tr(R.string.tp_shared), style = MuseType.body, color = Muse.textSecondary)
        Text(tr(R.string.tp_files), style = MuseType.section)
        val files = project.objs("deliverables")
        if (files.isEmpty()) Text(tr(R.string.tp_no_files), style = MuseType.body)
        else MuseCard(padding = PaddingValues(0.dp)) {
            files.forEachIndexed { i, file ->
                if (i > 0) HorizontalDivider(color = Muse.divider)
                val id = file.str("it_id").orEmpty()
                val detail = listOfNotNull(file.str("version"), file.str("summary"), fmtTime(file.str("updated_at")))
                    .filter { it.isNotBlank() }.joinToString(" · ")
                TeamRow(fileLabel(file.str("path")), detail, if (id.isBlank() || mods.isOff("iteration")) null else ({ open(id) }))
            }
        }
        Text(tr(R.string.tp_versions), style = MuseType.section)
        ProjectPages(pid, offset, page, open, onOpen)
    }
}

@Composable
private fun TeamVersion(pid: String, iid: String, onOpen: (String) -> Unit) {
    if (LocalModules.current.isOff("iteration")) return FeatureOff("iteration", onOpen)
    val client = LocalGraph.current.client
    val loader = rememberLoader(pid, iid) { client.request("iterations.get", jsonOf("project_id" to pid, "it_id" to iid)) }
    ReloadOn(loader, "iteration.recorded")
    if (loader.error != null) return ErrorState(loader.error.orEmpty(), loader::reload)
    LoaderBox(loader, tr(R.string.tp_missing), { it.obj("iteration") == null }) { data ->
        val version = data.obj("iteration") ?: return@LoaderBox
        Text(teamTitle(version.str("version"), iid), style = MuseType.groupTitle)
        Text(fmtTime(version.str("at")), style = MuseType.caption)
        version.str("summary")?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.body) }
        Text(tr(R.string.tp_review), style = MuseType.section)
        if (LocalModules.current.isOff("review")) FeatureOff("review", onOpen) else TeamReview(pid, iid)
        val changes = version.objs("changes")
        if (changes.isNotEmpty()) {
            Text(tr(R.string.tp_changes), style = MuseType.section)
            MuseCard(padding = PaddingValues(0.dp)) {
                changes.forEach { change -> TeamRow(fileLabel(change.str("path")), change.str("summary").orEmpty()) }
            }
        }
    }
}

@Composable
private fun TeamReview(pid: String, iid: String) {
    val client = LocalGraph.current.client
    val loader = rememberLoader(pid, iid) {
        val data = client.request("reviews.get", jsonOf("project_id" to pid, "iteration" to iid))
        val report = data.obj("review")
        require(data.str("iteration") == iid && (report == null || (report.str("iteration") == iid && report.str("project_id") == pid)))
        data
    }
    ReloadOn(loader, "review.started", "review.done")
    val state = loader.data?.str("state")
    // 取消、超时不一定有推送，仅在等待终态时补拉。
    LaunchedEffect(state, loader.loading, loader.error) {
        if (!loader.loading && loader.error == null && (state == "queued" || state == "running")) {
            delay(4000)
            loader.reload()
        }
    }
    if (loader.error != null) return ErrorState(loader.error.orEmpty(), loader::reload)
    LoaderBox(loader, tr(R.string.tp_not_reviewed), { false }) { data ->
        val report = data.obj("review")
        val label = when (state) {
            "not_reviewed" -> R.string.tp_not_reviewed
            "queued" -> R.string.tp_queued
            "running" -> R.string.tp_running
            "cancelled" -> R.string.tp_cancelled
            "failed" -> R.string.tp_failed
            "timeout" -> R.string.tp_timeout
            "done" -> when (report?.str("verdict")) {
                "pass" -> R.string.tp_pass
                "fail" -> R.string.tp_fail
                "suspect" -> R.string.tp_suspect
                else -> R.string.tp_unknown
            }
            else -> R.string.tp_unknown
        }
        MuseCard {
            Chip(tr(label))
            if (state == "done" && report != null) {
                if (report.bool("degraded") == true || report.obj("axes")?.obj("model")?.bool("ran") != true) {
                    Text(tr(R.string.tp_rules_only), style = MuseType.caption, modifier = Modifier.padding(top = 8.dp))
                }
                report.objs("findings").forEach { finding ->
                    Text(finding.str("claim").orEmpty(), style = MuseType.body, modifier = Modifier.padding(top = 8.dp))
                    finding.str("fix_suggestion")?.takeIf { it.isNotBlank() }?.let {
                        Text(it, style = MuseType.body, color = Muse.textSecondary)
                    }
                }
            }
        }
    }
}
