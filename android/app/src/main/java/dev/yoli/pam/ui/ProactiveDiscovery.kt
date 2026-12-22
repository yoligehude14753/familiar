// 主动出口（FAMILIAR-主动性设计 §3、§7；CONTRACT「主动出口卡」「「主动发现」窗口（端）」；同 web lib/discovery.ts、components/DiscoveryWindow.tsx、ProactiveCard.tsx）。
// 目标页按 exit 筛选主动卡，建议末尾附点子。聊天和列表共用标题、正文、来源与操作。
// 数据来自 proactive.discover.list 和 ideas.list，点子进详情，卡片用 proactive.card.act。
// 「不要」一律先本地藏起、Snackbar 撤销 5 秒，过了才发。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import java.util.UUID
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

enum class RowFrom { CARD, IDEA }

/** 窗口 / 卡里的一行：主动条目原样，点子换成同一形状（from 决定按钮发给谁）。
 *  action ∈ open / confirm / go / undo / fix / wrong，点子在做时是 view（直接进点子详情，不调接口） */
data class DiscoveryRow(
    val key: String, val from: RowFrom, val id: String, val exit: String, val seen: String, val did: String,
    val buttonLabel: String, val action: String, val dismiss: String, val why: String,
    val goalTitle: String = "", val artifactId: String? = null, val createdAt: Long = 0,
    val mute: String? = null, // 老 Core 的 item.mute 文字：只用来在没有 menu 时回退成菜单里的「不再提醒」，卡 / 列表上不再画按钮
    val menu: List<CardMenuItem>? = null, // Core 声明的「⋯」菜单（proactive.discover.list / card.act 回的 item.menu）；null = 老 Core
    val claimRevision: Long? = null, val retryOf: String? = null,
    /** 历史卡（版本 0、没有 action_snapshot）：先 proactive.card.review、按返回的新版本渲染后才给确认 */
    val review: Boolean = false,
    val topic: String = "",
)

data class DiscoveryCols(val done: List<DiscoveryRow>, val oneStep: List<DiscoveryRow>, val suggest: List<DiscoveryRow>) {
    val isEmpty get() = done.isEmpty() && oneStep.isEmpty() && suggest.isEmpty()
    fun of(exit: String) = when (exit) { "done" -> done; "one_step" -> oneStep; else -> suggest }
}

/** 端上写的文字（界面用 tr 填，单测给字面量） */
data class DiscoveryLabels(
    val source: (String?) -> String,
)

/** 主按钮之后端上要做的 */
sealed interface DiscoveryNext {
    data class Artifact(val id: String) : DiscoveryNext
    data class Chat(val sessionId: String) : DiscoveryNext
    /** 设置页：model / permissions / connectors */
    data class Settings(val page: String) : DiscoveryNext
    data class IdeaDetail(val id: String) : DiscoveryNext
    data class Note(val res: Int) : DiscoveryNext
    data object Stay : DiscoveryNext
}

/** 纯逻辑（单测覆盖） */
object DiscoveryLogic {
    val EXITS = listOf("done", "one_step", "suggest")
    /** fix 按钮回的 open → 设置里的哪一页 */
    val FIX_PAGE = mapOf("settings.models" to "model", "settings.permissions" to "permissions", "settings.data_sources" to "connectors")
    val IDEA_SOURCES = mapOf("chat" to R.string.pd_src_chat, "goal" to R.string.pd_src_goal, "feed" to R.string.pd_src_feed, "web" to R.string.pd_src_web)

    fun titleRes(exit: String) = when (exit) { "done" -> R.string.pd_sec_done; "one_step" -> R.string.pd_sec_one_step; else -> R.string.pd_sec_suggest }
    // 老消息的 topic 也用于去重。只过滤完整的内部键，保留正常标题中的订单号和文件名。
    private val internalKey = Regex("""(?:(?:staged\s+)?sip|(?:loop\s+)?glp|(?:AGENTS\.md\s+)?agp|goal|job|run|idea|pci)_(?:[0-9a-f]{12}|[0-9a-f]{8,11}…)|contentless:[\w.]+""", RegexOption.IGNORE_CASE)
    private val mutedPrefix = Regex("""^(?:muted:\s*)+""", RegexOption.IGNORE_CASE)
    private val sourcePrefix = Regex("""^(?:来自：|From:)\s*""")
    private val explanations = setOf(
        "你点了我才做；先不给也行", "Nothing happens until you tap; it's fine to say no",
        "你点开始才会开；随时能停", "Nothing starts until you tap Start; you can stop it any time",
        "从你们最近的对话里总结的；你点采纳才会写进去", "Drawn from your recent conversation; nothing is written until you adopt it",
    )
    fun shownTopic(value: String?): String = value.orEmpty().trim().replaceFirst(mutedPrefix, "").takeUnless(internalKey::matches).orEmpty()
    fun source(value: String?): String {
        val text = value.orEmpty().trim()
        val prefix = sourcePrefix.find(text)?.value.orEmpty()
        val origin = text.drop(prefix.length).split(" · ").map(::shownTopic)
            .filter { it.isNotBlank() && it !in explanations }.joinToString(" · ")
        return if (origin.isBlank()) "" else prefix + origin
    }

    // 只对提议卡移除系统的流程解释。普通正文和明确的风险提示仍完整保留。
    private fun effectText(did: String): String = did.lineSequence().map { line ->
        when {
            line.startsWith("为什么先问：这一轮没有你的话作依据，先不") -> ""
            line.startsWith("为什么先问：没看出你要") && line.endsWith("你点了我才做") -> ""
            line.startsWith("为什么先问：你说的是要方案（") || line.startsWith("为什么先问：这句是你在转述别人的话（") -> ""
            else -> line.removePrefix("什么时候：").removePrefix("为什么先问：")
        }
    }.filter(String::isNotBlank).joinToString("\n")

    /** 新的主动出口条目：notice 和处理过的（status 不是 new）不进窗口 */
    fun fromCard(o: JsonObject): DiscoveryRow? =
        if (o.str("exit") in EXITS && o.str("status") == "new") cardRow(o) else null

