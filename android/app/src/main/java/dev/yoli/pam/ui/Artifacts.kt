// 产物页（规格 ~/Documents/pam-muse-ref/specs/artifacts-list.md）：标题行（网格/列表切换）、搜索、类型筛选、列表行 / 网格卡、
// ⋯ 或长按菜单（置顶、复制链接、保存到“下载”、删除确认）、空态 / 无结果 / 加载 / 失败 / 离线。类型与排序由 Core artifacts.list 给定。
// 点开进产物预览页（ArtifactPreview.kt）；打开前把标题写进 ArtifactSeed，预览页立即显示标题。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.content.Context
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.FileTransfer.Progress
import dev.yoli.pam.net.FileTransfer.Reason
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject

/** 产物与聊天文件卡使用同一组图形，类型标签用于筛选和无后缀文件。 */
private val LABEL = mapOf("doc" to R.string.kind_doc, "slides" to R.string.kind_slides, "sheet" to R.string.kind_table, "web" to R.string.kind_web,
    "code" to R.string.kind_code, "image" to R.string.kind_image, "pdf" to R.string.kind_pdf, "audio" to R.string.fc_type_audio,
    "video" to R.string.fc_type_video, "archive" to R.string.fc_type_zip, "file" to R.string.kind_file)
private fun label(k: String) = tr(LABEL.getValue(k))
/** 类型名（搜索页产物结果“{类型} · {时间}”复用，app-search S08） */
fun artifactTypeLabel(k: String?) = tr(LABEL[k] ?: LABEL.getValue("file"))
/** 副标题里的类型：与聊天文件卡同一条规则（网页写“网页”，其余大写后缀，照 Muse 产物行 PDF / DOCX，AP-51）；没有后缀才用类型名。筛选 chip 仍按类别 */
private fun subType(a: JsonObject) = (a.str("ext") ?: "").lowercase().let {
    when {
        it.isBlank() -> label(ScreenLogic.artifactType(a))
        it == "html" || it == "htm" || a.str("viewer") == "site" -> tr(R.string.fc_type_site)
        it == "jpeg" -> "JPG"
        else -> it.uppercase()
    }
}
private fun subtitle(a: JsonObject) = listOf(subType(a),
    ScreenLogic.artifactTime(a.long("updated_at") ?: a.long("created_at") ?: 0, yesterday = { tr(R.string.art_yesterday_fmt, it) },
        locale = ScreenLogic.channelLocale(tr(R.string.lang_code))))
    .filter { it.isNotBlank() }.joinToString(" · ")

