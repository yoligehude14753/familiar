// 动态页：按日期分组的卡片（ui/feed/FeedCard：类目、标题、一句结论、来源一行；点开底部面板看要点 / 全文、来源、为什么）。下拉刷新（重拉 feed.list）、右上角重新生成（生成中顶部骨架屏）、
// 反应即时反馈（乐观更新 + 弹跳 + 失败回滚）、Discuss 进行中再跳会话、
// 曝光：卡片露出 ≥60% 且停留 ≥800 ms 才记一次，2 s 批量上报 feed.units.seen（带平均 dwell_ms）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.content.Intent
import android.net.Uri
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateContentSize
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.foundation.layout.Box
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.layout.layout
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.foundation.border
import androidx.compose.ui.draw.shadow
import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import androidx.compose.foundation.layout.widthIn
import dev.yoli.pam.ui.feed.CardPoints
import dev.yoli.pam.ui.feed.CardTag
import dev.yoli.pam.ui.feed.CardTagChip
import dev.yoli.pam.ui.feed.FeedCard
import dev.yoli.pam.ui.feed.FeedCardLogic
import dev.yoli.pam.ui.feed.feedDayLabel

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun FeedScreen(onDiscuss: (String) -> Unit, focusUnit: String? = null, onFocused: () -> Unit = {},
               onOpenArtifact: (String, String?) -> Unit = { _, _ -> }, onLocate: (String?, String?) -> Unit = { _, _ -> }) {
    val g = LocalGraph.current
    val act = rememberAction()
    val snack = LocalSnack.current
    var autoGenerating by remember { mutableStateOf(false) } // feed.list generating：Core 已自动开写（不用点「生成一期」）
    val l = rememberLoader { g.client.request("feed.list").also { autoGenerating = it.bool("generating") == true }.let { FeedCardLogic.days(it) } } // 按 Core 的 days 分好组：日期倒序，同一天的几期一组
    if (l.data == null) g.jobs.feedCache?.let { l.data = FeedCardLogic.days(it) } // 预取（net/Jobs.kt）：先显示缓存，加载完再替换
    ReloadOn(l, "feed.updated")
    val job = rememberJob("feed") // job.progress：分阶段进度（定时生成也会推）
    val reactions = remember { mutableStateMapOf<String, String?>() }
    val receipts = remember { mutableStateMapOf<String, String>() }
    var tune by remember { mutableStateOf(false) } // 调整我的动态（你在聊天里说过）
    var regenerating by remember { mutableStateOf(false) }
    var discussing by remember { mutableStateOf<String?>(null) }
    var pulling by remember { mutableStateOf(false) }
    val list = rememberLazyListState()
    var detailId by remember { mutableStateOf<String?>(null) }
    val seen = remember { mutableSetOf<String>() }
    // 无限流（feedstream.next，模块 feed_stream）：期刊下面接着刷搜集卡。离底 4 张要下一批；busy 3 s、exhausted 60 s 后再要，stream_ready 立刻再要
    val streamOn = LocalModules.current.isOn("feed_stream")
    val streamUnits = remember { mutableStateListOf<JsonObject>() }
    val removed = remember { mutableStateListOf<String>() } // 本机刚删的（feed.unit.delete），重拉前先藏；别的设备删的随 feed.updated 重拉
    var streamState by remember { mutableStateOf("idle") } // idle / loading / busy / exhausted / error
    val streamScope = rememberCoroutineScope()
    fun loadStream() {
        if (!streamOn || streamState == "loading") return
        streamState = "loading"
        streamScope.launch {
            streamState = try {
                val r = g.client.request("feedstream.next", jsonOf("have" to streamUnits.mapNotNull { it.str("unit_id") }), timeoutMs = 120_000)
                val have = streamUnits.mapNotNull { it.str("unit_id") }.toSet()
                val fresh = r.objs("units").filter { it.str("unit_id") !in have }
                streamUnits.addAll(fresh)
                if (fresh.isNotEmpty()) "idle" else if (r.str("done") == "busy") "busy" else "exhausted"
            } catch (e: Exception) { "error" }
        }
    }
    if (streamOn) {
        LaunchedEffect(list, l.data) {
            snapshotFlow { list.layoutInfo.let { (it.visibleItemsInfo.lastOrNull()?.index ?: 0) >= it.totalItemsCount - 4 } }.collect { near -> if (near && l.data != null && streamState == "idle") loadStream() }
        }
        LaunchedEffect(streamState) {
            when (streamState) {
                "busy" -> { delay(3000); streamState = "idle" }
                "exhausted" -> { delay(60_000); streamState = "idle" }
                "idle" -> list.layoutInfo.let { if (l.data != null && (it.visibleItemsInfo.lastOrNull()?.index ?: 0) >= it.totalItemsCount - 4) loadStream() } // 一批不够填满屏幕：接着要
            }
        }
        LaunchedEffect(Unit) { g.client.events.collect { e ->
            if (e.event != "feed.updated") return@collect
            if (e.payload.str("change") == "stream_ready" && (streamState == "busy" || streamState == "exhausted")) streamState = "idle"
            if (e.payload.str("change") == "unit_deleted") e.payload.str("unit_id")?.let { id -> streamUnits.removeAll { it.str("unit_id") == id } }
        } }
    }
    LaunchedEffect(l.loading) { if (!l.loading) pulling = false }
    SeenReporter(list, seen)
    // 定位到某条动态（H-04）：搜索结果、主动推送的「那条动态」卡传 focusUnit；列表出来后滚到正中、整条闪 2 秒（同聊天定位 E30）
    var flashUnit by remember { mutableStateOf<String?>(null) }
    val reduce = LocalReduceMotion.current
    LaunchedEffect(focusUnit, l.data) {
        val want = focusUnit ?: return@LaunchedEffect
        val days = l.data ?: return@LaunchedEffect
        // 与下面 LazyColumn 的 item 顺序一致：title、(gen)、每天的标题 + 当天各条
        var idx = 1 + if (regenerating || job != null || autoGenerating) 1 else 0
        var at = -1
        for ((_, group) in days) { idx++; for (u in group.flatMap { it.objs("units") }) { if (u.str("unit_id") !in removed) { if (u.str("unit_id") == want) at = idx; idx++ } } }
        if (at < 0) { onFocused(); snack.show(tr(R.string.feed_unit_not_found)); return@LaunchedEffect }
        list.scrollToItem(at)
        list.layoutInfo.let { info -> info.visibleItemsInfo.firstOrNull { it.index == at }?.let { item ->
            val d = (item.offset + item.size / 2 - (info.viewportStartOffset + info.viewportEndOffset) / 2).toFloat()
            if (reduce) list.scrollBy(d) else list.animateScrollBy(d)
        } }
        flashUnit = want
        onFocused()
    }
    LaunchedEffect(flashUnit) {
        if (flashUnit != null) { delay(2000); flashUnit = null }
    }

    val failText = tr(R.string.msg_delete_failed)
    // 一张卡（期刊和无限流共用）；visible 给 B 站视频「划走就关」用
    val card: @Composable (JsonObject, Boolean) -> Unit = { u, detail ->
        val uid = u.str("unit_id") ?: ""
        if (u.bool("seen") == true) seen += uid
        val cur = if (reactions.containsKey(uid)) reactions[uid] else feedEmoji(u.str("reaction"))
        val visible by remember(uid, detail) { androidx.compose.runtime.derivedStateOf { detail || (detailId == null && list.layoutInfo.visibleItemsInfo.any { it.key == "u_$uid" }) } }
        val out = feedOutputCard(u)
        UnitCard(u, cur, discussing == uid, Modifier, flashing = flashUnit == uid, receipt = receipts[uid], visible = visible,
            detail = detail, onOpenDetail = { detailId = uid }, onCloseDetail = { detailId = null },
            onOpenFull = out?.let { o -> { onOpenArtifact(o.artifactId, u.str("title")) } }, onBack = out?.back()?.let { (s, m) -> { onLocate(s, m) } },
            onReact = { picked ->
                val prev = cur
                val next = Reactions.next(cur, picked)
                reactions[uid] = next
                receipts.remove(uid)
                act {
                    // Core 用模型解读这个表情（feed.reaction_read），回一句回执显示在卡底（约 2 s），6 秒后收起
                    val r = try { g.client.request("feed.unit.reaction", jsonOf("unit_id" to uid, "reaction" to next), timeoutMs = 20_000) }
                            catch (e: Exception) { reactions[uid] = prev; throw e }
                    (r["reading"] as? JsonObject)?.str("receipt")?.takeIf { it.isNotBlank() }?.let { rc ->
                        receipts[uid] = rc
                        kotlinx.coroutines.delay(6000); if (receipts[uid] == rc) receipts.remove(uid)
                    }
                }
            },
            // 删除：老 Core 不带 deletable 就不出；失败同聊天删消息的提示
            onDelete = if (u.bool("deletable") == true) ({
                act {
                    val ok = try { g.client.request("feed.unit.delete", jsonOf("unit_id" to uid)); true } catch (e: Exception) { false }
                    if (ok) { removed += uid; streamUnits.removeAll { it.str("unit_id") == uid } } else snack.show(failText)
                }
            }) else null,
            onDiscuss = {
                discussing = uid
                act {
                    try { g.client.request("feed.unit.discuss", jsonOf("unit_id" to uid)).str("session_id")?.let(onDiscuss) }
                    finally { discussing = null }
                }
            },
        )
    }

    PullToRefreshBox(isRefreshing = pulling, onRefresh = { pulling = true; l.reload() }, modifier = Modifier.fillMaxSize()) {
        LazyColumn(Modifier.fillMaxSize(), state = list, contentPadding = PaddingValues(bottom = 24.dp)) {
            item(key = "title") {
                SectionTitle(tr(R.string.tab_feed)) {
                    IconButton({ tune = true }, modifier = Modifier.semantics { contentDescription = tr(R.string.feed_tune) }) { Icon(FamiliarIcons.rows, null, tint = Muse.text) }
                    IconButton({
                        regenerating = true
                        act {
                            try { g.client.request("feed.regenerate", jsonOf(), timeoutMs = 200_000); l.reload(); snack.show(tr(R.string.feed_generated)) }
                            finally { regenerating = false }
                        }
                    }, enabled = !regenerating, modifier = Modifier.semantics { contentDescription = if (regenerating) tr(R.string.generating) else tr(R.string.regenerate) }) {
                        if (regenerating) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp, color = Muse.textTertiary)
                        else Icon(FamiliarIcons.refresh, null, tint = Muse.text)
                    }
                }
                // 互装建议放在标题这一项里，不另占 item：上面定位某条动态按 item 序号算
                InstallComputerHint(Modifier.padding(horizontal = 20.dp).padding(bottom = 8.dp))
            }
            if (regenerating || job != null || autoGenerating) item(key = "gen") {
                if (job != null) JobProgressRow(job)
                else Text(tr(R.string.feed_generating_hint), style = MuseType.caption, color = Muse.textSecondary, modifier = Modifier.padding(horizontal = 20.dp))
                if (job?.status != "done" && job?.status != "failed") SkeletonCards(2, tr(R.string.feed_generating))
            }
            val eds = l.data
            if (eds.isNullOrEmpty() || eds.all { (_, grp) -> grp.all { it.objs("units").isEmpty() } }) item(key = "empty") {
                LoaderBox(l, "", { it.all { (_, grp) -> grp.all { e -> e.objs("units").isEmpty() } } }, skeleton = 3, emptyContent = {
                    if (!regenerating && !autoGenerating && job?.status != "running") EmptyState(FamiliarIcons.feed, tr(R.string.feed_empty_title)) {
                        if (job?.status == "failed") Pill(tr(R.string.retry), { // 自动写失败才给重试；平时不需要点
                            regenerating = true
                            act { try { g.client.request("feed.regenerate", jsonOf(), timeoutMs = 200_000); l.reload() } finally { regenerating = false } }
                        }, kind = PillKind.Primary, compact = true)
                    }
                }) {}
            } else eds.forEach { (day, group) ->
                // 按日期分组（今天、昨天……），同一天的几期合成一组，不分早报 / 午报 / 晚报
                item(key = "day_$day") {
                    Row(Modifier.padding(start = 20.dp, end = 20.dp, top = 14.dp, bottom = 6.dp).semantics(mergeDescendants = true) { heading() }, verticalAlignment = Alignment.CenterVertically) {
                        Text(feedDayLabel(day), style = MuseType.groupTitle, modifier = Modifier.weight(1f))
                        if (group.any { e -> e.objs("units").any { it.bool("seen") != true } }) Text(tr(R.string.feed_has_new), style = MuseType.caption.copy(color = Muse.textSecondary))
                    }
                }
                val units = group.flatMap { it.objs("units") }.filter { it.str("unit_id") !in removed }
                items(units, key = { "u_" + (it.str("unit_id") ?: it.hashCode().toString()) }) { u -> card(u, false) }
            }
            if (streamOn && l.data != null) {
                item(key = "stream_sep") {
                    Row(Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
                        androidx.compose.material3.HorizontalDivider(Modifier.weight(1f), color = Muse.divider)
                        Text(tr(R.string.feed_more), style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.padding(horizontal = 12.dp))
                        androidx.compose.material3.HorizontalDivider(Modifier.weight(1f), color = Muse.divider)
                    }
                }
                items(streamUnits.toList(), key = { "u_" + (it.str("unit_id") ?: it.hashCode().toString()) }) { u -> card(u, false) }
                item(key = "stream_foot") {
                    Column(Modifier.fillMaxWidth().padding(vertical = 16.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                        when (streamState) {
                            "loading" -> if (streamUnits.isEmpty()) SkeletonCards(2, tr(R.string.feed_stream_first)) else LoadingDots(alignment = Alignment.Center)
                            "busy" -> Text(tr(R.string.feed_stream_busy), style = MuseType.caption, color = Muse.textSecondary)
                            "exhausted" -> Text(tr(R.string.feed_stream_end), style = MuseType.caption, color = Muse.textSecondary)
                            "error" -> Pill(tr(R.string.retry), { streamState = "idle" }, compact = true)
                        }
                    }
                }
            }
        }
    }
    // 旋转或列表更新会回收屏幕外的卡片，详情跟随页面和条目 ID。
    detailId?.let { id ->
        val unit = l.data.orEmpty().asSequence().flatMap { it.second }.flatMap { it.objs("units") }
            .firstOrNull { it.str("unit_id") == id } ?: streamUnits.firstOrNull { it.str("unit_id") == id }
        if (unit == null || id in removed) LaunchedEffect(id) { detailId = null }
        else card(unit, true)
    }
    if (tune) FeedTuneSheet(onDismiss = { tune = false })
}

