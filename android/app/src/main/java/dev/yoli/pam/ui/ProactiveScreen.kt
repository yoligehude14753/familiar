// 「主动消息」设置页与「通知」入口（specs/proactive-ui.md §4，PU-01–PU-13；T-205 从哪些地方主动、你说过不要的事、暂时静音的类，原型 G57–G63）。
// 读写 Core proactive.settings / proactive.settings.update；事件 proactive.settings.updated 刷新；一改就存，乐观更新，失败回滚；连续拨动 500 ms 内只发最后一次。
// 入口：设置根页「后台」组里独立的「主动消息」行（core settings_rows.toml 的 proactive 行，挂在 proactive 模块上）→ Overlay.Proactive。
package dev.yoli.pam.ui

import android.Manifest
import android.app.TimePickerDialog
import android.content.Context
import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.Switch
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.SwitchDefaults
import androidx.compose.ui.semantics.Role
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.core.app.NotificationManagerCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.L
import dev.yoli.pam.R
import dev.yoli.pam.service.NotifyPrefs
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import kotlinx.serialization.json.putJsonObject
import java.util.TimeZone

data class ProCat(val key: String, val enabled: Boolean, val pausedUntil: String = "")

data class ProOffCat(val key: String, val label: String)

/** 连着没理先静着的一类：到 until 自动恢复；weakOnly = 只静把握不大的，要紧的照常 */

/** Core 给的 ISO 时间（带用户时区）按它自己的钟点显示，和 Core 实际生效的时刻、web 的写法一致（不换成设备时区）。
 *  中文「10月31日周五 00:00」，英文「Fri, Oct 31, 00:00」；过期或读不懂返回 null */
fun coreTimeLabel(iso: String): String? {
    if (iso.isBlank()) return null
    val t = runCatching { java.time.OffsetDateTime.parse(iso) }.getOrNull() ?: return null
    if (!t.toInstant().isAfter(java.time.Instant.now())) return null
    val loc = dev.yoli.pam.L.locale()
    val pattern = if (loc.language == "zh") "M月d日EEE HH:mm" else "EEE, MMM d, HH:mm"
    return t.format(java.time.format.DateTimeFormatter.ofPattern(pattern, if (loc.language == "zh") java.util.Locale.CHINA else java.util.Locale.US))
}
data class ProSettings(
    val enabled: Boolean,
    val quietOn: Boolean, val start: String, val end: String, val timezone: String,
    val categories: List<ProCat>, val noted: List<String>, val snoozeUntil: String = "", val learned: Boolean = false,
    /** 什么算值得说：urgent / worth / interesting 三个档；旧 Core 没有时为空串，不显示选择 */
    val speakUp: String = "",
    /** 从哪些地方主动：六个来源开关（旧 Core 没有 → 空，整节不显示） */
    val sources: List<ProSource> = emptyList(),
    /** 你说过不要的事，新的在前；旧 Core 没有 → null，整节不显示 */
    val dont: List<ProDontRow>? = null,
    /** 他亲手关掉的旧类别（设置页不再列十一个类别）：列在「暂时静音的类」里能恢复 */
    val offCats: List<ProOffCat> = emptyList(),
) {
    /** 暂停到的时间文字；没暂停或已过期返回 null */
    fun snoozeLabel(): String? = coreTimeLabel(snoozeUntil)

    companion object {
        fun of(j: JsonObject): ProSettings {
            val q = j.obj("quiet_hours")
            return ProSettings(
                enabled = j.bool("enabled") ?: true,
                quietOn = q?.bool("enabled") ?: true, start = q?.str("start") ?: "23:00", end = q?.str("end") ?: "08:00",  // 兜底同 Core / web 默认
                timezone = j.str("timezone") ?: "",
                categories = j.objs("categories").mapNotNull { c -> c.str("key")?.let { ProCat(it, c.bool("enabled") ?: true, c.str("paused_until") ?: "") } },
                noted = (j["noted_preferences"] as? kotlinx.serialization.json.JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.content } ?: emptyList(),
                snoozeUntil = j.str("snooze_until") ?: "",
                learned = q?.bool("learned") ?: false,
                speakUp = j.str("speak_up")?.takeIf { it in SPEAK_UP } ?: "",
                sources = ProDont.sources(j), dont = ProDont.rows(j),
                offCats = j.objs("off_categories").mapNotNull { c -> c.str("key")?.let { ProOffCat(it, c.str("label") ?: it) } },
            )
        }
    }
}

