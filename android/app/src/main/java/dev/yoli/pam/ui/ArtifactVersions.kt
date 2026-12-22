// 产物「历史版本」（bugs-0.3.9.1 M7；MVP T7 / T8 第 7 阶段「拿得出旧版 / 新版出来旧版还在」）：Overlay.ArtifactVersions(id) 列出各版，version = n 看第 n 版。
// 每版一行：第 n 版（当前）+ 时间 · 一句话变化（VersionLine，和 web lib/artifactVersions.ts 同一套规则）。点开是同一个预览页（ArtifactPreview 带 version：
// 网页开 @n/ 只读预览，office 用那一版的预览页，其余同预览页），底部「恢复为这一版」= artifacts.revert，记成新的一版，不弹确认，snackbar 给「撤销」。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

/** 打开某个产物的历史版本（产物列表 ⋯、聊天文件卡 ⋯、预览页 ⋯）；MainScaffold 提供 → Overlay.ArtifactVersions(id, from = 当前覆盖页) */
val LocalOpenArtifactVersions = androidx.compose.runtime.staticCompositionLocalOf<(String) -> Unit> { {} }

/** 一句话变化的各段（纯逻辑，单测用）：k 对应 strings_versions.xml 的一条，args 是填进去的值；delta 是行数增减 “ (+3 −1)” */
internal enum class VK { First, Reverted, SlidesChanged, SheetsChanged, SlideAddedOne, SlidesAdded, SheetAddedOne, SheetsAdded, SlideRemovedOne, SlidesRemoved,
    SheetRemovedOne, SheetsRemoved, TextEdited, FilesChanged, FileAdded, FileRemoved, FileChanged, Title, Style, Rebuilt, Same }
internal data class VPart(val k: VK, val args: List<Any> = emptyList(), val delta: String = "")

internal object VersionLine {
    private fun delta(a: Long?, r: Long?) = if (a == null || r == null) "" else " (+$a −$r)"

    /** artifacts.versions 的一项 → 各段；规则同 web versionLine */
    fun parts(v: JsonObject): List<VPart> {
        val kind = v.str("kind")
        if (kind == "created" || v.long("version") == 1L) return listOf(VPart(VK.First))
        v.long("reverted_to")?.takeIf { kind == "reverted" }?.let { return listOf(VPart(VK.Reverted, listOf(it.toInt()))) }
        val c = v.obj("change") ?: JsonObject(emptyMap())
        val out = mutableListOf<VPart>()
        c.obj("pages")?.let { p ->
            val slides = p.str("unit") == "slides"
            val changed = p.arr("changed").mapNotNull { (it as? JsonPrimitive)?.contentOrNull }
            val added = (p.long("added") ?: 0).toInt()
            val removed = (p.long("removed") ?: 0).toInt()
            if (changed.isNotEmpty()) out += VPart(if (slides) VK.SlidesChanged else VK.SheetsChanged, listOf(changed))
            if (added > 0) out += if (added == 1) VPart(if (slides) VK.SlideAddedOne else VK.SheetAddedOne) else VPart(if (slides) VK.SlidesAdded else VK.SheetsAdded, listOf(added))
            if (removed > 0) out += if (removed == 1) VPart(if (slides) VK.SlideRemovedOne else VK.SheetRemovedOne) else VPart(if (slides) VK.SlidesRemoved else VK.SheetsRemoved, listOf(removed))
        }
        c.obj("lines")?.let { out += VPart(VK.TextEdited, delta = delta(it.long("added"), it.long("removed"))) }
        val files = c.objs("files")
        val n = (c.long("files_total") ?: files.size.toLong()).toInt()
        if (n > 1) out += VPart(VK.FilesChanged, listOf(files.firstOrNull()?.str("file") ?: "", n))
        else if (files.size == 1) {
            val f = files[0]
            val name = f.str("file") ?: ""
            out += when (f.str("change")) {
                "added" -> VPart(VK.FileAdded, listOf(name))
                "deleted" -> VPart(VK.FileRemoved, listOf(name))
                else -> VPart(VK.FileChanged, listOf(name), delta(f.long("added"), f.long("removed")))
            }
        }
        if (c.bool("title") == true) out += VPart(VK.Title)
        if (c.bool("style") == true) out += VPart(VK.Style)
        if (out.isEmpty()) out += VPart(if (kind == "rebuilt") VK.Rebuilt else VK.Same)
        return out
    }