@Composable
fun ArtifactsScreen(onOpen: (String) -> Unit, onTrash: (() -> Unit)? = null) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val prefs = remember { ctx.getSharedPreferences("ui", Context.MODE_PRIVATE) }
    val focus = LocalFocusManager.current
    val mods = LocalModules.current
    val trashOn = mods.isOn("trash")
    val trashState = mods.state("trash")
    val l = rememberLoader { g.client.request("artifacts.list").objs("artifacts") }
    ReloadOn(l, "artifacts.updated", "network.updated")
    val conn by g.client.state.collectAsState()
    var q by remember { mutableStateOf("") }  // 搜索词和筛选一样不保留：离开页面复原（与 web 一致）
    var kind by remember { mutableStateOf<String?>(null) }  // 不持久化：离开页面复原
    var grid by remember { mutableStateOf(prefs.getBoolean("artifacts_grid", false)) }
    var confirm by remember { mutableStateOf<JsonObject?>(null) }
    var renaming by remember { mutableStateOf<JsonObject?>(null) }
    var busy by remember { mutableStateOf(false) }
    val all = l.data.orEmpty()
    val kinds = remember(all) { ScreenLogic.ARTIFACT_TYPES.filter { k -> all.any { ScreenLogic.artifactType(it) == k } } }
    if (kind != null && l.data != null && kind !in kinds) kind = null
    val shown = remember(all, q, kind) { ScreenLogic.filterArtifacts(all, q, kind) { label(it) } }
    val terms = q.trim().lowercase().split(Regex("\\s+")).filter { it.isNotEmpty() }

    fun fail(e: Exception, msg: Int) {
        if ((e as? RpcException)?.code == "not_found") { snack.show(tr(R.string.ap_gone)); l.reload() } else snack.show(tr(msg))
    }
    fun pin(a: JsonObject) = scope.launch {
        val to = a.bool("pinned") != true
        try {
            g.client.request("artifacts.pin", jsonOf("artifact_id" to a.str("artifact_id"), "pinned" to to))
            snack.show(tr(if (to) R.string.art_pinned else R.string.art_unpinned))
        } catch (e: CancellationException) { throw e } catch (e: Exception) { fail(e, R.string.art_pin_failed) }
    }
    fun share(a: JsonObject) = scope.launch {
        try {
            val aid = a.str("artifact_id") ?: error("no id")
            val sha = a.str("sha256")
            val url = g.client.request("artifacts.share", jsonOf(*listOfNotNull("artifact_id" to aid, sha?.let { "expected_sha256" to it }).toTypedArray())).str("url") ?: error("no url")
            copyText(ctx, url)
            // Android 13+ 系统自己弹剪贴板提示，不再叠一条 snackbar
            if (android.os.Build.VERSION.SDK_INT < android.os.Build.VERSION_CODES.TIRAMISU) snack.show(tr(R.string.art_link_copied))
        } catch (e: CancellationException) { throw e } catch (e: Exception) { fail(e, R.string.art_share_failed) }
    }
    fun forward(a: JsonObject) = scope.launch {
        val aid = a.str("artifact_id") ?: return@launch
        val sha = a.str("sha256")
        try {
            val url = if (!sha.isNullOrBlank()) {
                // 当前可见列表项的 SHA 作为 expected_sha256：向 Core 重新核对当前版本/网络入口，绝不直接发缓存里的旧地址。
                val (state, fresh) = ArtifactShare.checkLink(g, aid, null, sha)
                when (state) {
                    AnnualReportShare.LinkState.READY -> fresh
                    AnnualReportShare.LinkState.STALE -> { snack.show(AnnualReportShare.staleTitle(tr(R.string.lang_code).startsWith("en"))); null }
                    else -> null
                }
            } else ArtifactShare.link(g, aid)  // 无 SHA 的旧/超大/空文件也重新向 Core 取当前有效链接，不直接发缓存地址
            if (url != null) ArtifactShare.send(ctx, a.str("title") ?: "", url)
        } catch (e: CancellationException) { throw e } catch (e: Exception) { fail(e, R.string.shl_forward_failed) }
    }
    fun unshare(a: JsonObject) = scope.launch {
        val ok = ArtifactShare.stop(g, a.str("artifact_id") ?: return@launch)
        snack.show(tr(if (ok) R.string.shl_stopped else R.string.shl_stop_failed))
    }
    fun save(a: JsonObject) {
        val info = FileTransfer.Info.of(a) ?: return
        FileTransfer.fetch(g, info, onError = { r -> if (r == Reason.Gone) { snack.show(tr(R.string.ap_gone)); l.reload() } else snack.show(tr(R.string.art_download_failed)) }) { f ->
            g.scope.launch {
                val r = runCatching { FileTransfer.saveToDownloads(g.app, f, info.mime) }
                withContext(Dispatchers.Main) { r.onSuccess { snack.show(tr(R.string.fc_saved_fmt, it)) }.onFailure { snack.show(tr(R.string.art_download_failed)) } }
            }
        }
    }
    // 菜单里的「删除」：可恢复就直接放进回收站并给「撤销」，不先确认；回收站关着才弹确认框（永久删除）
    fun del(a: JsonObject) = scope.launch {
        if (busy) return@launch
        val aid = a.str("artifact_id")
        busy = true
        val step = try { ArtifactDelete.trashOrConfirm(trashState) { g.client.request("artifacts.trash", jsonOf("artifact_id" to aid)) } } finally { busy = false }
        when (step) {
            ArtifactDelete.Step.Trashed -> {
                l.data = l.data?.filter { it.str("artifact_id") != aid }  // 先移出列表，事件到了再重拉
                snack.show(tr(R.string.art_trashed), tr(R.string.undo)) {
                    scope.launch {
                        runCatching { g.client.request("trash.restore", jsonOf("artifact_id" to aid)) }
                            .onSuccess { snack.show(tr(R.string.art_restored)); l.reload() }.onFailure { snack.show(tr(R.string.art_restore_failed)) }
                    }
                }
            }
            ArtifactDelete.Step.Confirm -> confirm = a
            ArtifactDelete.Step.Gone -> { snack.show(tr(R.string.ap_gone)); l.reload() }
            ArtifactDelete.Step.Failed -> snack.show(tr(R.string.ap_delete_failed))
        }
    }
    fun remove(a: JsonObject) = scope.launch {
        if (busy) return@launch
        busy = true
        try {
            g.client.request("artifacts.remove", jsonOf("artifact_id" to a.str("artifact_id")))
            confirm = null; snack.show(tr(R.string.deleted))
            l.data = l.data?.filter { it.str("artifact_id") != a.str("artifact_id") }
        } catch (e: CancellationException) { throw e } catch (e: Exception) { confirm = null; fail(e, R.string.ap_delete_failed) } finally { busy = false }
    }
    val openVersions = LocalOpenArtifactVersions.current
    val actions = ArtActions(onOpen = { a -> a.str("artifact_id")?.let { ArtifactSeed.put(it, a.str("title"), a.str("ext"), a.str("viewer")); focus.clearFocus(); onOpen(it) } },
        pin = { pin(it) }, rename = { renaming = it }, share = { share(it) }, forward = { forward(it) }, unshare = { unshare(it) }, save = { save(it) }, delete = { del(it) },
        versions = { a -> a.str("artifact_id")?.let { ArtifactSeed.put(it, a.str("title"), a.str("ext"), a.str("viewer")); focus.clearFocus(); openVersions(it) } })

    Box(Modifier.fillMaxSize().imePadding(), contentAlignment = Alignment.TopCenter) {
      Column(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize()) {
        SectionTitle(tr(R.string.tab_artifacts)) {
            if (trashOn && onTrash != null) {
                IconButton({ focus.clearFocus(); onTrash() }) { Icon(FamiliarIcons.trash, tr(R.string.art_trash), Modifier.size(20.dp), tint = Muse.textSecondary) }
            }
            if (all.isNotEmpty()) {
                val desc = if (grid) tr(R.string.switch_to_list) else tr(R.string.switch_to_grid)
                Box(Modifier.size(44.dp).clip(CircleShape).background(Muse.fill).clickable(onClickLabel = desc) { grid = !grid; prefs.edit().putBoolean("artifacts_grid", grid).apply() }
                    .semantics { role = Role.Button; contentDescription = desc }, contentAlignment = Alignment.Center) {
                    Icon(if (grid) FamiliarIcons.rows else FamiliarIcons.grid, null, Modifier.size(20.dp), tint = Muse.text)
                }
            }
        }
        if (all.isNotEmpty()) {
            FamiliarSearchField(q, { q = it }, tr(R.string.artifacts_search),
                modifier = Modifier.padding(horizontal = 20.dp), clearLabel = tr(R.string.art_clear_search))
            if (kinds.size > 1) Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 20.dp, vertical = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Chip(tr(R.string.filter_all), kind == null) { kind = null }
                kinds.forEach { k -> Chip(label(k), kind == k) { kind = k } }
            }
            if (terms.isNotEmpty() || kind != null) Text(ctx.resources.getQuantityString(R.plurals.art_results_fmt, shown.size, shown.size), style = MuseType.caption,
                modifier = Modifier.padding(horizontal = 20.dp, vertical = 4.dp).semantics { liveRegion = LiveRegionMode.Polite })
        }
        when {
            l.data == null && l.error == null -> ArtSkeleton(grid)
            // 整页失败 / 断线：在筛选条下的剩余高度里居中
            l.data == null -> Box(Modifier.weight(1f).fillMaxWidth()) {
                if (conn !is ConnState.Connected) PageState(if (artOnline(ctx)) PageKind.Unreachable else PageKind.Offline)
                else PageState(PageKind.LoadFailed, onAction = l::reload)
            }
            all.isEmpty() -> EmptyState(FamiliarIcons.artifact, tr(R.string.artifacts_empty_title))
            shown.isEmpty() -> StateLine(tr(R.string.art_no_match),
                tr(if (kind != null && terms.isNotEmpty()) R.string.art_clear_both else if (kind != null) R.string.art_clear_filter else R.string.art_clear_search)) { q = ""; kind = null }
            // 布局切换保留当前可见项，只有筛选条件改变才从第一条开始。
            else -> key(q, kind) {
                LazyVerticalGrid(
                    columns = if (grid) GridCells.Adaptive(152.dp) else GridCells.Fixed(1),
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(start = 20.dp, end = 20.dp, top = 8.dp, bottom = 80.dp),
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalArrangement = Arrangement.spacedBy(if (grid) 12.dp else 0.dp),
                ) {
                    items(shown, key = { it.str("artifact_id") ?: it.hashCode().toString() }) { a ->
                        if (grid) ArtifactTile(a, terms, actions)
                        else Column {
                            ArtifactRow(a, terms, actions)
                            if (a !== shown.last()) HorizontalDivider(Modifier.padding(start = 48.dp), color = Muse.divider)
                        }
                    }
                }
            }
        }
      }
    }
    renaming?.let { a ->
        ArtifactRenameDialog(a.str("artifact_id") ?: "", a.str("title") ?: "", onDismiss = { renaming = null }, onGone = { l.reload() })
    }
    confirm?.let { a ->
        AlertDialog(
            onDismissRequest = { if (!busy) confirm = null },
            title = { Text(tr(R.string.ap_delete_title_fmt, a.str("title") ?: ""), style = MuseType.cardTitle) },
            text = { Text(tr(R.string.ap_delete_body), style = MuseType.body, color = Muse.textSecondary) },
            confirmButton = { TextButton({ remove(a) }, enabled = !busy) { Text(tr(R.string.delete), color = Muse.destructive) } },
            dismissButton = { TextButton({ confirm = null }, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
            containerColor = Muse.surface,
        )
    }
}

private class ArtActions(val onOpen: (JsonObject) -> Unit, val pin: (JsonObject) -> Unit, val rename: (JsonObject) -> Unit, val share: (JsonObject) -> Unit,
                         val forward: (JsonObject) -> Unit, val unshare: (JsonObject) -> Unit, val save: (JsonObject) -> Unit, val delete: (JsonObject) -> Unit,
                         val versions: (JsonObject) -> Unit)

@Composable
private fun Chip(text: String, on: Boolean, onClick: () -> Unit) {
    Box(Modifier.heightIn(min = 44.dp).clip(CircleShape).background(if (on) Muse.accentSoft else Muse.surface)
        .border(1.dp, if (on) Muse.brand else Muse.divider, CircleShape)
        .clickable(onClick = onClick).semantics { role = Role.RadioButton; selected = on }
        .padding(horizontal = 12.dp, vertical = 8.dp), contentAlignment = Alignment.Center) {
        Text(text, style = MuseType.body, color = if (on) Muse.accent else Muse.textSecondary, maxLines = 1)
    }
}

/** 无结果 / 失败 / 离线：一行说明 + 可选文字按钮，居左 */
/** 设备有没有联网（断线时区分「没联网」和「连不上 Familiar」） */
private fun artOnline(ctx: android.content.Context): Boolean {
    val cm = ctx.getSystemService(android.net.ConnectivityManager::class.java)
    return cm?.activeNetwork?.let { cm.getNetworkCapabilities(it)?.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_INTERNET) } == true
}