/** 字符串数组字段；没有这个字段（旧 Core）返回 null，和空数组区分开 */
private fun JsonObject.strList(k: String): List<String>? = (this[k] as? kotlinx.serialization.json.JsonArray)?.mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.contentOrNull }

// 旧 Core 给 like/love/dislike：按表情显示
// 黄色提醒框（verify_hint）要显示的文字：模型在「没有要核验的」时会填「无 / 没有 / 暂无 / N/A / none / -」这类占位词（0.3.8 B1），和空串一样不画。
// Core 新版已在入库和 feed.list 里归一，这里兜住旧 Core 和旧卡。词表与 core/src/pam/feeds/feed.py clean_hint、web/src/lib/feedHint.ts 一致。
private val NO_HINT = setOf("", "无", "没有", "暂无", "并无", "无需", "不需要", "空", "无需核验", "无需核实", "不需要核验", "不需要核实", "没有需要核验的", "没有需要核实的",
    "暂无需要核验的内容", "none", "null", "nil", "n/a", "na", "no", "nothing", "not applicable", "nothing to verify", "none needed")
private const val HINT_EDGE = """[\s(（\[【「『"'“”‘’)）\]】」』。.．，,;；:：!！?？\-—–_/\\~～*·]+"""
private val HINT_TRIM = Regex("^$HINT_EDGE|$HINT_EDGE$")