    /** 页码 / 工作表名最多列 5 个，多了加省略号 */
    fun list(xs: List<String>, sep: String) = xs.take(5).joinToString(sep) + if (xs.size > 5) "…" else ""

    /** 拼成一句：res(k, args) 给每段文案；英文第二段起首字母小写（Changed slide 2, added 1 slide） */
    fun join(parts: List<VPart>, sep: String, listSep: String, res: (VK, List<Any>) -> String): String =
        parts.mapIndexed { i, p ->
            val args = p.args.map { a -> if (a is List<*>) list(a.map { it.toString() }, listSep) else a }
            val s = res(p.k, args) + p.delta
            if (i > 0) s.replaceFirstChar { it.lowercaseChar() } else s
        }.joinToString(sep)
}

private val VK_RES = mapOf(VK.First to R.string.av_first, VK.Reverted to R.string.av_reverted_fmt, VK.SlidesChanged to R.string.av_slides_changed_fmt,
    VK.SheetsChanged to R.string.av_sheets_changed_fmt, VK.SlideAddedOne to R.string.av_slide_added_one, VK.SlidesAdded to R.string.av_slides_added_fmt,
    VK.SheetAddedOne to R.string.av_sheet_added_one, VK.SheetsAdded to R.string.av_sheets_added_fmt, VK.SlideRemovedOne to R.string.av_slide_removed_one,
    VK.SlidesRemoved to R.string.av_slides_removed_fmt, VK.SheetRemovedOne to R.string.av_sheet_removed_one, VK.SheetsRemoved to R.string.av_sheets_removed_fmt,
    VK.TextEdited to R.string.av_text_edited, VK.FilesChanged to R.string.av_files_changed_fmt, VK.FileAdded to R.string.av_file_added_fmt,
    VK.FileRemoved to R.string.av_file_removed_fmt, VK.FileChanged to R.string.av_file_changed_fmt, VK.Title to R.string.av_title_changed,
    VK.Style to R.string.av_style_changed, VK.Rebuilt to R.string.av_rebuilt, VK.Same to R.string.av_same)

/** 版本行第二行：时间 · 一句话 */
internal fun versionSub(v: JsonObject): String = listOf(
    ScreenLogic.artifactTime(v.long("at") ?: 0, yesterday = { tr(R.string.art_yesterday_fmt, it) }, locale = ScreenLogic.channelLocale(tr(R.string.lang_code))),
    VersionLine.join(VersionLine.parts(v), tr(R.string.av_sep), tr(R.string.av_list_sep)) { k, a -> tr(VK_RES.getValue(k), *a.toTypedArray()) },
).filter { it.isNotBlank() }.joinToString(" · ")

/** 恢复为第 n 版：不弹确认，成功后 snackbar「已恢复为第 n 版」+「撤销」（撤销 = 再恢复到之前那一版，也记成新的一版） */
internal fun restoreVersion(g: dev.yoli.pam.Graph, snack: Snack, id: String, n: Int, commit: String? = null, onEnd: (ok: Boolean) -> Unit = {}) {
    g.scope.launch {
        // 按 commit 认这一版（稳定标识）；version 只给还不认 commit 的旧 Core（r2 S30-F2）
        val r = runCatching { g.client.request("artifacts.revert", jsonOf("artifact_id" to id, "commit" to commit, "version" to n)) }
        withContext(kotlinx.coroutines.Dispatchers.Main) {
            onEnd(r.isSuccess)
            r.onSuccess { res ->
                val prev = res.long("previous")?.toInt()
                val prevCommit = res.str("previous_commit")
                // 换回了但没记进历史版本（版本库出错、磁盘满）：照实说，不给「撤销」
                val verr = res.str("version_error")
                if (verr != null) { snack.show(tr(R.string.av_restored_but_fmt, n, verr)); return@onSuccess }
                snack.show(tr(R.string.av_restored_fmt, n), if (prev != null) tr(R.string.undo) else null) {
                    if (prev != null) g.scope.launch {
                        val u = runCatching { g.client.request("artifacts.revert", jsonOf("artifact_id" to id, "commit" to prevCommit, "version" to prev)) }
                        withContext(kotlinx.coroutines.Dispatchers.Main) { snack.show(tr(if (u.isSuccess) R.string.av_undone else R.string.av_undo_failed)) }
                    }
                }
            }.onFailure { e ->
                if (e is CancellationException) return@onFailure
                snack.show(tr(if ((e as? RpcException)?.code == "not_found" || (e as? RpcException)?.code == "gone") R.string.av_gone else R.string.av_restore_failed))
            }
        }
    }
}