fun proactiveSummary(s: ProSettings): String = when {
    !s.enabled -> tr(R.string.pro_off)
    s.snoozeLabel() != null -> tr(R.string.pro_snoozed_fmt, s.snoozeLabel()!!)
    else -> {
        val cap = tr(R.string.pro_on)
        if (s.quietOn) tr(R.string.pro_summary_quiet_fmt, cap, L.app?.let { clock(it, s.start) } ?: s.start, L.app?.let { clock(it, s.end) } ?: s.end) else cap  // 与行内同一钟点格式（跟随系统 12/24 小时制）
    }
}

/** 三个档（顺序 = 分段按钮顺序）：名字、选中时的一句话 */
val SPEAK_UP = listOf("urgent", "worth", "interesting")
private val SPEAK_UP_TEXT = mapOf(
    "urgent" to (R.string.pro_speak_urgent to R.string.pro_speak_urgent_d),
    "worth" to (R.string.pro_speak_worth to R.string.pro_speak_worth_d),
    "interesting" to (R.string.pro_speak_interesting to R.string.pro_speak_interesting_d),
)

/** 「什么算值得说」下面最多一句：选中那档我会怎么做（第一人称）。内部怎么判断、怎么克制不写给他看（用户 11-12）；旧 Core 没有 speak_up 时不写 */
fun disturbNote(s: ProSettings): String = SPEAK_UP_TEXT[s.speakUp]?.let { tr(it.second) } ?: ""

private sealed interface ProLoad { data object Loading : ProLoad; data object Failed : ProLoad; data object Unsupported : ProLoad; data class Ok(val s: ProSettings) : ProLoad }

/** 读设置并跟随 proactive.settings.updated；Core 太旧（unknown_method）时 Unsupported */
@Composable
private fun rememberProactive(): Pair<ProLoad, (ProLoad) -> Unit> {
    val g = LocalGraph.current
    var st by remember { mutableStateOf<ProLoad>(ProLoad.Loading) }
    var tick by remember { mutableIntStateOf(0) }
    val conn by g.client.state.collectAsStateWithLifecycle()
    val online = conn is ConnState.Connected
    LaunchedEffect(tick, online) {
        if (!online) return@LaunchedEffect  // 没连上不发请求：页面显示离线态（PU-10），连上后自动读
        st = try { ProLoad.Ok(ProSettings.of(g.client.request("proactive.settings"))) }
        catch (e: CancellationException) { throw e }
        catch (e: RpcException) { if (e.code == "unknown_method") ProLoad.Unsupported else if (st is ProLoad.Ok) st else ProLoad.Failed }
        catch (e: Exception) { if (st is ProLoad.Ok) st else ProLoad.Failed }
    }
    LaunchedEffect(Unit) { g.client.events.collect { if (it.event == "proactive.settings.updated") st = ProLoad.Ok(ProSettings.of(it.payload)) } }
    return st to { v -> if (v is ProLoad.Loading) tick++ else st = v }
}

// ---------- 设置 › 通知 ----------

/** 「通知」子页里本区的部分：系统通知提示条 + 「主动消息」行（灰字摘要）；Core 太旧时不显示这一行 */
@Composable
fun NotificationsProactive(showBanner: Boolean = true, onProactive: () -> Unit) {
    val (st, _) = rememberProactive()
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        if (showBanner) NotifyOffBanner()  // 「通知」页把授权状态写在「允许通知」行上（settings-notify-appearance §3.5），传 false
        if (st !is ProLoad.Unsupported) MuseCard(padding = PaddingValues(0.dp)) {
            Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(onClickLabel = tr(R.string.pro_title), onClick = onProactive).padding(horizontal = 16.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                Icon(FamiliarIcons.chat, null, Modifier.size(24.dp), tint = Muse.textSecondary)
                Text(tr(R.string.pro_title), style = MuseType.body, modifier = Modifier.weight(1f))
                // 摘要限宽并省略，窄屏上不挤掉标题
                (st as? ProLoad.Ok)?.let { Text(proactiveSummary(it.s), style = MuseType.caption, maxLines = 1, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis, modifier = Modifier.widthIn(max = 190.dp)) }
                Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
            }
        }
    }
}