    /** 聊天卡保留处理状态以识别重试，notice 按做完的画。 */
    fun cardRow(o: JsonObject, text: (Int) -> String = { tr(it) }): DiscoveryRow? {
        val id = o.str("item_id")?.takeIf { it.isNotBlank() } ?: return null
        val b = o.obj("button") ?: return null
        val exit = o.str("exit")?.takeIf { it in EXITS } ?: "done"
        val failed = canRetry(o)
        val retryOf = if (failed) o.str("active_attempt_id")?.takeIf { it.isNotBlank() } else null
        val action = b.str("action").orEmpty()
        val fresh = o.str("status") == "new" && o.str("active_attempt_id").isNullOrBlank()
        // 执行按钮只在这一版可执行时带认领身份：没处理的首次点击，或引用失败尝试的显式重试
        val claim = if (isExecute(action) && executable(o) && (fresh || failed)) o.long("card_revision") else null
        val topic = o.str("topic").orEmpty().trim().replaceFirst(mutedPrefix, "")
        val staged = o.str("kind") == "staged_effect" || topic.startsWith("staged sip_")
        val rawSeen = o.str("seen").orEmpty().trim()
        val seen = shownTopic(rawSeen)
        val did = o.str("did").orEmpty().trim()
        val label = b.str("label").orEmpty()
        val dismiss = o.obj("dismiss")?.str("label")?.takeIf { it.isNotBlank() }.orEmpty()
        // 旧版创建和修改共用按钮文案，只修正待确认卡的展示，回执仍读原卡。
        val legacyUpdate = staged && o.str("status") == "new" && action == "confirm" && label == "按这个建" &&
            (rawSeen.startsWith("改定时任务") || rawSeen.startsWith("调整定时任务"))
        return DiscoveryRow(
            key = "card:$id", from = RowFrom.CARD, id = id, exit = exit,
            seen = when {
                staged -> seen.removeSuffix("「（这个任务）」")
                o.str("kind") == "goal_loop_proposal" -> tr(R.string.lp_name).ifBlank { seen }
                o.str("kind") == "agents_proposal" -> seen.replace("（我每次开口前都会读的做事规矩）", "").replace(" (the working rules I read before every reply)", "")
                else -> seen
            },
            did = if (staged) effectText(did) else did, topic = shownTopic(topic),
            buttonLabel = if (legacyUpdate) text(R.string.pd_apply_changes) else label, action = action,
            dismiss = if (legacyUpdate && dismiss == "先不建") text(R.string.pd_not_now) else dismiss, why = source(o.str("why")),
            artifactId = o.str("artifact_id")?.takeIf { it.isNotBlank() } ?: o.obj("file")?.str("artifact_id"),
            createdAt = o.long("created_at") ?: 0, mute = muteLabel(o), menu = CardMenuLogic.parse(o["menu"]),
            claimRevision = claim, retryOf = retryOf, review = needsReview(o),
        )
    }

    /** 点子 → 建议：看到了什么 = 依据，建议什么 = 标题；做完的不列，在做的按钮换成「查看进度」进详情 */
    fun fromIdea(i: JsonObject, l: DiscoveryLabels): DiscoveryRow? {
        val id = i.str("idea_id")?.takeIf { it.isNotBlank() } ?: return null
        val bs = i.str("build_status")
        if (bs == "complete") return null
        val busy = bs == "in_progress"
        return DiscoveryRow(
            key = "idea:$id", from = RowFrom.IDEA, id = id, exit = "suggest", seen = i.str("summary").orEmpty(), did = i.str("title").orEmpty(),
            buttonLabel = "", action = if (busy) "view" else "go", dismiss = "", // 点子没有模型写的按钮字：不显示按钮；开始 / 看进度在点子详情页里
            why = l.source(i.obj("labels")?.str("source")),
        )
    }

    /** 两个来源合成三栏：主动条目按 created_at 新的在前，点子排在建议栏最后；hidden（key）藏起 */
    fun merge(cards: List<JsonObject>, ideas: List<JsonObject>, hidden: Set<String>, l: DiscoveryLabels): DiscoveryCols {
        val fresh = cards.mapNotNull { fromCard(it) } // 接过来的目标交出的最后一步也列进「差一步的」（用户 11-27）
        val sorted = fresh.sortedByDescending { it.createdAt }
        val sug = ideas.mapNotNull { fromIdea(it, l) }
        fun col(e: String) = (sorted.filter { it.exit == e } + if (e == "suggest") sug else emptyList()).filter { it.key !in hidden }
        return DiscoveryCols(col("done"), col("one_step"), col("suggest"))
    }

    /** 目标详情「Familiar 主动做的」：调 proactive.discover.list 带 goal_id（Core 按目标过滤） */
    fun goalParams(goalId: String): JsonObject = jsonOf("goal_id" to goalId)

    /** 取回的条目里这一节要列的：没处理的、不是通知、不是目标详情里单独定的最后一步、不在撤销期内藏起来的 */
    fun goalRows(cards: List<JsonObject>, hidden: Set<String>): List<DiscoveryRow> =
        cards.filter { it.str("kind") != LAST_STEP }.mapNotNull { fromCard(it) }.filter { it.key !in hidden }

    fun keys(c: DiscoveryCols): Set<String> = (c.done + c.oneStep + c.suggest).mapTo(mutableSetOf()) { it.key }

    private val EXECUTE_ACTIONS = setOf("confirm", "go")
    /** 会替他去办事的按钮：只走版本化认领（Core 不再接受不带 card_revision + request_id 的 confirm / go） */
    fun isExecute(action: String?): Boolean = action in EXECUTE_ACTIONS
    /** 这一版能执行：Core 给了正数版本和可见快照 */
    fun executable(o: JsonObject): Boolean = (o.long("card_revision") ?: 0L) >= 1L && o.obj("action_snapshot") != null
    /** 还没处理的执行卡却没有可执行版本（版本 0 的历史卡）：展开时先 proactive.card.review */
    fun needsReview(o: JsonObject): Boolean = o.str("status") == "new" && isExecute(o.obj("button")?.str("action")) && !executable(o)
    /** proactive.card.review：Core 只对还没处理的历史卡建第 1 版，回最新条目 */
    fun reviewCall(itemId: String): Pair<String, JsonObject> = "proactive.card.review" to jsonOf("item_id" to itemId)