@Composable
fun ArtifactVersionsScreen(id: String, onBack: () -> Unit, onOpen: (Int) -> Unit) {
    val g = LocalGraph.current
    val l = rememberLoader(id) { g.client.request("artifacts.versions", jsonOf("artifact_id" to id)) }
    ReloadOn(l, "artifacts.updated")
    val conn by g.client.state.collectAsState()
    val d = l.data
    val title = d?.str("title") ?: ArtifactSeed.get(id)?.title ?: ""
    val vs = d?.objs("versions").orEmpty()
    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        VersionsTopBar(tr(R.string.av_history), title, onBack)
        Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
            Box(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize()) {
                when {
                    d == null && l.error == null -> Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(22.dp)) {
                        repeat(4) { Column(verticalArrangement = Arrangement.spacedBy(8.dp)) { SkeletonBar(0.3f); SkeletonBar(0.6f, 10.dp) } }
                    }
                    d == null -> if ((l.error ?: "").isNotEmpty() && conn !is ConnState.Connected) PageState(PageKind.Unreachable)
                        else PageState(PageKind.LoadFailed, onAction = l::reload)
                    vs.isEmpty() -> EmptyState(FamiliarIcons.history, tr(R.string.av_empty_title))
                    else -> LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 24.dp)) {
                        items(vs, key = { it.long("version") ?: 0 }) { v ->
                            val n = (v.long("version") ?: 0).toInt()
                            Column(Modifier.fillMaxWidth().clickable(role = Role.Button) { onOpen(n) }.heightIn(min = 60.dp).padding(horizontal = 20.dp, vertical = 12.dp),
                                verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Text(tr(R.string.av_version_fmt, n), style = MuseType.list)
                                    if (v.bool("current") == true) CurrentBadge()
                                }
                                Text(versionSub(v), style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            }
                            HorizontalDivider(Modifier.padding(start = 20.dp), color = Muse.divider)
                        }
                        val total = (d.long("total") ?: 0).toInt()
                        if (total > vs.size) item { Text(tr(R.string.av_more_fmt, vs.size), style = MuseType.caption, modifier = Modifier.padding(20.dp)) }
                    }
                }
            }
        }
    }
}

@Composable
internal fun CurrentBadge() = Text(tr(R.string.av_current), style = MuseType.caption, color = Muse.accent,
    modifier = Modifier.clip(RoundedCornerShape(50)).background(Muse.accentSoft).padding(horizontal = 8.dp, vertical = 1.dp))

/** 同预览页顶栏：圆形返回 + 「历史版本 · 标题」 */
@Composable
private fun VersionsTopBar(label: String, title: String, onBack: () -> Unit) {
    Row(Modifier.fillMaxWidth().background(Muse.bg).padding(horizontal = 14.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Box(Modifier.size(44.dp).clip(CircleShape).background(Muse.fill).clickable(onClickLabel = tr(R.string.back), onClick = onBack)
            .semantics { role = Role.Button; contentDescription = tr(R.string.back) }, contentAlignment = Alignment.Center) {
            Icon(FamiliarIcons.back, null, tint = Muse.text, modifier = Modifier.size(20.dp))
        }
        Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically) {
            Text(label, style = MuseType.cardTitle, maxLines = 1, modifier = Modifier.semantics { heading() })
            if (title.isNotBlank()) Text(" · $title", style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Spacer(Modifier.size(44.dp))
    }
}

/** 单版页底部：时间 · 一句话 + 整行「恢复为这一版」（当前版没有）+ 整行「下载这一版」 */
@Composable
internal fun VersionBar(id: String, a: JsonObject, onDownload: () -> Unit, onRestored: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    var busy by remember { mutableStateOf(false) }
    val n = (a.long("version") ?: 0).toInt()
    Column(Modifier.fillMaxWidth().background(Muse.bg).navigationBarsPadding().padding(horizontal = 20.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (a.bool("current") == true) CurrentBadge()
            Text(versionSub(a), style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
        if (a.bool("current") != true) Pill(tr(R.string.av_restore), {
            if (!busy) { busy = true; restoreVersion(g, snack, id, n, a.str("commit")) { ok -> busy = false; if (ok) onRestored() } }
        }, Modifier.fillMaxWidth(), kind = PillKind.Primary, enabled = !busy, large = true)
        Pill(tr(R.string.av_download), onDownload, Modifier.fillMaxWidth(), large = true)
    }
}