private fun notifOn(ctx: Context) = NotificationManagerCompat.from(ctx).areNotificationsEnabled()

private const val NOTIF_ASKED = "notif_perm_asked"

/** 申请过系统通知权限就记一笔（首次引导、「通知」页、本页提示条都调），之后不再当“还没问过” */
fun markNotifAsked(ctx: Context) {
    ctx.getSharedPreferences(NotifyPrefs.FILE, Context.MODE_PRIVATE).edit().putBoolean(NOTIF_ASKED, true).apply()
    dev.yoli.pam.node.PermGuide.io(ctx).markGuided("notifications") // 首启批量申请里不再问第二遍
}

fun openAppNotifSettings(ctx: Context) {
    runCatching { ctx.startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, ctx.packageName).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
}

/** 系统通知授权（PU-09）：「通知」页的「允许通知」行和本页提示条共用这一份。
 *  on = 系统允许；undecided = Android 13+ 还没问过（没记过一笔，且系统也不要求先解释）；
 *  request()：还没问过就弹权限框，系统没弹框直接拒（以前拒过）时打开本 App 的通知设置；问过就直接打开通知设置。 */
class NotifPerm(val on: Boolean, val undecided: Boolean, val request: () -> Unit)

@Composable
fun rememberNotifPerm(onGranted: () -> Unit = {}): NotifPerm {
    val ctx = LocalContext.current
    val sp = remember { ctx.getSharedPreferences(NotifyPrefs.FILE, Context.MODE_PRIVATE) }
    var tick by remember { mutableIntStateOf(0) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) { tick++ }
    val act = remember(ctx) { generateSequence(ctx) { (it as? android.content.ContextWrapper)?.baseContext }.filterIsInstance<android.app.Activity>().firstOrNull() }
    val rationale = { act?.let { androidx.core.app.ActivityCompat.shouldShowRequestPermissionRationale(it, Manifest.permission.POST_NOTIFICATIONS) } ?: false }
    val on = remember(tick) { notifOn(ctx) }
    val undecided = remember(tick) { !on && Build.VERSION.SDK_INT >= 33 && !sp.getBoolean(NOTIF_ASKED, false) && !rationale() }
    var rationaleBefore by remember { mutableStateOf(false) }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        // 申请前后都不要求解释且没拿到 = 系统没弹框，直接打开本 App 的通知设置，不让人点了没反应
        if (ok) onGranted() else if (!rationaleBefore && !rationale()) openAppNotifSettings(ctx)
        tick++
    }
    return NotifPerm(on, undecided) {
        if (undecided) { markNotifAsked(ctx); rationaleBefore = rationale(); launcher.launch(Manifest.permission.POST_NOTIFICATIONS) }
        else openAppNotifSettings(ctx)
    }
}

/** 系统通知关着时的提示条（PU-09）：还没问过写“还没允许”，拒过写“已关闭”；「去开启」见 rememberNotifPerm */
@Composable
fun NotifyOffBanner() {
    val perm = rememberNotifPerm()
    if (perm.on) return
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(Muse.fill).padding(horizontal = 14.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Icon(FamiliarIcons.warn, null, tint = Muse.accent, modifier = Modifier.size(20.dp))
        Text(tr(if (perm.undecided) R.string.pro_sys_not_asked else R.string.pro_sys_off), style = MuseType.body, modifier = Modifier.weight(1f))
        Pill(tr(R.string.pro_turn_on), perm.request, compact = true)
    }
}

// ---------- 主动消息页 ----------