internal fun feedHint(v: String?): String? {
    val s = v?.trim().orEmpty()
    return s.takeUnless { it.replace(HINT_TRIM, "").lowercase() in NO_HINT }
}

private fun feedEmoji(r: String?): String? = when (r) { "like" -> "👍"; "love" -> "❤️"; "dislike" -> "👎"; null, "" -> null; else -> r }

/** 调整我的动态 → 你在聊天里说过（照 Threads「Your Algo」已应用偏好列表）：Core 从主聊天提取的偏好，每条可删 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun FeedTuneSheet(onDismiss: () -> Unit) {
    val g = LocalGraph.current
    val act = rememberAction()
    val l = rememberLoader { g.client.request("feed.mentions.list", jsonOf(), timeoutMs = 30_000).objs("mentions") }
    val gone = remember { mutableStateListOf<String>() }
    var editingPrompt by remember { mutableStateOf(false) }
    androidx.compose.material3.ModalBottomSheet(onDismissRequest = onDismiss, containerColor = Muse.surface) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(bottom = 28.dp)) {
            Text(tr(R.string.feed_tune), style = MuseType.groupTitle, modifier = Modifier.semantics { heading() })
            TextButton({ editingPrompt = true }) { Text(tr(R.string.feed_prompt_title)) }
            Text(tr(R.string.feed_mentions_title), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
            val list = (l.data ?: emptyList()).filter { it.str("mention_id") !in gone }
            when {
                l.error != null && l.data == null -> ErrorState(l.error.orEmpty(), l::reload)
                l.data == null -> LoadingDots()
                list.isEmpty() -> Text(tr(R.string.feed_mentions_empty), style = MuseType.caption, color = Muse.textSecondary)
                else -> Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).border(1.dp, Muse.divider, RoundedCornerShape(16.dp))) {
                    list.forEachIndexed { i, m ->
                        if (i > 0) androidx.compose.material3.HorizontalDivider(color = Muse.divider)
                        val id = m.str("mention_id") ?: ""
                        val what = m.str("what") ?: ""
                        Row(Modifier.fillMaxWidth().padding(start = 14.dp, top = 8.dp, bottom = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                FlowRow(itemVerticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    Text(tr(when (m.str("kind")) { "avoid" -> R.string.mention_avoid; "temporary" -> R.string.mention_temporary; "watch" -> R.string.mention_watch; else -> R.string.mention_interest }),
                                        style = MuseType.caption.copy(color = Muse.accent), modifier = Modifier.clip(RoundedCornerShape(50)).background(Muse.accentSoft).padding(horizontal = 8.dp, vertical = 2.dp))
                                    m["until"]?.let { (it as? kotlinx.serialization.json.JsonPrimitive)?.content?.toLongOrNull() }?.let { until ->
                                        val days = ((until - System.currentTimeMillis()) / 86_400_000L + 1).coerceAtLeast(1)
                                        Text(tr(R.string.mention_days_left, days.toInt()), style = MuseType.caption.copy(color = Muse.textTertiary))
                                    }
                                }
                                Text(what, style = MuseType.list, modifier = Modifier.padding(top = 4.dp))
                                m.str("quote")?.takeIf { it.isNotBlank() && it.trim() != what.trim() }?.let { Text("「$it」", style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp)) }
                            }
                            IconButton({ gone += id; act { try { g.client.request("feed.mentions.delete", jsonOf("mention_id" to id)) } catch (e: Exception) { gone -= id; throw e } } },
                                modifier = Modifier.semantics { contentDescription = tr(R.string.mention_remove, what) }) { Icon(FamiliarIcons.close, null, Modifier.size(18.dp), tint = Muse.textSecondary) }
                        }
                    }
                }
            }
        }
    }
    if (editingPrompt) FeedPromptDialog(onDismiss = { editingPrompt = false })
}

@Composable
private fun FeedPromptDialog(onDismiss: () -> Unit) {
    val g = LocalGraph.current
    val act = rememberAction()
    val snack = LocalSnack.current
    val q = rememberLoader { g.client.request("feed.prompt.get").objs("prompts") }
    val drafts = remember { mutableStateMapOf<String, String>() }
    var busy by remember { mutableStateOf(false) }
    val prompts = q.data
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(tr(R.string.feed_prompt_title)) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                when {
                    q.error != null -> ErrorState(q.error ?: "", q::reload)
                    prompts == null -> LoadingDots()
                    prompts.isEmpty() -> OutlinedTextField(drafts["default"] ?: "", { drafts["default"] = it },
                        placeholder = { Text(tr(R.string.feed_prompt_placeholder)) }, minLines = 3, enabled = !busy, modifier = Modifier.fillMaxWidth())
                    else -> prompts.forEach { p ->
                        val name = p.str("name") ?: return@forEach
                        OutlinedTextField(drafts[name] ?: p.str("prompt") ?: "", { drafts[name] = it },
                            label = { Text(name) }, minLines = 3, enabled = !busy, modifier = Modifier.fillMaxWidth().padding(top = 8.dp))
                    }
                }
            }
        },
        confirmButton = {
            TextButton({
                val changes = ScreenLogic.feedPromptChanges(prompts ?: return@TextButton, drafts)
                if (changes.isEmpty()) { onDismiss(); return@TextButton }
                busy = true
                act {
                    try {
                        changes.forEach { (name, text) -> g.client.request("feed.prompt.update", jsonOf("name" to name, "prompt" to text)) }
                        snack.show(tr(R.string.feed_prompt_saved)); onDismiss()
                    } finally { busy = false }
                }
            }, enabled = !busy && prompts != null && q.error == null) { Text(tr(R.string.save)) }
        },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(tr(R.string.cancel)) } },
    )
}

/** 每 250 ms 采样可见卡片，2 s 批量上报一次。 */
@Composable
private fun SeenReporter(list: LazyListState, already: Set<String>) {
    val g = LocalGraph.current
    val tracker = remember { SeenTracker() }
    LaunchedEffect(list) {
        var lastFlush = System.currentTimeMillis()
        while (true) {
            delay(250)
            val info = list.layoutInfo
            val vis = info.visibleItemsInfo.mapNotNull { it ->
                val k = it.key as? String ?: return@mapNotNull null
                if (!k.startsWith("u_")) null
                else k.removePrefix("u_") to SeenTracker.fraction(it.offset, it.size, info.viewportStartOffset, info.viewportEndOffset)
            }.toMap()
            val now = System.currentTimeMillis()
            tracker.update(vis, now, already)
            if (now - lastFlush >= 2_000) {
                lastFlush = now
                val (ids, dwell) = tracker.drain()
                if (ids.isNotEmpty()) runCatching {
                    g.client.request("feed.units.seen", jsonOf("unit_ids" to ids, "dwell_ms" to dwell))
                }
            }
        }
    }
}