    /** 一行的主按钮 / 「不要」发给哪个方法、带什么参数。执行按钮没有可执行版本时抛 needs_review，绝不发不带版本的请求 */
    fun call(r: DiscoveryRow, primary: Boolean, nodeId: String): Pair<String, JsonObject> = when (r.from) {
        RowFrom.CARD -> "proactive.card.act" to buildJsonObject {
            val action = if (primary) r.action else "no"
            put("item_id", r.id)
            put("action", action)
            if (isExecute(action)) {
                if (r.claimRevision == null) throw RpcException("needs_review")
                put("card_revision", r.claimRevision)
                r.retryOf?.let { put("retry_of", it) }
                // 同一设备在断线、重启或重新进入卡片后补点同一次操作，也能找回原 ACK。
                val identity = jsonOf("node" to nodeId, "item" to r.id, "revision" to r.claimRevision,
                    "action" to action, "retry_of" to r.retryOf)
                put("request_id", UUID.nameUUIDFromBytes(identity.toString().toByteArray()).toString())
            }
        }
        RowFrom.IDEA -> if (primary) "ideas.execute" to jsonOf("idea_id" to r.id) else "ideas.feedback" to jsonOf("idea_id" to r.id, "kind" to "dismiss")
    }

    /** 主按钮回来以后：打开产物 / 跳到接着做的会话 / 进设置页 / 说一声 */
    fun next(r: DiscoveryRow, res: JsonObject?): DiscoveryNext = when (r.action) {
        "open" -> (res?.obj("file")?.str("artifact_id")?.takeIf { it.isNotBlank() } ?: r.artifactId)?.let { DiscoveryNext.Artifact(it) } ?: DiscoveryNext.Stay
        "confirm", "go" -> if (res?.bool("accepted") == false) DiscoveryNext.Note(R.string.pd_card_changed)
            else res?.str("session_id")?.takeIf { it.isNotBlank() }?.let { DiscoveryNext.Chat(it) } ?: DiscoveryNext.Stay
        "fix" -> res?.str("open")?.let { DiscoveryNext.Settings(FIX_PAGE[it] ?: "model") } ?: DiscoveryNext.Stay
        "undo" -> DiscoveryNext.Note(R.string.pd_undone)
        "wrong" -> DiscoveryNext.Note(R.string.pd_wrong)
        "retry" -> DiscoveryNext.Note(R.string.pd_retry) // 没处理成的那条：Core 重新送进主动链路，办完照常出卡
        "view" -> DiscoveryNext.IdeaDetail(r.id)
        else -> DiscoveryNext.Stay
    }

    /** 〔打开〕先开：卡上带着产物就直接进预览页，不等 Core 回话；主按钮不是「打开」或卡上没有产物时 null（等 Core 回的 file） */
    fun openFirst(r: DiscoveryRow): DiscoveryNext.Artifact? = if (r.action == "open") r.artifactId?.takeIf { it.isNotBlank() }?.let { DiscoveryNext.Artifact(it) } else null

    /** 做完的卡带着产物时，标题点了打开它（模型没写按钮字、卡上没有〔打开〕时这是唯一入口）；不是做完的、没有产物时 null。同 web titleOpenTarget */
    fun titleOpenTarget(o: JsonObject): String? =
        if (o.str("exit") == "done") (o.str("artifact_id")?.takeIf { it.isNotBlank() } ?: o.obj("file")?.str("artifact_id")?.takeIf { it.isNotBlank() }) else null

    /** 执行按钮一律带幂等键（同一次点击的重传取回原回执），「不要」等只改卡片状态：线路断了都可以补发一次 */
    fun resendAfterDrop(r: DiscoveryRow, primary: Boolean, code: String?): Boolean = r.from == RowFrom.CARD &&
        (code == "disconnected" || code == "timeout")

    /** 主按钮和「不要」共用的发法：线路断了 / 没等到回包时补发一次（[resendAfterDrop]），别的错原样抛出 */
    suspend fun <T> send(r: DiscoveryRow, primary: Boolean, request: suspend () -> T): T = try {
        request()
    } catch (e: RpcException) {
        if (!resendAfterDrop(r, primary, e.code)) throw e
        request()
    }

    fun errorRes(code: String?): Int = when (code) {
        "offline" -> R.string.cc_offline
        "disconnected", "timeout" -> R.string.pd_no_receipt
        "not_found" -> R.string.pd_gone; "busy" -> R.string.pd_busy; "needs_review" -> R.string.pd_card_changed; "idea_unavailable" -> R.string.pd_idea_unavailable; else -> R.string.pw_failed
    }

    // ---- 主聊天 proactive_card ----
    /** 接过来的目标交出的最后一步（Core last_step.KIND） */
    const val LAST_STEP = "last_step"

    /** 保留最后一步的内容和来源。摘要、主题和来源相同时只显示一次。 */
    fun itemLines(r: DiscoveryRow): Pair<String, List<String>> {
        val title = if (r.from == RowFrom.IDEA) r.did else r.topic.ifBlank { r.seen }.ifBlank { r.did.substringBefore('\n') }
        val body = if (r.topic.isBlank() && r.seen.isBlank()) r.did.substringAfter('\n', "") else r.did
        return title to listOf(r.seen, body).filter { it.isNotBlank() && it != title }.distinct()
    }

    fun sourceLine(r: DiscoveryRow): String? {
        val plain = r.why.replaceFirst(sourcePrefix, "")
        return r.why.takeIf { plain.isNotBlank() && plain != r.topic && plain != r.did && plain != r.seen }
    }