@Composable
fun ProactiveScreen(onBack: () -> Unit, onAdjustInChat: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val ctx = LocalContext.current
    val (st, setSt) = rememberProactive()
    val conn by g.client.state.collectAsStateWithLifecycle()
    val offline = conn !is ConnState.Connected
    var showAll by remember { mutableStateOf(false) }
    var draft by remember { mutableStateOf<Pair<String, String>?>(null) } // 安静时段草稿：开始=结束时不保存
    val pendingJobs = remember { mutableMapOf<String, Job>() }
    var good by remember { mutableStateOf<ProSettings?>(null) } // 最后一次 Core 确认过的值，失败时本键回到它
    LaunchedEffect(st) { (st as? ProLoad.Ok)?.let { if (pendingJobs.values.none { it.isActive }) good = it.s } }
    val curSt by androidx.compose.runtime.rememberUpdatedState(st)

    /** 乐观更新 + 同一键 500 ms 内只发最后一次。失败只把这一键（restore 指定的字段）回到 Core 确认过的值，别的键还在等的改动不动；
     *  成功时别的键还在等就先不整份覆盖（免得把它们的乐观值闪回去），最后一个回来的整份落定 */
    fun save(key: String, next: ProSettings, patch: JsonObject, onOk: () -> Unit = {}, restore: ProSettings.(ProSettings) -> ProSettings) {
        setSt(ProLoad.Ok(next))
        pendingJobs[key]?.cancel()
        pendingJobs[key] = scope.launch {
            delay(500)
            val others = { pendingJobs.any { (k, j) -> k != key && j.isActive } }
            try {
                val r = ProSettings.of(g.client.request("proactive.settings.update", patch)); good = r
                val cur = (curSt as? ProLoad.Ok)?.s
                if (!others() || cur == null) setSt(ProLoad.Ok(r)) else setSt(ProLoad.Ok(cur.restore(r)))
                onOk()
            }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) {
                val cur = (curSt as? ProLoad.Ok)?.s; val g0 = good
                if (cur != null && g0 != null) setSt(ProLoad.Ok(cur.restore(g0)))
                snack.show(tr(R.string.pnt_save_failed), tr(R.string.retry)) { save(key, next, patch, onOk, restore) }
            }
        }
    }

    /** 撤回一行「你说过不要的事」：成功后提示「已撤回…」，10 分钟内点「撤销」原样放回 */
    fun withdraw(s: ProSettings, r: ProDontRow) {
        save("dont." + r.id, s.copy(dont = s.dont?.filter { it.id != r.id }), buildJsonObject { putJsonArray("dont_withdraw") { add(JsonPrimitive(r.id)) } },
            onOk = {
                snack.show(ProDont.withdrawn(r).text(), tr(R.string.undo)) {
                    scope.launch {
                        try { setSt(ProLoad.Ok(ProSettings.of(g.client.request("proactive.settings.update", buildJsonObject { putJsonArray("dont_undo") { add(JsonPrimitive(r.id)) } })))) }
                        catch (e: CancellationException) { throw e }
                        catch (e: Exception) { snack.show(tr(R.string.pnt_undo_failed)) }
                    }
                }
            }) { g -> copy(dont = g.dont) }
    }

    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        SubHead(tr(R.string.pro_title), onBack)
        Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.TopCenter) {
            LazyColumn(Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxSize(), contentPadding = PaddingValues(start = 14.dp, end = 14.dp, bottom = 32.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                val s = (st as? ProLoad.Ok)?.s
                when {
                    s == null && offline && st !is ProLoad.Unsupported -> {  // 没连上、也没读到过：页顶提示 + 不动的灰骨架（PU-10），连上后自动读
                        item { Text(tr(R.string.pro_offline), style = MuseType.caption) }
                        item { MuseCard(padding = PaddingValues(0.dp), modifier = Modifier.alpha(0.45f)) { repeat(3) { ProSkel() } } }
                    }
                    s == null && st is ProLoad.Loading -> item { MuseCard(padding = PaddingValues(0.dp)) { repeat(3) { ProSkel() } } }
                    s == null -> item {
                        Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text(tr(R.string.pro_load_failed), style = MuseType.body)
                            Pill(tr(R.string.retry), { setSt(ProLoad.Loading) }, compact = true)
                        }
                    }
                    else -> {
                        if (offline) item { Text(tr(R.string.pro_offline), style = MuseType.caption) }
                        item { NotifyOffBanner() }
                        item {
                            MuseCard(padding = PaddingValues(0.dp)) {
                                SwitchRow(tr(R.string.pro_master), tr(if (s.enabled) R.string.pro_master_on else R.string.pro_master_off), s.enabled, !offline) {
                                    save("enabled", s.copy(enabled = it), buildJsonObject { put("enabled", it) }) { g -> copy(enabled = g.enabled) }
                                }
                                val sn = s.snoozeLabel()
                                if (s.enabled && sn != null) {
                                    Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                                        Column(Modifier.weight(1f)) {
                                            Text(tr(R.string.pro_snoozed_fmt, sn), style = MuseType.cardTitle)
                                            Text(tr(R.string.pro_snoozed_d), style = MuseType.caption)
                                        }
                                        Pill(tr(R.string.pro_unsnooze), { save("snooze", s.copy(snoozeUntil = ""), buildJsonObject { put("snooze_until", "") }) { g -> copy(snoozeUntil = g.snoozeUntil) } }, enabled = !offline, compact = true)
                                    }
                                }
                            }
                        }
                        val dim = offline || !s.enabled
                        item {
                            Column(Modifier.alpha(if (dim) 0.45f else 1f)) {
                                Text(tr(R.string.pro_when), style = MuseType.section, modifier = Modifier.padding(top = 8.dp, bottom = 8.dp))
                                MuseCard(padding = PaddingValues(0.dp)) {
                                    SpeakUpRow(s, !dim) { v ->
                                        save("speak_up", s.copy(speakUp = v), buildJsonObject { put("speak_up", v) }) { g -> copy(speakUp = g.speakUp) }
                                    }
                                    HorizontalDivider(color = Muse.divider)
                                    SwitchRow(tr(R.string.pro_quiet), tr(R.string.pro_quiet_d), s.quietOn, !dim) {
                                        save("quiet.enabled", s.copy(quietOn = it), buildJsonObject { putJsonObject("quiet_hours") { put("enabled", it) } }) { g -> copy(quietOn = g.quietOn) }
                                    }
                                    if (s.quietOn) {
                                        val d = draft ?: (s.start to s.end)
                                        fun pick(isStart: Boolean) {
                                            val cur = (if (isStart) d.first else d.second).split(":").map { it.toIntOrNull() ?: 0 }
                                            // 原生选择器能选任意分钟，选几分就存几分，不偷偷取整；12/24 小时制跟随系统设置
                                            TimePickerDialog(ctx, { _, h, m ->
                                                val v = "%02d:%02d".format(h, m)
                                                val nd = if (isStart) v to d.second else d.first to v
                                                draft = nd
                                                if (nd.first != nd.second) {
                                                    draft = null
                                                    save("quiet.time", s.copy(start = nd.first, end = nd.second, learned = false), buildJsonObject { putJsonObject("quiet_hours") { put("start", nd.first); put("end", nd.second) } }) { g -> copy(start = g.start, end = g.end, learned = g.learned) }
                                                }
                                            }, cur.getOrElse(0) { 0 }, cur.getOrElse(1) { 0 }, android.text.format.DateFormat.is24HourFormat(ctx)).show()
                                        }
                                        HorizontalDivider(color = Muse.divider)
                                        TimeRow(tr(R.string.pro_starts), clock(ctx, d.first), !dim) { pick(true) }
                                        HorizontalDivider(color = Muse.divider)
                                        TimeRow(tr(R.string.pro_ends), clock(ctx, d.second), !dim) { pick(false) }
                                        val note = tzNote(s.timezone)
                                        if (d.first == d.second || note != null || s.learned) Column(Modifier.padding(horizontal = 16.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                            if (d.first == d.second) Text(tr(R.string.pro_same_time), style = MuseType.caption.copy(color = Muse.destructive))
                                            if (s.learned && d.first != d.second) Text(tr(R.string.pro_quiet_learned), style = MuseType.caption)
                                            note?.let { Text(it, style = MuseType.caption) }
                                        }
                                    }
                                }
                            }
                        }
                        if (s.sources.isNotEmpty()) item {
                            Column(Modifier.alpha(if (dim) 0.45f else 1f)) {
                                Text(tr(R.string.pnt_sources_title), style = MuseType.section, modifier = Modifier.padding(top = 8.dp, bottom = 8.dp))
                                MuseCard(padding = PaddingValues(0.dp)) {
                                    s.sources.forEachIndexed { i, c ->
                                        if (i > 0) HorizontalDivider(color = Muse.divider)
                                        SourceRow(tr(ProDont.SOURCES.getValue(c.key)), c.enabled, !dim) { v ->
                                            save("src." + c.key, s.copy(sources = s.sources.map { if (it.key == c.key) it.copy(enabled = v) else it }),
                                                buildJsonObject { putJsonArray("sources") { add(buildJsonObject { put("key", c.key); put("enabled", v) }) } }) { g ->
                                                copy(sources = sources.map { x -> if (x.key == c.key) g.sources.firstOrNull { it.key == c.key } ?: x else x })
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        s.dont?.let { rows -> item {
                            Column(Modifier.alpha(if (dim) 0.45f else 1f)) {
                                Text(tr(R.string.pnt_title), style = MuseType.section, modifier = Modifier.padding(top = 8.dp, bottom = 8.dp))
                                MuseCard(padding = PaddingValues(0.dp)) {
                                    if (rows.isEmpty()) Text(tr(R.string.pnt_empty), style = MuseType.caption, modifier = Modifier.padding(16.dp))
                                    rows.forEachIndexed { i, r ->
                                        if (i > 0) HorizontalDivider(color = Muse.divider)
                                        val (meta, said) = ProDont.meta(r)
                                        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                            Column(Modifier.weight(1f)) {
                                                Text(r.what, style = MuseType.body)
                                                Text(meta.joinToString(" · ") { it.text() }, style = MuseType.caption)
                                                said?.let { Text(it.text(), style = MuseType.caption) }
                                            }
                                            Pill(tr(R.string.pnt_withdraw), { withdraw(s, r) }, enabled = !dim, compact = true)
                                        }
                                    }
                                }
                            }
                        } }
                        if (s.offCats.isNotEmpty()) item {
                            Column(Modifier.alpha(if (dim) 0.45f else 1f)) {
                                Text(tr(R.string.pro_quiet_title), style = MuseType.section, modifier = Modifier.padding(top = 8.dp, bottom = 8.dp))
                                MuseCard(padding = PaddingValues(0.dp)) {
                                    s.offCats.forEachIndexed { i, c ->
                                        if (i > 0) HorizontalDivider(color = Muse.divider)
                                        Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp), verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                            Column(Modifier.weight(1f)) {
                                                Text(c.label, style = MuseType.body)
                                                Text(tr(R.string.pnt_cat_off), style = MuseType.caption)
                                            }
                                            Pill(tr(R.string.pro_quiet_restore), {
                                                save("cat." + c.key, s.copy(offCats = s.offCats.filter { it.key != c.key }),
                                                    buildJsonObject { putJsonArray("categories") { add(buildJsonObject { put("key", c.key); put("enabled", true) }) } }) { g -> copy(offCats = g.offCats) }
                                            }, enabled = !dim, compact = true)
                                        }
                                    }
                                }
                            }
                        }
                        item {
                            Text(tr(R.string.pro_noted), style = MuseType.section, modifier = Modifier.padding(top = 8.dp, bottom = 8.dp))
                            MuseCard(padding = PaddingValues(0.dp)) {
                                val list = if (showAll) s.noted else s.noted.take(20)
                                if (list.isEmpty()) Text(tr(R.string.pro_noted_empty), style = MuseType.caption, modifier = Modifier.padding(16.dp))
                                list.forEachIndexed { i, p ->
                                    if (i > 0) HorizontalDivider(color = Muse.divider)
                                    Text(p, style = MuseType.body, modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp))
                                }
                                if (!showAll && s.noted.size > 20) {
                                    HorizontalDivider(color = Muse.divider)
                                    Text(tr(R.string.pro_show_all), style = MuseType.body.copy(color = Muse.accent), modifier = Modifier.fillMaxWidth().clickable { showAll = true }.padding(horizontal = 16.dp, vertical = 12.dp))
                                }
                                HorizontalDivider(color = Muse.divider)
                                Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable { onAdjustInChat(tr(R.string.pro_prefill)) }.padding(horizontal = 16.dp),
                                    verticalAlignment = Alignment.CenterVertically) {
                                    Text(tr(R.string.pro_adjust), style = MuseType.cardTitle, modifier = Modifier.weight(1f))
                                    Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary)
                                }
                            }
                        }
                    }
                }
            }
        }
    }

}

