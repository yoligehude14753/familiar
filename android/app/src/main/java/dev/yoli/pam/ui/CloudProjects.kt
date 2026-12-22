// 云电脑页「项目与网页」（MVP T7-8）：浏览器列表（BrowserListScreen）下面列出 Core 所在机器上的托管网页和 projects/ 项目，规则同 web components/CloudProjects.tsx。
// 每行：名称、类型 · 版本数 · 最近修改；网页给完整地址（手机能开）和「打开 / 复制链接 / 转发（只读链接）/ 换地址」；「版本历史」就地展开，每版能打开、复制那一版的只读地址，
// 网页另有「预览各版、恢复旧版」进历史版本页。数据：projects.list / projects.versions（CONTRACT），artifacts.updated 时刷新。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject

/** projects.list 的一项（只读包装） */
data class CloudProject(val j: JsonObject) {
    val id get() = j.str("id") ?: ""
    val isSite get() = j.str("type") == "site"
    val kind get() = j.str("kind")
    val name get() = j.str("name") ?: ""
    val artifactId get() = j.str("artifact_id")
    val projectDir get() = j.str("project_dir") ?: ""
    val updatedAt get() = j.long("updated_at") ?: 0L
    val versionsTotal get() = (j.long("versions_total") ?: 0L).toInt()
}

internal object CloudProjectsLogic {
    /** 给手机 / 转发用的完整地址：Core 给的 open_url 优先（公网入口优先），没有就用本端连着的地址拼 url；没网页的项目 null */
    fun link(j: JsonObject, base: String?): String? {
        j.str("open_url")?.takeIf { it.isNotBlank() }?.let { return it }
        val u = j.str("url")?.takeIf { it.isNotBlank() } ?: return null
        if (u.startsWith("http")) return u
        return base?.trimEnd('/')?.takeIf { it.isNotBlank() }?.plus(u)
    }

    fun kindRes(p: CloudProject): Int = when {
        !p.isSite -> R.string.cp_kind_project
        p.kind == "web_app" -> R.string.cp_kind_app
        else -> R.string.cp_kind_web
    }

    /** 第二行各段：类型 · n 个版本 · <时间> 修改（项目再带目录）；res / when 由调用方给，单测不碰资源 */
    fun caption(p: CloudProject, kind: String, versions: (Int) -> String, edited: (String) -> String, time: (Long) -> String): String =
        listOf(kind, if (p.versionsTotal > 0) versions(p.versionsTotal) else "", time(p.updatedAt).takeIf { it.isNotBlank() }?.let(edited) ?: "",
            if (!p.isSite) p.projectDir else "").filter { it.isNotBlank() }.joinToString(" · ")
}

private fun timeOf(ms: Long) = ScreenLogic.artifactTime(ms, yesterday = { tr(R.string.art_yesterday_fmt, it) }, locale = ScreenLogic.channelLocale(tr(R.string.lang_code)))

@Composable
private fun baseUrl(): String? {
    val g = LocalGraph.current
    return remember { g.store.session()?.let { AuthApi.httpBase(it.coreUrl) } }
}