/** 做好的结果同步来的那条（origin=output）卡上要不要打「做好的结果」标签：等用户定，先不显示 */
private const val SHOW_OUTPUT_TAG = false

@Composable
private fun UnitCard(u: JsonObject, reaction: String?, discussing: Boolean, modifier: Modifier, flashing: Boolean = false, receipt: String? = null, visible: Boolean = true,
                     detail: Boolean, onOpenDetail: () -> Unit, onCloseDetail: () -> Unit,
                     onOpenFull: (() -> Unit)? = null, onBack: (() -> Unit)? = null, onDelete: (() -> Unit)? = null, onReact: (String) -> Unit, onDiscuss: () -> Unit) {
    // 定位高亮：与聊天 ChatMessage 同一个 2 秒整条闪（0–10% 亮起、10–60% 保持、之后淡出，外扩 6dp、圆角 12）
    val flash = remember { androidx.compose.animation.core.Animatable(0f) }
    val reduceMotion = LocalReduceMotion.current
    LaunchedEffect(flashing) {
        if (!flashing) { flash.snapTo(0f); return@LaunchedEffect }
        if (reduceMotion) { flash.snapTo(1f); kotlinx.coroutines.delay(2000); flash.snapTo(0f); return@LaunchedEffect }
        flash.snapTo(0f); flash.animateTo(1f, androidx.compose.animation.core.tween(200)); kotlinx.coroutines.delay(1000); flash.animateTo(0f, androidx.compose.animation.core.tween(800))
    }
    val sources = u.objs("sources")
    val title = FeedCardLogic.stripCites(u.str("title"))
    val summary = FeedCardLogic.summary(u.str("summary"))
    val names = FeedCardLogic.sourceNames(u).map { it.trim() }.distinct().filterNot { it == title || it == summary }
    val sourceLine = names.takeIf { sources.isNotEmpty() && it.isNotEmpty() }?.let {
        it.take(2).joinToString(tr(R.string.list_sep)) + if (it.size > 2) tr(R.string.feed_sources_more) else ""
    }
    val tags = buildList {
        u.str("act_by")?.takeIf { it.isNotBlank() }?.let { add(CardTag(tr(R.string.due_prefix) + fmtTime(it), tone = CardTag.Tone.Warn)) }
        if (SHOW_OUTPUT_TAG && u.str("origin") == "output") add(CardTag(tr(R.string.feed_output_tag), tone = CardTag.Tone.Neutral))
        if (u.str("origin") == "gen") add(CardTag(tr(R.string.feed_ai_written), tone = CardTag.Tone.Neutral))
        FeedCardLogic.tags(u.strList("tags")).distinct().forEach { add(CardTag(it, tone = CardTag.Tone.Neutral)) }
    }
    // 卡片表情（与聊天消息同一套，照 Telegram 频道帖子下的表情反应）：已点的表情胶囊 + 加表情；点开快捷 6 个，「+」开完整面板
    var full by remember { mutableStateOf(false) }
    var asking by remember { mutableStateOf(false) }
    val actions: @Composable () -> Unit = {
        var quick by remember { mutableStateOf(false) }
        if (reaction != null) ReactionChip(reaction, tr(R.string.reaction_remove, reaction), true) { onReact(reaction) }
        Box {
            IconButton({ quick = true }, modifier = Modifier.size(44.dp).semantics { contentDescription = tr(R.string.react) }) { Icon(FamiliarIcons.emoji, null, Modifier.size(22.dp), tint = Muse.textSecondary) }
            if (quick) androidx.compose.ui.window.Popup(alignment = Alignment.BottomStart, offset = androidx.compose.ui.unit.IntOffset(0, -140), onDismissRequest = { quick = false },
                properties = androidx.compose.ui.window.PopupProperties(focusable = true)) {
                Box(Modifier.shadow(12.dp, RoundedCornerShape(50))) { QuickReactionsRow(reaction, onPick = { e -> quick = false; onReact(e) }, onMore = { quick = false; full = true }) }
            }
        }
        // 做好的结果同步来的那条（origin=output）：打开全文、回到对话，和表情、讨论放在同一个操作槽
        onOpenFull?.let { Pill(tr(R.string.feed_open_full), { onCloseDetail(); it() }, compact = true) }
        onBack?.let { Pill(tr(R.string.feed_back_to_chat), { onCloseDetail(); it() }, compact = true) }
        val discussLabel = tr(R.string.discuss)
        Pill(if (discussing) tr(R.string.opening) else discussLabel, { onCloseDetail(); onDiscuss() }, Modifier.semantics { contentDescription = discussLabel }, compact = true, enabled = !discussing)
        // 更多：只有删除（同聊天里删卡片，先确认、不带撤销）
        if (onDelete != null) Box {
            var open by remember { mutableStateOf(false) }
            Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.more)) { open = true }, contentAlignment = Alignment.Center) {
                Icon(FamiliarIcons.more, tr(R.string.more), Modifier.size(20.dp), tint = Muse.textSecondary)
            }
            androidx.compose.material3.DropdownMenu(open, { open = false }, containerColor = Muse.elevated, shape = RoundedCornerShape(16.dp)) {
                androidx.compose.material3.DropdownMenuItem({ Text(tr(R.string.delete), style = MuseType.body, color = Muse.destructive) }, { open = false; asking = true })
            }
        }
    }
    if (detail) UnitDetailSheet(u, title, summary, tags, visible, actions, onCloseDetail)
    else FeedCard(title, summary, modifier.padding(horizontal = 20.dp, vertical = PageCard.GAP / 2)
        .drawBehind {
            if (flash.value > 0f) {
                val o = 6.dp.toPx()
                drawRoundRect(Muse.accent.copy(alpha = 0.12f * flash.value), topLeft = androidx.compose.ui.geometry.Offset(-o, -o),
                    size = androidx.compose.ui.geometry.Size(size.width + 2 * o, size.height + 2 * o), cornerRadius = androidx.compose.ui.geometry.CornerRadius(12.dp.toPx()))
            }
        }.animateContentSize(motion()),
        tags = tags.take(2), unread = u.bool("seen") != true, source = sourceLine, onOpen = onOpenDetail,
        media = (u["attachment"] as? JsonObject)?.let { a -> { Box(Modifier.padding(top = 10.dp)) { FeedMedia(a, title, sources.firstOrNull()?.str("url"), visible) } } },
        footer = actions,
        below = {
            AnimatedVisibility(receipt != null && reaction != null, enter = expandVertically(motion(200)) + fadeIn(motion(200)), exit = shrinkVertically(motion(160)) + fadeOut(motion(120))) {
                Row(Modifier.padding(top = 8.dp).fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Muse.fill).padding(start = 10.dp).semantics(mergeDescendants = true) { liveRegion = androidx.compose.ui.semantics.LiveRegionMode.Polite },
                    verticalAlignment = Alignment.CenterVertically) {
                    Text("${reaction ?: ""} ${receipt ?: ""}", style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.weight(1f))
                    androidx.compose.material3.TextButton({ reaction?.let(onReact) }) { Text(tr(R.string.undo), style = MuseType.caption.copy(color = Muse.accent)) }
                }
            }
        })
    if (full) ReactionPickerSheet(reaction, onPick = { e -> full = false; onReact(e) }, onDismiss = { full = false })
    if (asking) AlertDialog(
        onDismissRequest = { asking = false },
        title = { Text(tr(R.string.feed_delete_q)) },
        text = { Text(if (u["card"] is JsonObject) tr(R.string.feed_delete_output_body) else tr(R.string.feed_delete_body, assistantName()), style = MuseType.body) },
        confirmButton = { TextButton({ asking = false; onCloseDetail(); onDelete?.invoke() }) { Text(tr(R.string.delete), color = Muse.destructive) } },
        dismissButton = { TextButton({ asking = false }) { Text(tr(R.string.cancel)) } },
        containerColor = Muse.surface,
    )
}