    fun cardSources(row: DiscoveryRow, label: MsgLabel?): List<String> {
        val (title, body) = itemLines(row)
        return listOf(row.why, source(label?.from)).distinctBy { it.replaceFirst(sourcePrefix, "") }
            .filter {
                val plain = it.replaceFirst(sourcePrefix, "")
                plain.isNotBlank() && plain != title && plain != label?.title && plain !in body
            }
    }

    fun cardItems(d: JsonObject): List<JsonObject> = d.objs("items").filter { !it.str("item_id").isNullOrBlank() && it.obj("button") != null }

    /** 处理过的项收成一行 did + 状态字；打开类的处理过还能再打开，确认过但没办成的还能再点 */
    fun collapsed(o: JsonObject, hidden: Boolean): Boolean {
        if (hidden) return true
        val st = o.str("status") ?: "new"
        return st != "new" && !(st == "acted" && o.obj("button")?.str("action") == "open") && !canRetry(o)
    }

    /** 确认之后这件事做到哪了（Core 写好的一行字：排队中 / 在做 / 办成了 / 没办成：原因）；没有就按状态 */
    fun progressLabel(o: JsonObject): String? = o.obj("progress")?.str("label")?.takeIf { it.isNotBlank() }

    /** 他没点卡、在这条旁聊里自己办这件事（Core 挂上的）：收成一行的卡上给一个「去旁聊看看」 */
    fun sideChat(o: JsonObject): String? = o.str("side_session_id")?.takeIf { it.isNotBlank() && (o.str("status") ?: "new") != "new" }

    fun canRetry(o: JsonObject): Boolean =
        o.str("status") == "acted" && o.obj("progress")?.str("state") == "failed" && isExecute(o.obj("button")?.str("action")) &&
            !o.str("active_attempt_id").isNullOrBlank() && executable(o)

    /** 处理过的项点开后补一句当时怎么定的（他回的那句 / 点了哪个）；过期、在别处办成的不补。said / picked 由界面按资源给 */
    fun choice(o: JsonObject, said: (String) -> String, picked: (String) -> String): String? {
        val st = o.str("status")
        val s = o.str("said")?.trim().orEmpty()
        if (s.isNotEmpty() && (st == "acted" || st == "declined")) return said(s)
        return when (st) {
            "acted", "undone" -> o.obj("button")?.str("label")?.takeIf { it.isNotBlank() }?.let(picked)
            "declined" -> (muteLabel(o)?.takeIf { o.bool("muted") == true } ?: o.obj("dismiss")?.str("label")?.takeIf { it.isNotBlank() })?.let(picked) // 卡上没有这个按钮（文字只来自模型）就不编一句
            else -> null
        }
    }

    /** 「这类事以后不用管」：卡上那个选项的文字（Core 给；这张卡没有就是 null）。muted = 他点过、现在还生效（在设置里恢复了就是 false） */
    fun muteLabel(o: JsonObject): String? = o.obj("mute")?.str("label")?.takeIf { it.isNotBlank() }

    /** 收成一行时的状态字：点过「这类事以后不用管」且还生效的写这个选项，其余按状态 */
    fun mutedNote(o: JsonObject, plain: String, withKind: (String) -> String): String? =
        if (o.str("status") == "declined" && o.bool("muted") == true) shownTopic(o.str("muted_kind")).takeIf { it.isNotEmpty() }?.let(withKind) ?: plain else null

    fun statusNoteRes(status: String?, hidden: Boolean): Int? = if (hidden) R.string.pd_removed else when (status) {
        "acted" -> R.string.pc_note_acted; "declined" -> R.string.pd_removed; "undone" -> R.string.pd_undone; "expired" -> R.string.pc_note_expired; else -> null
    }

    /** 单项卡片自己显示标题、来源和进度，消息标签保留类别、目标链和跳转。 */
    fun messageLabel(label: MsgLabel, presentations: List<Presentation>): MsgLabel {
        if (label.kind != "proactive" && label.kind != "goal") return label
        val card = presentations.singleOrNull { it.kind == "proactive_card" } ?: return label
        val item = cardItems(card.data).singleOrNull() ?: return label
        if (label.kind == "goal" && item.str("kind") != LAST_STEP) return label
        val title = label.title?.takeIf {
            label.kind == "goal" && shownTopic(it) != shownTopic(item.str("topic")).ifBlank { shownTopic(item.str("seen")) }
        }
        return label.copy(title = title, status = null, tone = "", from = null)
    }

    /** 卡里换掉一项（Core 回的 item 并进去） */
    fun replace(items: List<JsonObject>, it: JsonObject): List<JsonObject> {
        val id = it.str("item_id") ?: return items
        return items.map { x -> if (x.str("item_id") == id) JsonObject(x + it) else x }
    }
}

/** 「不要」的撤销期：pending 是撤销期内的，sent 是已发出、还没从列表里消失的；两者都藏 */
object DiscoveryDismiss {
    val pending = MutableStateFlow<Set<String>>(emptySet())
    val sent = MutableStateFlow<Set<String>>(emptySet())
    private const val UNDO_MS = 5_000L

    /** onDone 拿到 Core 的回执（not_found 时为 null）：卡面按回执里的 item 画，不本地假设成 declined（S31-F1，别的设备可能已经点了「去办」） */
    fun start(g: Graph, snack: Snack, r: DiscoveryRow, onDone: (JsonObject?) -> Unit = {}) {
        if (r.key in pending.value) return
        pending.value = pending.value + r.key
        var timer: Job? = null
        val text = tr(R.string.pd_removed_fmt, r.topic.ifBlank { r.seen }.ifBlank { r.did }.trim().let { if (it.codePointCount(0, it.length) > 16) it.substring(0, it.offsetByCodePoints(0, 15)) + "…" else it })
        snack.show(text, action = tr(R.string.pw_undo), onAction = {
            timer?.cancel(); pending.value = pending.value - r.key
        })
        timer = g.scope.launch {
            delay(UNDO_MS)
            // 带撤销的 snackbar 是 Long（约 10 秒），5 秒到了只收自己这条
            snack.host.currentSnackbarData?.takeIf { it.visuals.message == text }?.dismiss()
            val (m, p) = DiscoveryLogic.call(r, primary = false, nodeId = g.nodeId)
            try {
                val res = DiscoveryLogic.send(r, primary = false) { g.client.request(m, p) }
                sent.value = sent.value + r.key; onDone(res)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if ((e as? RpcException)?.code == "not_found") { sent.value = sent.value + r.key; onDone(null) } else snack.show(tr(R.string.pd_remove_failed))
            } finally {
                pending.value = pending.value - r.key
            }
        }
    }