@Composable
fun CloudProjectsSection(modifier: Modifier = Modifier) {
    val g = LocalGraph.current
    val l = rememberLoader("projects.list") { g.client.request("projects.list", jsonOf()) }
    ReloadOn(l, "artifacts.updated")
    var open by remember { mutableStateOf<String?>(null) }
    val d = l.data
    Column(modifier.fillMaxWidth().padding(top = 24.dp, bottom = 16.dp)) {
        Column(Modifier.padding(horizontal = 10.dp, vertical = 4.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(tr(R.string.cp_title), style = MuseType.section, modifier = Modifier.semantics { heading() })
            d?.str("where")?.takeIf { it.isNotBlank() }?.let { Text(tr(R.string.cp_where_fmt, it), style = MuseType.caption) }
        }
        val list = d?.objs("projects").orEmpty().map(::CloudProject).filter { it.id.isNotBlank() }
        when {
            d == null && l.error == null -> Column(Modifier.padding(horizontal = 10.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) { SkeletonBar(0.45f); SkeletonBar(0.7f, 10.dp) }
            d == null -> Row(Modifier.padding(horizontal = 10.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(tr(R.string.cp_load_failed), style = MuseType.body, modifier = Modifier.weight(1f))
                Pill(tr(R.string.retry), l::reload, compact = true)
            }
            list.isEmpty() -> Text(tr(R.string.cp_empty), style = MuseType.body.copy(color = Muse.textSecondary), modifier = Modifier.padding(horizontal = 10.dp, vertical = 8.dp))
            else -> list.forEachIndexed { i, p ->
                if (i > 0) HorizontalDivider(Modifier.padding(start = 66.dp), color = Muse.divider)
                key(p.id) { ProjectRow(p, open == p.id, l::reload) { open = if (open == p.id) null else p.id } }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ProjectRow(p: CloudProject, expanded: Boolean, reload: () -> Unit, toggle: () -> Unit) {
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val g = LocalGraph.current
    val scope = rememberCoroutineScope()
    val link = CloudProjectsLogic.link(p.j, baseUrl())
    // 完整地址能改网页里存的数据，只给自己的设备用；「转发」给别人的是只读分享链接，「换地址」让旧的完整地址打不开（T-144）
    fun forward(aid: String) = scope.launch {
        try { ArtifactShare.send(ctx, p.name, ArtifactShare.link(g, aid)) } catch (e: CancellationException) { throw e } catch (_: Exception) { snack.show(tr(R.string.shl_forward_failed)) }
    }
    var rekeying by remember { mutableStateOf(false) }
    fun rekey() = scope.launch {
        if (rekeying) return@launch
        rekeying = true
        val ok = try { g.client.request("projects.rekey", jsonOf("id" to p.id)); true } catch (e: CancellationException) { throw e } catch (_: Exception) { false }
        rekeying = false
        if (ok) reload()
        snack.show(tr(if (ok) R.string.shl_rekeyed else R.string.shl_rekey_failed))
    }
    val copy: (String) -> Unit = { copyText(ctx, it); snack.show(tr(R.string.cp_link_copied)) }
    Column(Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(verticalAlignment = Alignment.Top, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Box(Modifier.size(44.dp).clip(RoundedCornerShape(10.dp)).background(Muse.fill), contentAlignment = Alignment.Center) {
                Icon(if (p.isSite) FamiliarIcons.globe else FamiliarIcons.folder, null, tint = Muse.textSecondary, modifier = Modifier.size(20.dp))
            }
            Column(Modifier.weight(1f)) {
                Text(p.name, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(CloudProjectsLogic.caption(p, tr(CloudProjectsLogic.kindRes(p)), { n -> if (n == 1) tr(R.string.cp_versions_one) else tr(R.string.cp_versions_fmt, n) },
                    { tr(R.string.cp_edited_fmt, it) }, ::timeOf), style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis)
                if (link != null) Text(link, style = MuseType.caption.copy(color = Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(top = 2.dp))
            }
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            if (link != null) {
                Pill(tr(R.string.open), { openUrl(ctx, link) }, kind = PillKind.Primary, compact = true)
                Pill(tr(R.string.cp_copy_link), { copy(link) }, compact = true)
                p.artifactId?.let { aid ->
                    Pill(tr(R.string.cp_share), { forward(aid) }, compact = true)
                    Pill(tr(R.string.shl_rekey), { rekey() }, kind = PillKind.Ghost, compact = true, enabled = !rekeying)
                }
            }
            if (p.versionsTotal > 0) Row(
                Modifier.heightIn(min = 48.dp).clip(RoundedCornerShape(50)).clickable(role = Role.Button, onClick = toggle)
                    .semantics { stateDescription = tr(if (expanded) R.string.expanded else R.string.collapsed) }.padding(horizontal = 10.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Icon(FamiliarIcons.history, null, tint = Muse.textSecondary, modifier = Modifier.size(16.dp))
                Text(tr(R.string.cp_versions_btn_fmt, p.versionsTotal), style = MuseType.body.copy(color = if (expanded) Muse.accent else Muse.textSecondary))
                Icon(FamiliarIcons.expand, null, tint = Muse.textSecondary, modifier = Modifier.size(16.dp).rotate(if (expanded) 180f else 0f))
            }
        }
        if (expanded) ProjectVersions(p, copy)
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ProjectVersions(p: CloudProject, copy: (String) -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val openVersions = LocalOpenArtifactVersions.current
    val l = rememberLoader(p.id) { g.client.request("projects.versions", jsonOf("id" to p.id)) }
    ReloadOn(l, "artifacts.updated")
    val base = baseUrl()
    val d = l.data
    val vs = d?.objs("versions").orEmpty()
    Column(Modifier.fillMaxWidth().border(1.dp, Muse.divider, RoundedCornerShape(10.dp)).padding(horizontal = 12.dp, vertical = 4.dp)
        .semantics { contentDescription = tr(R.string.cp_versions_of_fmt, p.name) }) {
        when {
            d == null && l.error == null -> Box(Modifier.padding(vertical = 12.dp)) { SkeletonBar(0.6f) }
            d == null -> Row(Modifier.padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(tr(R.string.cp_versions_failed), style = MuseType.caption, modifier = Modifier.weight(1f))
                Pill(tr(R.string.retry), l::reload, compact = true)
            }
            else -> vs.forEachIndexed { i, v ->
                if (i > 0) HorizontalDivider(color = Muse.divider)
                val n = (v.long("version") ?: 0).toInt()
                val u = CloudProjectsLogic.link(v, base)
                Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text(tr(R.string.av_version_fmt, n), style = MuseType.body)
                            if (v.bool("current") == true) CurrentBadge()
                        }
                        val sub = if (v.str("kind") != null) versionSub(v) else listOf(timeOf(v.long("at") ?: 0), v.str("message") ?: "").filter { it.isNotBlank() }.joinToString(" · ")
                        Text(sub, style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                    if (u != null) {
                        Pill(tr(R.string.open), { openUrl(ctx, u) }, Modifier.semantics { contentDescription = tr(R.string.cp_open_version_fmt, n) }, compact = true)
                        IconButton({ copy(u) }, Modifier.semantics { contentDescription = tr(R.string.cp_copy_version_fmt, n) }) {
                            Icon(FamiliarIcons.copy, null, tint = Muse.textSecondary, modifier = Modifier.size(18.dp))
                        }
                    }
                }
            }
        }
        val total = (d?.long("total") ?: 0).toInt()
        if (d != null && total > vs.size) Text(tr(R.string.av_more_fmt, vs.size), style = MuseType.caption, modifier = Modifier.padding(vertical = 8.dp))
        val aid = p.artifactId
        if (p.isSite && aid != null) Text(tr(R.string.cp_preview_versions), style = MuseType.caption.copy(color = Muse.link),
            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(role = Role.Button) { openVersions(aid) }.padding(vertical = 12.dp))
    }
}