@Composable
private fun StateLine(text: String, action: String? = null, onAction: () -> Unit = {}) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 8.dp).semantics { liveRegion = LiveRegionMode.Polite }, horizontalAlignment = Alignment.Start) {
        Text(text, style = MuseType.body, color = Muse.textSecondary)
        if (action != null) TextButton(onAction, contentPadding = PaddingValues(horizontal = 0.dp)) { Text(action, style = MuseType.body, color = Muse.accent) }
    }
}

@Composable
private fun ArtSkeleton(grid: Boolean) {
    if (grid) Column(Modifier.padding(horizontal = 20.dp, vertical = 6.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        repeat(3) { Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) { repeat(2) { SkeletonBar(1f, 150.dp, Modifier.weight(1f)) } } }
    } else Column {
        repeat(6) { i ->
            Row(Modifier.padding(horizontal = 20.dp, vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(36.dp).clip(RoundedCornerShape(10.dp)).background(Muse.skeleton))
                Column(Modifier.padding(start = 12.dp).weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) { SkeletonBar(0.7f - i * 0.05f); SkeletonBar(0.3f, 10.dp) }
            }
        }
    }
}

/** 标题上高亮命中的词 */
private fun highlight(text: String, terms: List<String>): AnnotatedString = buildAnnotatedString {
    append(text)
    if (terms.isEmpty()) return@buildAnnotatedString
    terms.forEach { w ->
        var i = text.indexOf(w, ignoreCase = true)
        while (i >= 0) { addStyle(SpanStyle(background = Muse.highlight), i, i + w.length); i = text.indexOf(w, i + w.length, ignoreCase = true) }
    }
}