/** 来源开关一行：只有名字（G57），整行是一个开关 */
@Composable
private fun SourceRow(title: String, on: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) = SwitchRow(title, "", on, enabled, onChange)

@Composable
private fun SwitchRow(title: String, desc: String, on: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    // 整行是一个开关（role = Switch）：读屏只停一次，读标题、说明和开关状态；Switch 本身不再单独响应
    Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).toggleable(value = on, enabled = enabled, role = Role.Switch) { onChange(it) }.padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Column(Modifier.weight(1f)) {
            Text(title, style = MuseType.cardTitle)
            if (desc.isNotEmpty()) Text(desc, style = MuseType.caption, modifier = Modifier.padding(top = 2.dp))
        }
        Switch(on, null, enabled = enabled,
            colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, checkedThumbColor = Muse.surface, uncheckedTrackColor = Muse.fill, uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
    }
}

@Composable
private fun TimeRow(label: String, value: String, enabled: Boolean, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(enabled = enabled, onClick = onClick).padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label, style = MuseType.cardTitle, modifier = Modifier.weight(1f))
        Text(value, style = MuseType.body.copy(color = Muse.accent))
    }
}

@Composable
private fun segColors() = SegmentedButtonDefaults.colors(
    activeContainerColor = Muse.accentSoft, activeContentColor = Muse.accent, activeBorderColor = Muse.accent,
    inactiveContainerColor = androidx.compose.ui.graphics.Color.Transparent, inactiveContentColor = Muse.textSecondary, inactiveBorderColor = Muse.divider,
)

