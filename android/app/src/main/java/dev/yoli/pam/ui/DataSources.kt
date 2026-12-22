// 设置 › 数据源（docs/design/portrait.md §D.3）和记忆页顶部的「正在读」（§D.1）。Core：sources.list / sources.set / sources.forget（proto/CONTRACT.md「数据摄取」），事件 ingest.updated。
// 数据源按平台分组。每行显示来源名称、状态、读取进度和开关，删除前单独确认。
// 同一来源在两台以上设备上有数据时下面每台一行（设备名、这台的进度、这台的开关，sources.set 带 device_id）。
// 进度：图片源（有 progress）「已读 done / total 张」+ 跳过的张数 + 在等什么 / 读到底了；其他源「读到 N 条」+「还有 N 条在整理」。没有「全部读完」这种说法。
// 「正在读」：读取开着、读到过东西的源，最近更新的在前，默认 5 行、可展开；整块点了进数据源页；一个都没有就不出。
// 纯逻辑在 DataSourcesLogic（单测 test/.../DataSourcesTest.kt）；设置根页这一行跟 ingest 模块走（Core settings.rows）。
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import dev.yoli.pam.R
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/** 图片源的阅读进度（设备报的）：done 含跳过的；state = reading / waiting / done；wait = wifi / charging / permission */
data class SourceProgress(val done: Long, val total: Long, val skipped: Long, val state: String, val wait: String?)
data class DataSource(
    val source: String, val platform: String, val origin: String, val label: String, val state: String, val permission: String,
    val readEnabled: Boolean, val lastSyncedAt: Long?, val items: Long, val observations: Long, val pending: Long, val progress: SourceProgress?,
    /** Core 拼好的进度（其他 AI 工具的会话：「已读 N 个会话，最早到 X」），有就只显示它 */
    val progressText: String? = null,
    /** 这个来源在哪几台设备上有数据：每台各自的进度和读取开关（sources.set 带 device_id，T-358） */
    val devices: List<SourceDevice> = emptyList(),
    /** Core 给的常驻提示（消息巡检：哪个 App 的通知不显示内容、哪个常用会话设了免打扰），一条一行 */
    val notes: List<String> = emptyList(),
)
data class SourceDevice(val id: String, val name: String, val observations: Long, val readEnabled: Boolean, val progressText: String?)
/** 读图设置（sources.list 的 images，docs/design/portrait.md §A.1「图交给谁读」）：compute = own / cloud / shared / none，cloud = allow（默认，不问同意）/ deny，vision 模型能不能看图（null = 不知道） */
data class ImageSettings(val compute: String, val cloud: String, val vision: Boolean?)
/** 数据源页顶上那一行：text 说明现在怎么读；toggle = 云端能看图时开关的状态（null = 不给开关） */
data class ImageRow(val text: Int, val toggle: Boolean?)
/** 一行的状态；Idle = 没什么要说的，只写进度 */
enum class SourceStatus { Unavailable, ReadOff, NeedPermission, Restricted, Error, Reading, Idle }
/** 一段文案：资源 id + 参数（数字留着 Long，界面上再加千分位）；raw 是 Core 已拼好的文字，原样显示 */
data class SrcLine(val res: Int, val args: List<Any> = emptyList(), val raw: String? = null)

object DataSourcesLogic {
    /** 分组顺序：这台设备的平台在前，没见过的平台排最后 */
    val PLATFORMS = listOf("android" to R.string.ds_pf_android, "macos" to R.string.ds_pf_macos, "windows" to R.string.ds_pf_windows, "core" to R.string.ds_pf_core)
    /** 「正在读」默认显示几行 */