    /** 列表重拉后：已发出且已不在列表里的不用再藏 */
    fun prune(live: Set<String>) { sent.value = sent.value.filterTo(mutableSetOf()) { it in live } }
}

@Composable
private fun discoveryLabels(): DiscoveryLabels {
    val src = DiscoveryLogic.IDEA_SOURCES.mapValues { tr(it.value) }
    return remember(src) { DiscoveryLabels { s -> src[s].orEmpty() } }
}

/** 主按钮：发请求，按结果打开产物 / 跳会话 / 进设置 / 提示；点子在做时直接进详情 */
@Composable
private fun rememberPrimary(onOpenChat: (String) -> Unit, after: (JsonObject?) -> Unit = {}): (DiscoveryRow, (Boolean) -> Unit) -> Unit {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val openArtifact = LocalOpenArtifact.current
    val openSettings = LocalOpenNav.current
    val openIdea = LocalOpenIdea.current
    val scope = rememberCoroutineScope()
    fun follow(n: DiscoveryNext) = when (n) {
        is DiscoveryNext.Artifact -> openArtifact(n.id)
        is DiscoveryNext.Chat -> onOpenChat(n.sessionId)
        is DiscoveryNext.Settings -> openSettings("settings", n.page, null)
        is DiscoveryNext.IdeaDetail -> openIdea(n.id)
        is DiscoveryNext.Note -> snack.show(tr(n.res))
        DiscoveryNext.Stay -> {}
    }
    return { r, setBusy ->
        if (r.action == "view") follow(DiscoveryLogic.next(r, null))
        else {
            setBusy(true)
            val early = DiscoveryLogic.openFirst(r)?.also { follow(it) } // 先进预览页，「已处理」在后台记；记不上（慢了 / 断了 / 这一项已收掉）也不挡着看
            scope.launch {
                try {
                    val (m, p) = DiscoveryLogic.call(r, primary = true, nodeId = g.nodeId)
                    val res = DiscoveryLogic.send(r, primary = true) { g.client.request(m, p, timeoutMs = 60_000) }
                    if (early == null) follow(DiscoveryLogic.next(r, res))
                    after(res)
                } catch (e: CancellationException) { throw e } catch (e: Exception) {
                    val code = (e as? RpcException)?.code
                    if (early == null) snack.show(tr(DiscoveryLogic.errorRes(code)))
                    if (code == "not_found") after(null)
                } finally { setBusy(false) }
            }
        }
    }
}

/** 首页计数和发现列表共用一份查询，返回首页时保留已加载的入口与条数。 */
internal class Discoveries(val rows: DiscoveryCols, val loading: Boolean, val failed: Boolean, val reload: () -> Unit)

@Composable
internal fun rememberDiscoveries(): Discoveries? {
    if (!LocalModules.current.isOn("proactive")) return null
    val g = LocalGraph.current
    val ideasOn = LocalModules.current.isOn("ideas")
    val events = arrayOf("proactive.card.updated", "ideas.updated", "artifacts.updated")
    val cards = rememberLoader { g.client.request("proactive.discover.list").objs("items") }
    val ideas = rememberLoader(ideasOn) { if (ideasOn) g.client.request("ideas.list").objs("ideas") else emptyList() }
    ReloadOn(cards, *events); ReloadOn(ideas, *events)
    val pending by DiscoveryDismiss.pending.collectAsState()
    val sent by DiscoveryDismiss.sent.collectAsState()
    val ideaHidden by IdeaDismiss.pending.collectAsState()
    val labels = discoveryLabels()
    fun cols(hidden: Set<String>) = DiscoveryLogic.merge(cards.data.orEmpty(), ideas.data.orEmpty(), hidden, labels)
    LaunchedEffect(cards.data, ideas.data) {
        DiscoveryDismiss.prune(DiscoveryLogic.keys(cols(emptySet())))
        IdeaPreview.put(ideas.data.orEmpty())
    }
    val rows = cols(pending + sent + ideaHidden.map { "idea:$it" })
    val loading = (cards.data == null && cards.error == null) || (ideasOn && ideas.data == null && ideas.error == null)
    return Discoveries(rows, loading, cards.error != null || ideas.error != null) { cards.reload(); ideas.reload() }
}

/** 分组标题和返回常驻，列表只组合当前分组的可见条目。 */
@Composable
internal fun DiscoveryWindow(data: Discoveries?, onOpenChat: (String) -> Unit, initialExit: String? = null, header: @Composable () -> Unit) {
    if (data == null) { header(); return }
    val c = data.rows
    val primary = rememberPrimary(onOpenChat) { data.reload() }
    val listStates = rememberSaveableStateHolder()
    var selected by rememberSaveable(initialExit) { mutableStateOf(initialExit) }
    val groups = DiscoveryLogic.EXITS.filter { c.of(it).isNotEmpty() }
    val current = groups.firstOrNull { it == selected } ?: groups.firstOrNull().takeUnless { data.loading }
    LaunchedEffect(current) { if (current != null) selected = current }
    Column(Modifier.fillMaxSize()) {
        header()
        if (current == null) {
            Box(Modifier.fillMaxWidth().padding(20.dp), contentAlignment = Alignment.Center) {
                when {
                    data.loading -> LoadingDots()
                    data.failed -> TextAction(tr(R.string.retry), onClick = data.reload)
                    else -> Text(tr(R.string.pd_empty), style = MuseType.section)
                }
            }
            return@Column
        }
        if (groups.size == 1) {
            Text("${tr(DiscoveryLogic.titleRes(current))} · ${c.of(current).size}", style = MuseType.section, modifier = Modifier.padding(horizontal = 20.dp))
        } else Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).selectableGroup().padding(horizontal = 20.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            groups.forEach { group ->
                val active = group == current
                Row(Modifier.clip(RoundedCornerShape(12.dp)).then(if (active) Modifier.background(Muse.accentSoft) else Modifier)
                    .selectable(active, role = Role.Tab) { selected = group }.heightIn(min = 44.dp).padding(horizontal = 10.dp),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(tr(DiscoveryLogic.titleRes(group)), style = MuseType.list, color = if (active) Muse.link else Muse.textSecondary)
                    Text(c.of(group).size.toString(), style = MuseType.caption, color = if (active) Muse.link else Muse.textSecondary)
                }
            }
        }
        listStates.SaveableStateProvider(current) {
            LazyColumn(Modifier.weight(1f).fillMaxWidth(), contentPadding = PaddingValues(horizontal = 20.dp, vertical = 16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp)) {
                items(c.of(current), key = { it.key }) { row -> DiscoveryItemRow(row, primary, onDismissed = data.reload) }
            }
        }
    }
}