/** 分段里的字不带固定颜色，跟着 segColors 的选中 / 未选中色走；选中的加粗 */
private fun segText(on: Boolean) = MuseType.body.copy(color = androidx.compose.ui.graphics.Color.Unspecified,
    fontWeight = if (on) androidx.compose.ui.text.font.FontWeight.SemiBold else androidx.compose.ui.text.font.FontWeight.Normal)

/** 「什么算值得说」：三个档 + 选中那档的一句话；旧 Core 没有 speak_up 时只有标题 */
@Composable
private fun SpeakUpRow(s: ProSettings, enabled: Boolean, onPick: (String) -> Unit) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(tr(R.string.pro_speak), style = MuseType.cardTitle)
        disturbNote(s).takeIf { it.isNotEmpty() }?.let { Text(it, style = MuseType.caption) }
        if (s.speakUp.isNotEmpty()) SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
            SPEAK_UP.forEachIndexed { i, v ->
                SegmentedButton(selected = s.speakUp == v, onClick = { if (s.speakUp != v) onPick(v) }, enabled = enabled,
                    shape = SegmentedButtonDefaults.itemShape(i, SPEAK_UP.size), colors = segColors(), icon = {}) {
                    Text(tr(SPEAK_UP_TEXT.getValue(v).first), style = segText(s.speakUp == v), maxLines = 1)
                }
            }
        }
    }
}