    fun parse(o: JsonObject): DataSource? {
        val id = o.str("source")?.takeIf(String::isNotBlank) ?: return null
        val p = o.obj("progress")?.let { SourceProgress(it.long("done") ?: 0, it.long("total") ?: 0, it.long("skipped") ?: 0, it.str("state") ?: "reading", it.str("wait")?.ifBlank { null }) }
        return DataSource(id, o.str("platform") ?: "", o.str("origin") ?: "", o.str("label")?.trim().orEmpty(), o.str("state") ?: "idle", o.str("permission") ?: "not_required",
            o.bool("read_enabled") == true, o.long("last_synced_at"), o.long("items_count") ?: 0, o.long("observations") ?: 0, o.long("pending") ?: 0, p,
            o.str("progress_text")?.trim()?.ifBlank { null },
            o.objs("devices").mapNotNull { d ->
                d.str("device_id")?.takeIf(String::isNotBlank)?.let { SourceDevice(it, d.str("name")?.trim().orEmpty().ifBlank { it }, d.long("observations") ?: 0,
                    d.bool("read_enabled") != false, d.str("progress_text")?.trim()?.ifBlank { null }) }
            },
            (o["notes"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content?.trim()?.ifBlank { null } }.orEmpty())
    }
    fun parseList(r: JsonObject): List<DataSource> = r.objs("sources").mapNotNull(::parse)
    fun parseImages(r: JsonObject): ImageSettings? = r.obj("images")?.let { ImageSettings(it.str("compute") ?: "none", it.str("cloud") ?: "allow", it.bool("vision")) }
    /** 三种用户各一种说法：自己的算力照读；云端能看图时默认直接读（不问同意），只留一个开关；朋友的算力不发图、后台也不占朋友额度。没有模型 → null 不显示 */
    fun imageRow(i: ImageSettings?): ImageRow? = when {
        i == null || i.compute == "none" -> null
        i.compute == "shared" -> ImageRow(R.string.ds_img_shared, null)
        // 自己的模型正常读图时不显示（与 web sources.ts imageSetting 一致）；看不了图才说明
        i.compute == "own" -> if (i.vision == false) ImageRow(R.string.ds_img_own_blind, null) else null
        i.vision == false -> ImageRow(R.string.ds_img_cloud_blind, null)
        else -> ImageRow(if (i.cloud == "allow") R.string.ds_img_cloud_on else R.string.ds_img_cloud_off, i.cloud == "allow")
    }

    /** 分组排序的稳定键。旧 Core 缺少 label 时保留原始标识供排序。 */
    fun name(s: DataSource): String = s.label.ifBlank { s.source }

    fun status(s: DataSource): SourceStatus = when {
        s.state == "unavailable" -> SourceStatus.Unavailable
        !s.readEnabled -> SourceStatus.ReadOff
        s.permission == "restricted" -> SourceStatus.Restricted
        s.permission == "denied" || s.permission == "not_determined" -> SourceStatus.NeedPermission
        s.state == "error" -> SourceStatus.Error
        s.state == "syncing" -> SourceStatus.Reading
        else -> SourceStatus.Idle
    }
    fun statusRes(st: SourceStatus): Int? = when (st) {
        SourceStatus.Unavailable -> R.string.ds_st_unavailable; SourceStatus.ReadOff -> R.string.ds_st_read_off; SourceStatus.NeedPermission -> R.string.ds_st_perm
        SourceStatus.Restricted -> R.string.ds_st_restricted; SourceStatus.Error -> R.string.ds_st_error; SourceStatus.Reading -> R.string.ds_st_reading; SourceStatus.Idle -> null
    }
    /** 「去授权」只给本机（Android）的源：跳本应用的系统设置页 */
    fun canGrantHere(s: DataSource) = s.platform == "android"

    /** 读了多少、还剩多少（D.1）。读取关着、还没授权时不写「在等什么 / 读到底了」：那时并没有在读 */
    fun progress(s: DataSource): List<SrcLine> {
        s.progressText?.let { return listOf(SrcLine(0, raw = it)) }
        val p = s.progress
        if (p == null) return when {
            s.observations <= 0 && s.pending <= 0 -> listOf(SrcLine(R.string.ds_none))
            else -> listOfNotNull(SrcLine(R.string.ds_obs_fmt, listOf(s.observations)), SrcLine(R.string.ds_pending_fmt, listOf(s.pending)).takeIf { s.pending > 0 })
        }
        val out = mutableListOf(when {
            p.done <= 0 && p.total <= 0 -> SrcLine(R.string.ds_none)
            p.total > 0 -> SrcLine(R.string.ds_img_read_fmt, listOf(p.done, p.total))
            else -> SrcLine(R.string.ds_img_read_n_fmt, listOf(p.done))
        })
        if (p.skipped > 0) out += SrcLine(R.string.ds_img_skipped_fmt, listOf(p.skipped))
        val active = status(s).let { it == SourceStatus.Idle || it == SourceStatus.Reading || it == SourceStatus.Error }
        val tail = when {
            !active -> null
            p.state == "waiting" -> when (p.wait) { "wifi" -> R.string.ds_wait_wifi; "charging" -> R.string.ds_wait_charging; "permission" -> R.string.ds_wait_permission; else -> null }
            p.state == "done" -> R.string.ds_img_done
            else -> null
        }
        if (tail != null) out += SrcLine(tail)
        return out
    }

    /** 同一来源在两台以上设备上时，大行下面每台一行（这台的进度、这台的开关）；只有一台不另列 */
    fun deviceRows(s: DataSource): List<Pair<SourceDevice, SrcLine>> = if (s.devices.size < 2) emptyList() else s.devices.map { d ->
        d to when {
            !d.readEnabled -> SrcLine(R.string.ds_device_off)
            d.progressText != null -> SrcLine(0, raw = d.progressText)
            d.observations > 0 -> SrcLine(R.string.ds_obs_fmt, listOf(d.observations))
            else -> SrcLine(R.string.ds_none)
        }
    }

    /** 读到过东西：有观察、有累计条数，或图片源读过图 */
    fun hasRead(s: DataSource) = s.observations > 0 || s.items > 0 || (s.progress?.done ?: 0) > 0

    /** 按平台分组（手机、Mac、Windows、Familiar 主机，没见过的平台最后），组内按名字 */
    fun group(list: List<DataSource>): List<Pair<String, List<DataSource>>> {
        val order = PLATFORMS.map { it.first }
        return list.map { it.platform }.distinct().sortedBy { order.indexOf(it).let { i -> if (i < 0) 99 else i } }
            .map { k -> k to list.filter { it.platform == k }.sortedBy(::name) }
    }
    fun platformRes(k: String): Int = PLATFORMS.firstOrNull { it.first == k }?.second ?: R.string.ds_pf_other

    fun icon(s: DataSource): ImageVector {
        val t = s.source.substringAfterLast('.')
        return when {
            "contacts" in t -> FamiliarIcons.people
            "calendar" in t || "reminders" in t -> FamiliarIcons.calendar
            "location" in t -> FamiliarIcons.mapPin
            else -> when (s.origin.substringBefore(':')) {
                "image" -> FamiliarIcons.image; "browser" -> FamiliarIcons.globe; "mail" -> FamiliarIcons.letter; "message" -> FamiliarIcons.discuss
                "agent_runtime" -> FamiliarIcons.code; "file" -> FamiliarIcons.folder; else -> FamiliarIcons.file
            }
        }
    }
}

private fun SrcLine.text(): String = raw ?: tr(res, *args.map { if (it is Long) "%,d".format(it) else it }.toTypedArray())
private fun List<SrcLine>.text(): String = joinToString(" · ") { it.text() }
private fun DataSource.displayName(): String {
    if (label.isNotBlank() && label != source) return label
    val key = source.substringAfterLast('.')
    dev.yoli.pam.node.DataSources.Source.of(key)?.let { return tr(it.label) }
    return when (key) {
        "safari_history" -> tr(R.string.ds_browser_history_fmt, "Safari")
        "chrome_history" -> tr(R.string.ds_browser_history_fmt, "Chrome")
        "edge_history" -> tr(R.string.ds_browser_history_fmt, "Edge")
        "screenshots" -> tr(R.string.ds_screenshots)
        "fs" -> tr(R.string.kind_file)
        else -> tr(R.string.ds_unnamed)
    }
}
private suspend fun loadPage(g: dev.yoli.pam.Graph): Pair<List<DataSource>, ImageSettings?> = g.client.request("sources.list").let { DataSourcesLogic.parseList(it) to DataSourcesLogic.parseImages(it) }

/** 读图交给谁（§A.1）：云端模型能看图时默认直接读，这里只留一个开关（不问同意） */
@Composable
private fun ImageReadCard(images: ImageSettings?, onDone: () -> Unit) {
    val row = DataSourcesLogic.imageRow(images) ?: return
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    val choose = { v: String ->
        busy = true
        scope.launch {
            try { g.client.request("sources.images.set", buildJsonObject { put("cloud", v) }) }
            catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(userMessage(e)) }
            busy = false; onDone()
        }; Unit
    }
    MuseCard(padding = PaddingValues(start = 16.dp, end = 12.dp, top = 12.dp, bottom = 8.dp)) {
        Row(verticalAlignment = Alignment.Top) {
            Text(tr(row.text), style = MuseType.body, modifier = Modifier.weight(1f))
            row.toggle?.let { on -> FamiliarSwitch(on, tr(R.string.ds_img_switch), !busy) { choose(if (it) "allow" else "deny") } }
        }
    }
}