/** 目标详情「Familiar 主动做的」节：读 proactive.discover.list 的 goal_id 过滤，条目用上面窗口同一个 DiscoveryItemRow 画。
 *  没有内容（或 proactive 模块关着）时连标题一起不出现。 */
@Composable
fun GoalDiscovery(goalId: String, onOpenChat: (String) -> Unit, header: @Composable () -> Unit) {
    if (!LocalModules.current.isOn("proactive")) return
    val g = LocalGraph.current
    val cards = rememberLoader(goalId) { g.client.request("proactive.discover.list", DiscoveryLogic.goalParams(goalId)).objs("items") }
    ReloadOn(cards, "proactive.card.updated", "artifacts.updated")
    val pending by DiscoveryDismiss.pending.collectAsState()
    val sent by DiscoveryDismiss.sent.collectAsState()
    val rows = DiscoveryLogic.goalRows(cards.data.orEmpty(), pending + sent)
    if (rows.isEmpty()) return
    val primary = rememberPrimary(onOpenChat) { cards.reload() }
    header()
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        rows.forEach { r -> androidx.compose.runtime.key(r.key) { DiscoveryItemRow(r, primary, onDismissed = { cards.reload() }) } }
    }
}

@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
private fun DiscoveryItemRow(r: DiscoveryRow, primary: (DiscoveryRow, (Boolean) -> Unit) -> Unit, onDismissed: () -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    var busy by remember(r.key) { mutableStateOf(false) }
    val (title, lines) = DiscoveryLogic.itemLines(r)
    val source = DiscoveryLogic.sourceLine(r)
    if (r.from == RowFrom.IDEA) {
        val openIdea = LocalOpenIdea.current
        MuseCard(Modifier.clip(RoundedCornerShape(16.dp)).clickable(role = Role.Button) { openIdea(r.id) }) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(title, style = MuseType.list, modifier = Modifier.weight(1f))
                Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(18.dp))
            }
            if (lines.isNotEmpty()) Text(lines.joinToString("\n"), style = MuseType.bodyCompact, color = Muse.textSecondary,
                maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 6.dp))
            if (source != null) Text(source, style = MuseType.caption, modifier = Modifier.padding(top = 8.dp))
        }
        return
    }
    val menu = CardMenuLogic.resolve(r.menu) { CardMenuLogic.fallbackItem(r.id, r.mute?.let { tr(R.string.pd_mute) }) }
    val openArtifact = LocalOpenArtifact.current
    val shape = RoundedCornerShape(16.dp)
    CardFrame(menu, Modifier.fillMaxWidth().clip(shape).background(Muse.surface).border(1.dp, Muse.divider, shape), onGone = { onDismissed() }) {
        Column(Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 14.dp, bottom = 10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            val artifact = r.artifactId?.takeIf { r.exit == "done" && r.buttonLabel.isBlank() }
            if (title.isNotBlank() || artifact != null) {
                Text(title.ifBlank { tr(R.string.open) }, style = MuseType.list, color = if (artifact == null) Muse.text else Muse.link,
                    modifier = Modifier.padding(end = 32.dp).then(if (artifact == null) Modifier else Modifier.heightIn(min = 44.dp).clickable(role = Role.Button) { openArtifact(artifact) }))
            }
            val body = lines.joinToString("\n")
            if (body.isNotBlank()) {
                var expanded by rememberSaveable(r.key) { mutableStateOf(false) }
                var clipped by remember(body) { mutableStateOf(false) }
                // 做决定前必须看见完整的操作内容；长篇回顾可以就地展开。
                val limit = !expanded && !DiscoveryLogic.isExecute(r.action)
                Text(body, style = MuseType.bodyCompact, color = Muse.textSecondary,
                    modifier = if (title.isBlank()) Modifier.padding(end = 32.dp) else Modifier,
                    maxLines = if (limit) 3 else Int.MAX_VALUE, overflow = TextOverflow.Ellipsis,
                    onTextLayout = { if (limit) clipped = it.hasVisualOverflow })
                if (expanded || clipped) TextAction(tr(if (expanded) R.string.gv_collapse else R.string.gv_expand)) { expanded = !expanded }
            }
            if (source != null) Text(source, style = MuseType.caption)
            if (r.buttonLabel.isNotBlank()) androidx.compose.foundation.layout.FlowRow(
                Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), itemVerticalAlignment = Alignment.CenterVertically,
            ) {
                if (r.review) Pill(tr(R.string.pd_review), { reviewCard(g, snack, r.id, { busy = it }) { onDismissed() } }, enabled = !busy, compact = true)
                else Pill(r.buttonLabel, { primary(r) { busy = it } }, kind = if (DiscoveryLogic.isExecute(r.action)) PillKind.Primary else PillKind.Ghost, enabled = !busy, compact = true)
                if (r.dismiss.isNotBlank()) TextAction(r.dismiss, enabled = !busy) { DiscoveryDismiss.start(g, snack, r) { onDismissed() } }
            }
        }
    }
}