@Composable
private fun ProSkel() {
    Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(width = 160.dp, height = 12.dp).clip(RoundedCornerShape(6.dp)).background(Muse.skeleton))
    }
}

/** Core 时区和设备不同时的说明：本地化时区名，不显示原始 id；钟点相同不提示 */
private fun tzNote(tz: String): String? {
    if (tz.isBlank()) return null
    val here = TimeZone.getDefault()
    val now = System.currentTimeMillis()
    val m = Regex("^([+-])(\\d{2}):(\\d{2})$").find(tz)
    if (m != null) {
        val off = (if (m.groupValues[1] == "-") -1 else 1) * (m.groupValues[2].toInt() * 60 + m.groupValues[3].toInt())
        if (off * 60_000 == here.getOffset(now)) return null
        return tr(R.string.pro_tz_fmt, "UTC${m.groupValues[1]}${m.groupValues[2].toInt()}" + if (m.groupValues[3] != "00") ":" + m.groupValues[3] else "")
    }
    if ('/' !in tz && tz != "UTC" && tz != "GMT") return null // CST 之类的缩写有歧义（会被当成美国中部时间），不猜
    val z = TimeZone.getTimeZone(tz)
    if (z.id == "GMT" && tz != "GMT") return null // 不认识的 id
    if (z.id == here.id || z.getOffset(now) == here.getOffset(now)) return null
    return tr(R.string.pro_tz_fmt, z.getDisplayName(z.inDaylightTime(java.util.Date(now)), TimeZone.LONG, dev.yoli.pam.L.locale()))
}

/** "HH:MM" 按系统 12/24 小时制显示（和时间选择器一致）；解析不了原样给 */
private fun clock(ctx: Context, hhmm: String): String {
    val p = hhmm.split(":").mapNotNull { it.toIntOrNull() }
    if (p.size != 2) return hhmm
    val c = java.util.Calendar.getInstance().apply { set(java.util.Calendar.HOUR_OF_DAY, p[0]); set(java.util.Calendar.MINUTE, p[1]) }
    return android.text.format.DateFormat.getTimeFormat(ctx).format(c.time)
}