/** 录音和视频转成文字（docs/design/media-text.md）：关了手机不再送录音和视频的声音，Core 排着没转的也删掉；旧 Core 没有这项不出 */
@Composable
private fun MediaTextCard() {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val openSettings = LocalOpenSettings.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { g.client.request("sources.list").obj("media_text")?.bool("on") }
    ReloadOn(l, "ingest.updated")
    var busy by remember { mutableStateOf(false) }
    var permissionTick by remember { mutableIntStateOf(0) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { permissionTick++ }
    val needsAudio = remember(permissionTick) { SysPerms.state(ctx, "recordings") != SysPerms.State.Granted }
    val on = l.data ?: return
    MuseCard(padding = PaddingValues(start = 16.dp, end = 12.dp, top = 12.dp, bottom = 12.dp)) {
        Row(verticalAlignment = Alignment.Top) {
            Column(Modifier.weight(1f)) {
                Text(tr(R.string.ds_media_text), style = MuseType.body)
                Text(tr(R.string.ds_media_text_desc), style = MuseType.caption, color = Muse.textSecondary)
            }
            FamiliarSwitch(on, tr(R.string.ds_media_text), !busy) { v ->
                busy = true
                scope.launch {
                    try { g.client.request("sources.media_text.set", buildJsonObject { put("on", v) }) }
                    catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(userMessage(e)) }
                    busy = false; l.reload()
                }
            }
        }
        if (on && needsAudio) {
            Text(tr(R.string.ds_recordings_permission_desc), style = MuseType.caption, color = Muse.textSecondary)
            LinkAction(tr(R.string.ds_recordings_grant), !busy) {
                SysPerms.focus.value = "recordings"
                openSettings("permissions")
            }
        }
    }
}