@Composable
private fun PinMark() = Icon(FamiliarIcons.pin, tr(R.string.art_pinned), Modifier.size(14.dp), tint = Muse.fileInk)

/** ⋯ 圆钮 + 菜单（置顶 / 重命名 / 复制链接 / 转发 / 已分享 · 停止分享 / 保存到“下载” / 历史版本 / 删除）；长按条目也打开它（open 由外部控制） */
@Composable
private fun ArtMenu(a: JsonObject, act: ArtActions, open: Boolean, setOpen: (Boolean) -> Unit) {
    val running = FileTransfer.state.collectAsState().value[a.str("artifact_id")] as? Progress.Running
    Box {
        Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.more)) { setOpen(true) }.semantics { role = Role.Button; contentDescription = tr(R.string.more) },
            contentAlignment = Alignment.Center) {
            if (running != null) CircularProgressIndicator(progress = { running.percent / 100f }, Modifier.size(18.dp), color = Muse.accent, strokeWidth = 2.dp)
            else Icon(FamiliarIcons.more, null, Modifier.size(20.dp), tint = Muse.textSecondary)
        }
        DropdownMenu(open, { setOpen(false) }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
            val pinned = a.bool("pinned") == true
            MenuRow(tr(if (pinned) R.string.art_unpin else R.string.art_pin)) { setOpen(false); act.pin(a) }
            MenuRow(tr(R.string.rename)) { setOpen(false); act.rename(a) }
            MenuRow(tr(R.string.art_copy_link)) { setOpen(false); act.share(a) }
            MenuRow(tr(R.string.shl_forward)) { setOpen(false); act.forward(a) }
            if (a.bool("shared") == true) MenuRow(tr(R.string.shl_shared_stop)) { setOpen(false); act.unshare(a) }
            MenuRow(tr(R.string.fc_save_downloads)) { setOpen(false); act.save(a) }
            MenuRow(tr(R.string.av_history)) { setOpen(false); act.versions(a) }
            HorizontalDivider(color = Muse.divider)
            MenuRow(tr(R.string.delete), danger = true) { setOpen(false); act.delete(a) }
        }
    }
}