/** 历史卡展开：Core 按现在的事实建第 1 版，回的条目交给 onItem 重新渲染（列表就重拉），之后他才能点确认 */
private fun reviewCard(g: Graph, snack: Snack, itemId: String, setBusy: (Boolean) -> Unit, onItem: (JsonObject?) -> Unit) {
    setBusy(true)
    g.scope.launch {
        try {
            val (m, p) = DiscoveryLogic.reviewCall(itemId)
            onItem(g.client.request(m, p).obj("item"))
        } catch (e: CancellationException) { throw e } catch (e: Exception) {
            snack.show(tr(DiscoveryLogic.errorRes((e as? RpcException)?.code)))
        } finally { setBusy(false) }
    }
}

/** 「这类事以后不用管」：Familiar 自己发起的消息（目标推进的话、主动消息和主动卡、Familiar 自己建的跟进）只在长按菜单里有这一项（chat.history 的 label.mute），
 *  不放在卡 / 选项上。点了调 proactive.mute；成功返回 true（菜单里改成一句说明）。恢复在 设置 › 主动消息 › 你说过不要的事 */
suspend fun muteMessage(g: Graph, snack: Snack, messageId: String): Boolean =
    try {
        CardMenuLogic.send { g.client.request("proactive.mute", jsonOf("message_id" to messageId)) } // 线路断了补发一次（同卡上的菜单项）
        true
    } catch (e: CancellationException) { throw e } catch (e: Exception) {
        snack.show(tr(DiscoveryLogic.errorRes((e as? RpcException)?.code)))
        false
    }

/** 单项卡保留消息标签中的补充信息。合并卡的每项独立显示各自的标题和来源。 */
@Composable
fun ProactiveExitCard(p: Presentation, onOpenSession: (String) -> Unit, label: MsgLabel? = null) {
    var items by remember(p.data) { mutableStateOf(DiscoveryLogic.cardItems(p.data)) }
    if (items.isEmpty()) return
    val update = { it: JsonObject -> items = DiscoveryLogic.replace(items, it) }
    if (items.size == 1) { ExitItemBody(items[0], onOpenSession, update, label); return }
    CardHead(FamiliarIcons.sparkle, null, tr(R.string.pc_heading_fmt, items.size), null, null)
    items.forEach { o ->
        Box(Modifier.padding(vertical = 12.dp).fillMaxWidth().height(1.dp).background(Muse.divider))
        androidx.compose.runtime.key(o.str("item_id")) { ExitItemBody(o, onOpenSession, update) }
    }
}