/** 读其他 AI 助手的会话（只读扫描）（BUG-48 / docs/design/agent-ingest-client.md）：Claude Code / Codex / Cursor 里的会话只读一遍写进记忆。
 *  这一行常驻：`sources.list` 里还没有 `agent.*` 行时也画（新装默认关，得有个地方让他打开）；
 *  打开走 `agents.ingest.enable{agents:"all"}`（Core 顺手打开 agent_ingest 模块、登记并打开各工具的数据源行），
 *  关某一家走 `agents.ingest.set{agents:{<agent>:false}}`——只是不再读，已经写进去的记忆不删。
 *  文案是代码里的中文常量，字符串键交给 WP-7 落盘（BRIEF §3）。 */
private const val AGENT_INGEST_TITLE = "读其他 AI 助手的会话（只读扫描）"
private const val AGENT_INGEST_DESC = "Claude Code、Codex、Cursor 里的会话只读一遍记下来，不改它们的文件。新装默认关。"

@Composable
private fun AgentIngestCard() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { g.client.request("agents.ingest.status") }
    ReloadOn(l, "ingest.updated", "agent.status")
    var busy by remember { mutableStateOf(false) }
    val st = l.data ?: return // 读不到状态（还没拉回来 / 这个 Core 没有这份接口）：这一行不出，别画一个拨不动的开关
    val agents = st.objs("agents")
    val anyOn = agents.any { it.bool("enabled") == true }
    fun call(method: String, params: JsonObject) {
        if (busy) return
        busy = true
        scope.launch {
            try { g.client.request(method, params) }
            catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(userMessage(e)) }
            busy = false; l.reload()
        }; Unit
    }
    MuseCard(padding = PaddingValues(start = 16.dp, end = 12.dp, top = 12.dp, bottom = 8.dp)) {
        Row(verticalAlignment = Alignment.Top) {
            Icon(FamiliarIcons.code, null, Modifier.padding(top = 2.dp).size(20.dp), tint = Muse.textSecondary)
            Spacer(Modifier.size(12.dp))
            Column(Modifier.weight(1f)) {
                Text(AGENT_INGEST_TITLE, style = MuseType.body)
                Text(AGENT_INGEST_DESC, style = MuseType.caption, color = Muse.textSecondary)
            }
            FamiliarSwitch(anyOn, AGENT_INGEST_TITLE, !busy) { on ->
                if (on) call("agents.ingest.enable", buildJsonObject { put("agents", JsonPrimitive("all")) })
                else call("agents.ingest.set", buildJsonObject {
                    put("agents", buildJsonObject { agents.forEach { a -> a.str("agent")?.let { id -> put(id, JsonPrimitive(false)) } } })
                })
            }
        }
        // 开着的工具逐家一行：各自还能单独关（关掉只是不再读它）
        agents.forEach { a ->
            val id = a.str("agent") ?: return@forEach
            val on = a.bool("enabled") == true
            val seen = a.obj("observations")?.entries?.sumOf { (it.value as? JsonPrimitive)?.longOrNull ?: 0L } ?: 0L
            Row(Modifier.fillMaxWidth().padding(top = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(a.str("name")?.takeIf { it.isNotBlank() } ?: id, style = MuseType.list)
                    Text(if (seen > 0) tr(R.string.ds_obs_fmt, "%,d".format(seen)) else tr(R.string.ds_none), style = MuseType.caption, color = Muse.textSecondary)
                }
                FamiliarSwitch(on, a.str("name") ?: id, !busy) { v ->
                    call("agents.ingest.set", buildJsonObject { put("agents", buildJsonObject { put(id, JsonPrimitive(v)) }) })
                }
            }
        }
    }
}