@Composable
private fun MenuRow(text: String, danger: Boolean = false, onClick: () -> Unit) {
    // 只有文字，与 web 菜单一致（规格 D5 未要求图标）
    DropdownMenuItem(text = { Text(text, style = MuseType.body, color = if (danger) Muse.destructive else Muse.text) }, onClick = onClick)
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun ArtifactRow(a: JsonObject, terms: List<String>, act: ArtActions) {
    val src = remember { MutableInteractionSource() }
    val haptic = LocalHapticFeedback.current
    var menu by remember { mutableStateOf(false) }
    Row(
        Modifier.fillMaxWidth().heightIn(min = 64.dp).clip(RoundedCornerShape(12.dp))
            .combinedClickable(src, androidx.compose.material3.ripple(), onClickLabel = tr(R.string.preview), onLongClickLabel = tr(R.string.more),
                onLongClick = { haptic.performHapticFeedback(HapticFeedbackType.LongPress); menu = true }) { act.onOpen(a) }
            .padding(vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        FileBadge("", ScreenLogic.artifactType(a), 36)
        Column(Modifier.padding(start = 12.dp).weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(highlight(a.str("title")?.takeIf { it.isNotBlank() } ?: tr(R.string.sr_untitled), terms), style = MuseType.list, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                if (a.bool("pinned") == true) PinMark()
            }
            Text(subtitle(a), style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        ArtMenu(a, act, menu) { menu = it }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun ArtifactTile(a: JsonObject, terms: List<String>, act: ArtActions) {
    val src = remember { MutableInteractionSource() }
    val haptic = LocalHapticFeedback.current
    var menu by remember { mutableStateOf(false) }
    Box(Modifier.fillMaxWidth().clip(Squircle16).background(Muse.surface).border(1.dp, Muse.divider, Squircle16)
        .combinedClickable(src, androidx.compose.material3.ripple(), onClickLabel = tr(R.string.preview), onLongClickLabel = tr(R.string.more),
            onLongClick = { haptic.performHapticFeedback(HapticFeedbackType.LongPress); menu = true }) { act.onOpen(a) }) {
        Column {
            // 画布：pptx / docx 用 Core 首页缩略图（thumb_url），图片用原图（url）；取不到或其他类型使用文件图标
            Box(Modifier.fillMaxWidth().height(96.dp).background(Muse.fill), contentAlignment = Alignment.Center) {
                val img = artThumb(a)
                if (img != null) androidx.compose.foundation.Image(img, null, Modifier.fillMaxSize(),
                    contentScale = androidx.compose.ui.layout.ContentScale.Crop,
                    alignment = if (ScreenLogic.artifactType(a) == "image") Alignment.Center else Alignment.TopCenter)
                else FileBadge("", ScreenLogic.artifactType(a), 48)
            }
            Column(Modifier.padding(horizontal = 12.dp, vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(highlight(a.str("title")?.takeIf { it.isNotBlank() } ?: tr(R.string.sr_untitled), terms), style = MuseType.list, maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text(subtitle(a), style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        if (a.bool("pinned") == true) Box(Modifier.align(Alignment.TopStart).padding(8.dp).clip(CircleShape).background(Muse.surface).padding(3.dp)) { PinMark() }
        Box(Modifier.align(Alignment.TopEnd).padding(4.dp).clip(CircleShape).background(Muse.surface.copy(alpha = 0.94f))) { ArtMenu(a, act, menu) { menu = it } }
    }
}

/** 网格卡缩略图：带令牌取 PNG / 图片字节，按 96dp 高解码时降采样（大图不整张进内存）；取不到返回 null */
@Composable
private fun artThumb(a: JsonObject): androidx.compose.ui.graphics.ImageBitmap? {
    val g = LocalGraph.current
    val path = a.str("thumb_url") ?: a.str("url")?.takeIf { ScreenLogic.artifactType(a) == "image" } ?: return null
    val mtime = a.long("mtime") ?: 0L
    var bmp by remember(path, mtime) { mutableStateOf<androidx.compose.ui.graphics.ImageBitmap?>(null) }
    androidx.compose.runtime.LaunchedEffect(path, mtime) {
        bmp = runCatching {
            val b = FileTransfer.getBytes(g, path + if (mtime > 0) "?v=$mtime" else "")
            withContext(Dispatchers.Default) {
                val o = android.graphics.BitmapFactory.Options().apply { inJustDecodeBounds = true }
                android.graphics.BitmapFactory.decodeByteArray(b, 0, b.size, o)
                var n = 1
                while (o.outWidth / (n * 2) >= 480 && o.outHeight / (n * 2) >= 270) n *= 2
                android.graphics.BitmapFactory.decodeByteArray(b, 0, b.size, android.graphics.BitmapFactory.Options().apply { inSampleSize = n })?.asImageBitmap()
            }
        }.getOrNull()
    }
    return bmp
}