/** 点开卡片：有「给用户看的那层」时只排一句结论和几条要点，再跟来源和一句为什么；全文、核对提示留给 Familiar 讨论时读。
 *  旧帖没有这层：照旧显示全文和核对提示。版式同 web UnitDetail：类目 → 标题 → 结论 / 全文 → 要点 → 来源 → 为什么 → 操作 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun UnitDetailSheet(u: JsonObject, title: String, summary: String, tags: List<CardTag>, visible: Boolean, actions: @Composable () -> Unit, onDismiss: () -> Unit) {
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val layered = FeedCardLogic.hasCardLayer(u.str("layer"))
    val sources = u.objs("sources")
    androidx.compose.material3.ModalBottomSheet(onDismissRequest = onDismiss, containerColor = Muse.surface) {
        Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 24.dp).padding(bottom = 28.dp)) {
            if (tags.isNotEmpty()) androidx.compose.foundation.layout.FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) { tags.forEach { CardTagChip(it) } }
            if (title.isNotBlank()) Text(title, style = MuseType.groupTitle, modifier = Modifier.padding(top = 12.dp).semantics { heading() })
            (u["attachment"] as? JsonObject)?.let { Box(Modifier.padding(top = 16.dp)) { FeedMedia(it, title, sources.firstOrNull()?.str("url"), visible) } }
            if (layered) {
                if (summary.isNotBlank() && summary != title) Text(summary, style = MuseType.body, modifier = Modifier.padding(top = 12.dp))
                val points = u.strList("points").orEmpty().map { FeedCardLogic.stripCites(it) }.distinct().filter { it.isNotBlank() && it != summary && it != title }
                if (points.isNotEmpty()) CardPoints(points, Modifier.padding(top = 16.dp))
            } else {
                MarkdownText(FeedCardLogic.stripCites(u.str("body")), style = MuseType.body, color = Muse.text, modifier = Modifier.padding(top = 16.dp))
                feedHint(FeedCardLogic.stripCites(u.str("verify_hint")))?.let { v ->
                    Text(tr(R.string.verify_fmt, v), style = MuseType.caption, color = Muse.warn,
                        modifier = Modifier.padding(top = 16.dp).fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Muse.warnFill).padding(horizontal = 12.dp, vertical = 10.dp))
                }
            }
            if (sources.isNotEmpty()) {
                androidx.compose.material3.HorizontalDivider(Modifier.padding(top = 20.dp), color = Muse.divider)
                Text(tr(R.string.feed_detail_sources), style = MuseType.section, modifier = Modifier.padding(top = 16.dp, bottom = 8.dp))
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    sources.forEach { s ->
                        val url = s.str("url")?.takeIf { it.isNotBlank() } // 记忆/目标/聊天兜底材料没有链接：只显示标题，不可点
                        val host = url?.let { runCatching { Uri.parse(it).host?.removePrefix("www.") }.getOrNull() }
                        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Muse.fill)
                            .then(if (url != null) Modifier.clickable(onClickLabel = tr(R.string.open_source)) { runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }.onFailure { snack.show(tr(R.string.action_failed)) } } else Modifier)
                            .heightIn(min = 44.dp).padding(horizontal = 12.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(s.str("title") ?: url ?: "", style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                            host?.let { Text(it, style = MuseType.caption.copy(color = Muse.textSecondary), maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(start = 8.dp).widthIn(max = 140.dp)) }
                        }
                    }
                }
            }
            FeedCardLogic.stripCites(u.str("why_did_i_see_this")).takeIf { it.isNotBlank() }?.let { w ->
                Row(Modifier.padding(top = 16.dp), verticalAlignment = Alignment.Top) {
                    Icon(FamiliarIcons.sparkle, null, Modifier.padding(end = 8.dp).size(18.dp), tint = Muse.textSecondary)
                    Text(w, style = MuseType.caption, color = Muse.textSecondary)
                }
            }
            androidx.compose.material3.HorizontalDivider(Modifier.padding(top = 20.dp), color = Muse.divider)
            FlowRow(Modifier.fillMaxWidth().padding(top = 12.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(4.dp), itemVerticalAlignment = Alignment.CenterVertically) { actions() }
        }
    }
}

/** 反应：点下立即变色并弹一下（spring），震动反馈。 */
@Composable
private fun ReactionChip(emoji: String, label: String, on: Boolean, onClick: () -> Unit) {
    val haptic = LocalHapticFeedback.current
    val reduce = LocalReduceMotion.current
    val scale = remember { Animatable(1f) }
    val scope = rememberCoroutineScope()
    Text(
        emoji,
        modifier = Modifier.padding(end = 6.dp).graphicsLayer { scaleX = scale.value; scaleY = scale.value }
            .clip(RoundedCornerShape(50)).background(if (on) Muse.accentSoft else Muse.fill)
            .clickable(role = Role.Checkbox, onClickLabel = label) {
                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                if (!reduce) scope.launch { scale.snapTo(0.8f); scale.animateTo(1f, spring(Spring.DampingRatioMediumBouncy, Spring.StiffnessMedium)) }
                onClick()
            }
            .semantics { contentDescription = label; selected = on; stateDescription = if (on) tr(R.string.selected) else tr(R.string.not_selected) }
            .padding(horizontal = 12.dp, vertical = 8.dp),
    )
}