@Composable
fun DataSourcesPage() {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val l = rememberLoader { loadPage(g) }
    ReloadOn(l, "ingest.updated")
    var forget by remember { mutableStateOf<DataSource?>(null) }
    var busy by remember { mutableStateOf(false) }
    val setRead = { s: DataSource, v: Boolean ->
        l.data = l.data?.let { (xs, img) -> xs.map { if (it.source == s.source) it.copy(readEnabled = v) else it } to img } // 先改界面，失败重拉
        scope.launch {
            try { g.client.request("sources.set", buildJsonObject { put("source", s.source); put("read_enabled", v) }) }
            catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(userMessage(e)); l.reload() }
        }; Unit
    }
    val setDeviceRead = { s: DataSource, d: SourceDevice, v: Boolean ->
        l.data = l.data?.let { (xs, img) ->
            xs.map { x -> if (x.source == s.source) x.copy(devices = x.devices.map { if (it.id == d.id) it.copy(readEnabled = v) else it }) else x } to img
        }
        scope.launch {
            try { g.client.request("sources.set", buildJsonObject { put("source", s.source); put("device_id", d.id); put("read_enabled", v) }) }
            catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(userMessage(e)); l.reload() }
        }; Unit
    }
    Text(tr(R.string.ds_note), style = MuseType.caption, modifier = Modifier.padding(bottom = 8.dp))
    ImageReadCard(l.data?.second) { l.reload() }
    MediaTextCard()
    AgentIngestCard() // 读其他 AI 助手的会话（BUG-48）：常驻，不依赖 sources.list 里已有没有 agent.* 行
    val list = l.data?.first
    when {
        list == null && l.error != null -> ErrorState(tr(R.string.ds_failed), l::reload)
        list == null -> SkeletonCards(1)
        list.isEmpty() -> Text(tr(R.string.ds_empty), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.padding(vertical = 8.dp))
        else -> DataSourcesLogic.group(list).forEach { (k, xs) ->
            Text(tr(DataSourcesLogic.platformRes(k)), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
            MuseCard(padding = PaddingValues(0.dp)) {
                xs.forEachIndexed { i, s ->
                    // 分隔线从图标右缘起：与 SourceRow 里 16 + 20 + 12 的文字起始同一列
                    if (i > 0) HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(start = 48.dp))
                    SourceRow(s, onRead = { setRead(s, it) }, onForget = { forget = s })
                    if (s.readEnabled) DataSourcesLogic.deviceRows(s).forEach { (d, line) -> DeviceRow(s, d, line) { setDeviceRead(s, d, it) } }
                }
            }
        }
    }
    forget?.let { s ->
        val name = s.displayName()
        AlertDialog(
            onDismissRequest = { if (!busy) forget = null },
            title = { Text(tr(R.string.ds_forget_title_fmt, name), style = MuseType.cardTitle) },
            text = { Text(tr(R.string.ds_forget_body), style = MuseType.body, color = Muse.textSecondary) },
            confirmButton = {
                TextButton({
                    busy = true
                    scope.launch {
                        try {
                            val r = g.client.request("sources.forget", buildJsonObject { put("source", s.source) })
                            val kept = r.long("kept_claims") ?: 0
                            snack.show(tr(R.string.ds_forgot_fmt, name, "%,d".format(r.long("claims") ?: 0)) + if (kept > 0) tr(R.string.ds_forgot_kept_fmt, "%,d".format(kept)) else "")
                        } catch (e: CancellationException) { throw e } catch (e: Exception) { snack.show(userMessage(e)) }
                        busy = false; forget = null; l.reload()
                    }
                }, enabled = !busy) { Text(tr(R.string.delete), color = Muse.destructive) }
            },
            dismissButton = { TextButton({ forget = null }, enabled = !busy) { Text(tr(R.string.cancel), color = Muse.text) } },
            containerColor = Muse.surface,
        )
    }
}