@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
private fun ExitItemBody(o: JsonObject, onOpenSession: (String) -> Unit, onUpdate: (JsonObject) -> Unit, top: MsgLabel? = null) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val r = DiscoveryLogic.cardRow(o) ?: return
    val pending by DiscoveryDismiss.pending.collectAsState()
    val sent by DiscoveryDismiss.sent.collectAsState()
    val hidden = r.key in pending || r.key in sent
    var busy by remember(r.key) { mutableStateOf(false) }
    val update by rememberUpdatedState(onUpdate)
    val primary = rememberPrimary(onOpenSession) { res -> res?.obj("item")?.let(update) }
    // 「⋯」菜单里点的操作（不再提醒 / 不要）卡怎么变只看 Core 事件：proactive.card.updated {item_id, status}（不做本地先收起）
    LaunchedEffect(r.id) {
        g.client.events.collect { e ->
            if (e.event == "proactive.card.updated" && e.payload.str("item_id") == r.id) e.payload.str("status")?.let { st -> update(jsonOf("item_id" to r.id, "status" to st, "muted" to (e.payload.bool("muted") == true), "muted_kind" to e.payload.str("muted_kind"))) }
        }
    }
    val (topic, body) = DiscoveryLogic.itemLines(r)
    val title = topic.ifBlank { DiscoveryLogic.shownTopic(top?.title) }
    val sources = DiscoveryLogic.cardSources(r, top)
    if (DiscoveryLogic.collapsed(o, hidden)) {
        val note = if (hidden) tr(R.string.pd_removed)
        else DiscoveryLogic.progressLabel(o) ?: DiscoveryLogic.mutedNote(o, tr(R.string.pd_muted_now), { tr(R.string.pd_muted_now_fmt, it) }) ?: DiscoveryLogic.statusNoteRes(o.str("status"), false)?.let { tr(it) }
        val choice = DiscoveryLogic.choice(o, { tr(R.string.pc_said_fmt, it) }, { tr(R.string.pc_picked_fmt, it) })
        DoneRow(title, note, (body + sources + listOfNotNull(choice)).distinct()) {
            if (!hidden) DiscoveryLogic.sideChat(o)?.let { sid -> TextAction(tr(R.string.pc_open_side)) { onOpenSession(sid) } }
        }
        return
    }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        val isInlineVideo = r.action == "open" && o.obj("file")?.let(InlineVideoLogic::isInline) == true
        val titleArtifact = if (isInlineVideo) null else DiscoveryLogic.titleOpenTarget(o)
        if (titleArtifact != null) {
            // 做完的卡带着产物：标题点了打开那份产物，「已处理」在后台记（同视频播放），记不上也不挡着看
            val openArtifact = LocalOpenArtifact.current
            val titleScope = androidx.compose.runtime.rememberCoroutineScope()
            val titleText = title.ifBlank { o.obj("file")?.str("title")?.takeIf { it.isNotBlank() } ?: r.did.lineSequence().first() }
            Row(
                Modifier.heightIn(min = 44.dp).clip(RoundedCornerShape(8.dp)).clickable(role = Role.Button) {
                    openArtifact(titleArtifact)
                    if ((o.str("status") ?: "new") == "new" && r.action == "open") titleScope.launch {
                        runCatching { g.client.request("proactive.card.act", jsonOf("item_id" to r.id, "action" to r.action), timeoutMs = 60_000) }
                            .getOrNull()?.obj("item")?.let(onUpdate)
                    }
                },
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Icon(FamiliarIcons.file, null, tint = Muse.link, modifier = Modifier.size(20.dp))
                Text(titleText, style = MuseType.list, color = Muse.link)
            }
        } else if (title.isNotBlank()) Text(title, style = MuseType.list)
        var expanded by rememberSaveable(r.key) { mutableStateOf(false) }
        var clipped by remember(body) { mutableStateOf(false) }
        // 只有非执行类摘要可以折叠。确认或重试前始终展示完整的操作内容。
        val limit = !expanded && !DiscoveryLogic.isExecute(r.action)
        if (body.isNotEmpty()) Text(body.joinToString("\n"), style = MuseType.bodyCompact, color = Muse.textSecondary,
            maxLines = if (limit) 3 else Int.MAX_VALUE, overflow = TextOverflow.Ellipsis,
            onTextLayout = { if (limit) clipped = it.hasVisualOverflow })
        if (expanded) sources.forEach { Text(it, style = MuseType.caption) }
        MediaPrefetchLine(o.obj("file")) // 带视频的卡：后台缓存进度 / 「已存好」
        if (DiscoveryLogic.canRetry(o)) DiscoveryLogic.progressLabel(o)?.let { Text(it, style = MuseType.caption) }
        // 〔打开〕一个视频成片：卡里直接放播放器（海报帧 + 播放键），不再进预览页；第一次播放时静默记「已打开」，〔不要〕还在
        val video = remember(o) { if (r.action == "open") o.obj("file")?.takeIf(InlineVideoLogic::isInline)?.let { dev.yoli.pam.net.FileTransfer.Info.of(it) } else null }
        if (video != null) {
            val acts = rememberFileActions(video)
            val scope = androidx.compose.runtime.rememberCoroutineScope()
            InlineVideo(video, fileTitle(video), Modifier.padding(top = 4.dp), onDownload = { acts.fetch { acts.save(it) } }, onPlay = {
                if ((o.str("status") ?: "new") == "new") scope.launch {
                    runCatching { g.client.request("proactive.card.act", jsonOf("item_id" to r.id, "action" to r.action), timeoutMs = 60_000) }
                        .getOrNull()?.obj("item")?.let(onUpdate)
                }
            })
        }
        // 按钮多或文字长时换行（web .pw-actions 是 flex-wrap）
        val dismissible = r.buttonLabel.isNotBlank() && r.dismiss.isNotBlank() && (o.str("status") ?: "new") == "new"
        val details = expanded || clipped || sources.isNotEmpty()
        if ((video == null && r.buttonLabel.isNotBlank()) || dismissible || details) androidx.compose.foundation.layout.FlowRow(
            Modifier.fillMaxWidth().padding(top = 4.dp), horizontalArrangement = Arrangement.spacedBy(4.dp), itemVerticalAlignment = Alignment.CenterVertically,
        ) {
            if (video == null && r.buttonLabel.isNotBlank() && r.review) Pill(tr(R.string.pd_review), { reviewCard(g, snack, r.id, { busy = it }) { it?.let(onUpdate) } }, kind = PillKind.Secondary, enabled = !busy, compact = true)
            else if (video == null && r.buttonLabel.isNotBlank()) Pill(r.buttonLabel, { primary(r) { busy = it } }, kind = PillKind.Primary, enabled = !busy, compact = true)
            if (dismissible) TextAction(r.dismiss, enabled = !busy) { DiscoveryDismiss.start(g, snack, r) { res -> res?.obj("item")?.let(update) } }
            if (details) TextAction(tr(if (expanded) R.string.gv_collapse else R.string.gv_expand)) { expanded = !expanded }
            // 「不再提醒」不放在卡上：和删除一起只在卡右上角的 ⋯ 菜单里（Core 的 menu，PieceActions / CardFrame；统一卡片外壳）
        }
    }
}

/** 处理过就收成一行的项（主动卡、旧主动产出卡、手机任务里批过的审批卡）：整行可点、带展开标记，展开看回原文、当时怎么定的和结果（body 放整张卡），再点收起 */
@Composable
internal fun DoneRow(title: String, note: String?, lines: List<String>, body: (@Composable () -> Unit)? = null, extra: @Composable () -> Unit = {}) {
    var open by rememberSaveable { mutableStateOf(false) }
    val state = tr(if (open) R.string.expanded else R.string.collapsed)
    Column(Modifier.fillMaxWidth()) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                Modifier.weight(1f).heightIn(min = 44.dp).clip(RoundedCornerShape(8.dp)).clickable(role = Role.Button) { open = !open }
                    .semantics(mergeDescendants = true) { stateDescription = state },
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text(title, style = MuseType.list, maxLines = if (open) Int.MAX_VALUE else 2, overflow = TextOverflow.Ellipsis)
                    if (!note.isNullOrBlank()) Text(note, style = MuseType.caption)
                }
                Icon(FamiliarIcons.expand, null, tint = Muse.textTertiary, modifier = Modifier.size(16.dp).rotate(if (open) 180f else 0f))
            }
            extra()
        }
        if (open) Column(Modifier.fillMaxWidth().padding(top = 4.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            lines.filter { it.isNotBlank() }.forEach { Text(it, style = MuseType.body, color = Muse.textSecondary) }
            body?.invoke()
        }
    }
}

/** 次要文字按钮：视觉只是一段灰字，触控区补到 44dp */
@Composable
internal fun TextAction(text: String, enabled: Boolean = true, onClick: () -> Unit) {
    Box(
        Modifier.heightIn(min = 44.dp).widthIn(min = 44.dp).clip(RoundedCornerShape(8.dp))
            .clickable(enabled = enabled, role = Role.Button, onClick = onClick).padding(horizontal = 10.dp),
        contentAlignment = Alignment.Center,
    ) { Text(text, style = MuseType.list, color = Muse.textSecondary.copy(alpha = if (enabled) 1f else 0.4f)) } // 不可点时看得出来：同卡上另一个按钮在等回包时，这几个字变淡
}