/**
 * 数据源页的一行（真实组件）。3 步导览把 fixture 喂进来时用两个可选参数把它变成只读演示行，与 Web 侧给 `SourceRow`
 * 加 `updatedText` / `locked` 同一口径：
 *  - [updatedText]：覆盖「最近更新 …」那一行（导览要逐字写「更新于 刚刚」，那是两端约定的导览文案，不是真实页文案）；
 *  - [locked]：读取开关与「删除读到的内容」只画不接动作。
 */
@Composable
internal fun SourceRow(s: DataSource, onRead: (Boolean) -> Unit, onForget: () -> Unit, updatedText: String? = null, locked: Boolean = false) {
    val ctx = LocalContext.current
    val name = s.displayName()
    val st = DataSourcesLogic.status(s)
    Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 12.dp, top = 10.dp, bottom = 4.dp), verticalAlignment = Alignment.Top) {
        Icon(DataSourcesLogic.icon(s), null, Modifier.padding(top = 14.dp).size(20.dp), tint = Muse.textSecondary)
        Spacer(Modifier.size(12.dp))
        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(name, style = MuseType.list, modifier = Modifier.weight(1f), maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text(tr(R.string.ds_read), style = MuseType.caption, modifier = Modifier.padding(horizontal = 8.dp))
                FamiliarSwitch(s.readEnabled, tr(R.string.ds_read_fmt, name), !locked && st != SourceStatus.Unavailable, onRead)
            }
            DataSourcesLogic.statusRes(st)?.let { res ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(tr(res), style = MuseType.caption, color = if (st == SourceStatus.Error || st == SourceStatus.NeedPermission) Muse.warn else Muse.textSecondary)
                    if (st == SourceStatus.NeedPermission && DataSourcesLogic.canGrantHere(s)) LinkAction(tr(R.string.ds_grant), true, Modifier.padding(start = 8.dp)) { SysPerms.openAppDetails(ctx) }
                }
            }
            Text(DataSourcesLogic.progress(s).text(), style = MuseType.caption, color = Muse.textSecondary)
            s.notes.forEach { Text(it, style = MuseType.caption, color = Muse.warn) }
            // 导览演示行用 updatedText 逐字盖掉「最近更新 …」；真实行照旧读 lastSyncedAt
            val updated = updatedText ?: s.lastSyncedAt?.let { tr(R.string.ds_updated_fmt, fmtTime(it.toString())) }
            updated?.let { Text(it, style = MuseType.caption) }
            // 没读到东西就不出「删除读到的内容」；导览演示行（locked）整条不出
            if (!locked && DataSourcesLogic.hasRead(s)) LinkAction(tr(R.string.ds_forget), true, color = Muse.destructive, onClick = onForget)
        }
    }
}

@Composable
private fun DeviceRow(s: DataSource, d: SourceDevice, line: SrcLine, onRead: (Boolean) -> Unit) {
    val name = d.name.takeIf { it.isNotBlank() && it != d.id } ?: tr(R.string.unnamed_device)
    Row(Modifier.fillMaxWidth().padding(start = 48.dp, end = 12.dp, top = 4.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(name, style = MuseType.list, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(line.text(), style = MuseType.caption, color = Muse.textSecondary)
        }
        FamiliarSwitch(d.readEnabled, tr(R.string.ds_read_device_fmt, name, s.displayName()), true, onRead)
    }
}

@Composable
private fun LinkAction(text: String, enabled: Boolean, modifier: Modifier = Modifier, color: Color = Muse.accent, onClick: () -> Unit) {
    Text(text, style = MuseType.caption, color = if (enabled) color else Muse.textTertiary,
        modifier = modifier.clip(RoundedCornerShape(8.dp)).clickable(enabled = enabled, role = Role.Button, onClick = onClick).heightIn(min = 44.dp).padding(vertical = 12.dp, horizontal = 2.dp))
}
