// 聊天里的手机任务卡（docs/design/phone-card.md；照 Mika capsule/CapsuleCardContent.kt 的任务卡，与 web components/PhoneCard.tsx 同卡面）：
// 顶上标题 + 状态 · 用时；左边后台屏小画面（点开放大），右边每步一句话（最近几步，可展开）；下面按状态放要你做的事：
// 等你选 → 问题 + 一键选项；等你批 → 嵌同一张审批卡；要你来 → 说清要你做什么 +「我来处理」/「好了」；排队 → 前面是什么 + 三个按钮。
// 结束后收成一行结果，「查看过程」展开完整步骤。规则在 PhoneCardLogic。
// 小画面只在卡在屏上、App 在前台时取（phone.tasks.watch 续约，frame_ts 变了才 phone.tasks.frame 取图）；读不到画面时画 App 名占位和原因，
// 画面落后步骤时角上写「N 步前」而不是「实时」。
package dev.yoli.pam.ui

import android.app.Activity
import android.graphics.BitmapFactory
import android.util.Base64
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState
import dev.yoli.pam.R
import dev.yoli.pam.hands.MainShare
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private val CardShape = RoundedCornerShape(24.dp)
/** 放大看画面时下面那栏完整步骤的限高：画面仍占大头，步骤在栏里滚 */
private val ZoomStepsMaxHeight = 200.dp

/** 状态说法：按 Core 的 task_state / outcome_kind 取界面文案；等你的三种（选 / 批 / 来）、排队、正在停下是业务阶段，看 state */
private fun stateLabel(c: PhoneCardInfo): String = when (c.taskState) {
    "paused" -> tr(R.string.lp_bg_job_paused)
    "succeeded" -> tr(R.string.phc_done)
    "failed", "cancelled" -> when (c.outcomeKind) {
        "stopped" -> tr(R.string.phc_stopped)
        "interrupted" -> tr(R.string.phc_interrupted)
        "uncertain" -> tr(R.string.phc_uncertain)
        else -> tr(R.string.phc_failed)
    }
    "queued" -> if (c.position > 0) tr(R.string.phc_queued_n, c.position) else tr(R.string.phc_queued)
    "awaiting_user" -> tr(when (c.state) { "choose" -> R.string.phc_choose; "approve" -> R.string.phc_approve; else -> R.string.phc_hands })
    else -> tr(if (c.state == "stopping") R.string.phc_stopping else R.string.phc_working)
}

private fun elapsedText(ms: Long): String {
    val (k, a, b) = PhoneCards.elapsed(ms)
    return when (k) { 0 -> tr(R.string.phc_sec, a.toInt()); 1 -> tr(R.string.phc_min_sec, a.toInt(), b.toInt()); else -> tr(R.string.phc_hour_min, a.toInt(), b.toInt()) }
}

/** since：这份数据到手之后又过了多久（进行中的卡一秒一跳；结束的传 0）。用时的底数是 Core 给的 elapsed_ms */
private fun subLine(c: PhoneCardInfo, since: Long) = stateLabel(c) + " · " + elapsedText(c.elapsedMs + since)

private fun resultLine(c: PhoneCardInfo) = c.line.ifBlank { tr(if (c.state == "done") R.string.phc_did else if (c.outcomeKind == "stopped") R.string.phc_halted else R.string.phc_failed) }

private fun aheadLine(c: PhoneCardInfo): String {
    val a = c.ahead ?: return tr(R.string.phc_ahead_none)
    return tr(R.string.phc_ahead_fmt, if (a.session.isNotBlank()) tr(R.string.phc_from_fmt, a.session) else "", a.goal, a.doing.ifBlank { tr(R.string.phc_just_started) })
}

@Composable
fun PhoneCardView(c: PhoneCardInfo, vm: ChatViewModel) {
    val life by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    val front = life.isAtLeast(Lifecycle.State.RESUMED) // 卡在列表里组合着 ≈ 在屏上附近；再要求 App 在前台
    val now by produceNow(!c.ended && front)
    val arrived = remember(c) { System.currentTimeMillis() } // 这份数据到手的时刻：用时 = Core 给的 elapsed_ms + 之后过的这段
    if (c.ended) { EndedCard(c, vm); return }
    var all by remember(c.runId) { mutableStateOf(false) }
    var zoom by remember { mutableStateOf(false) }
    var img by remember(c.runId) { mutableStateOf<ImageBitmap?>(null) }
    var imgTs by remember(c.runId) { mutableLongStateOf(0L) }
    val scope = rememberCoroutineScope()
    // 看着的时候续约：Core 只在有人看时让手机传画面；回包顺带是卡此刻的样子（重进页面后接上进行中的卡）
    LaunchedEffect(c.runId, front) {
        if (!front) return@LaunchedEffect
        while (true) {
            val r = runCatching { vm.coreClient.request("phone.tasks.watch", jsonOf("run_id" to c.runId), timeoutMs = 10_000, waitConnectedMs = 2_000) }
            r.getOrNull()?.obj("phone")?.let(PhoneCards::parse)?.let(vm::phoneCard)
            // Core 说已经结束了、而这张卡还画着进行中（结束事件只推在线端，漏了就只剩这条线索）：重拉历史换成结束后的卡，不再续约
            if (PhoneCards.runGone(r.exceptionOrNull())) { vm.phoneRunGone(c.runId); return@LaunchedEffect }
            delay(PhoneCards.WATCH_EVERY_MS)
        }
    }
    // frame_ts 变了、卡在屏上时才取图
    LaunchedEffect(c.runId, c.frameTs, front) {
        if (!PhoneCards.wantsFrames(c, front) || c.frameTs <= 0 || c.frameTs <= imgTs) return@LaunchedEffect
        var failures = 0
        while (true) {
            val r = runCatching { vm.coreClient.request("phone.tasks.frame", jsonOf("run_id" to c.runId), timeoutMs = 10_000, waitConnectedMs = 2_000) }.getOrNull()
            val b64 = r?.str("jpeg_b64")
            val bmp = b64?.let { withContext(Dispatchers.Default) { runCatching { Base64.decode(it, Base64.DEFAULT).let { d -> BitmapFactory.decodeByteArray(d, 0, d.size) } }.getOrNull() } }
            if (r != null && bmp != null) { img = bmp.asImageBitmap(); imgTs = r.long("frame_ts") ?: c.frameTs; return@LaunchedEffect }
            delay(PhoneCards.frameRetryDelayMs(failures++) ?: return@LaunchedEffect) // 取失败不能就此停在旧图上：隔一会儿再取，几次不行等下一帧
        }
    }
    val live = c.state != "stopping" && !(c.state == "queued" && c.optionCard != null) // 排队卡上有「不做了」，不再放「停止」
    Column(Modifier.fillMaxWidth(BUBBLE_MAX).clip(CardShape).background(Muse.agentBubble).padding(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(32.dp).clip(RoundedCornerShape(10.dp)).background(Muse.accentSoft), contentAlignment = Alignment.Center) {
                Icon(FamiliarIcons.phone, null, Modifier.size(16.dp), tint = Muse.accent)
            }
            Column(Modifier.padding(start = 10.dp).weight(1f)) {
                Text(c.title, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.semantics { heading() })
                Text(subLine(c, (now - arrived).coerceAtLeast(0)), style = MuseType.caption.copy(color = if (c.needsYou) Muse.warn else Muse.textSecondary, fontWeight = if (c.needsYou) FontWeight.SemiBold else FontWeight.Normal))
            }
            if (live) Text(tr(R.string.phc_stop), style = MuseType.caption.copy(color = Muse.textSecondary),
                modifier = Modifier.clip(RoundedCornerShape(8.dp)).clickable(role = Role.Button) {
                    scope.launch { runCatching { vm.coreClient.request("phone.tasks.stop", jsonOf("run_id" to c.runId)) }.onFailure { vm.toast(tr(R.string.phc_stop_failed)) } }
                }.padding(6.dp))
        }
        if (PhoneCards.showsScreen(c)) Row(verticalAlignment = Alignment.Top) { // 顶对齐：步骤变长只在画面下方留白，不在画面上方留一大块
            MiniScreen(c, img, imgTs) { zoom = true }
            Box(Modifier.padding(start = 12.dp).weight(1f)) { Steps(c, all, onAll = { all = true }, onFold = { all = false }) }
        }
        StateBlock(c, vm)
        Decided(c, vm)
    }
    val shown = img
    if (zoom && shown != null) Dialog(onDismissRequest = { zoom = false }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Column(Modifier.fillMaxSize().background(Color(0xCC000000)).clickable { zoom = false }, horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
            Image(shown, tr(R.string.phc_screen_desc), Modifier.fillMaxWidth(0.86f).weight(1f, fill = false).clip(RoundedCornerShape(18.dp)), contentScale = ContentScale.Fit)
            // 步骤栏吃掉点按：在里面点一下、滑一下是看步骤，不是关掉放大层（关：点画面外、点画面、返回键）
            if (c.steps.isNotEmpty()) ScrollingSteps(c.steps, Modifier.padding(top = 12.dp).fillMaxWidth(0.86f).heightIn(max = ZoomStepsMaxHeight)
                .clip(RoundedCornerShape(18.dp)).background(Muse.agentBubble)
                .clickable(interactionSource = remember { MutableInteractionSource() }, indication = null, onClick = {}).padding(14.dp), currentIsLive = c.state == "working")
            Text(tr(R.string.phc_zoom_close), style = MuseType.caption.copy(color = Color(0xCCFFFFFF)), modifier = Modifier.padding(top = 12.dp))
        }
    }
}

@Composable
private fun produceNow(on: Boolean): androidx.compose.runtime.State<Long> {
    val s = remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(on) { while (on) { s.longValue = System.currentTimeMillis(); delay(1000) } }
    return s
}

/** 后台屏小画面；没有画面时一块写着 App 名的占位，不留空 */
@Composable
private fun MiniScreen(c: PhoneCardInfo, img: ImageBitmap?, imgTs: Long, onZoom: () -> Unit) {
    val shape = RoundedCornerShape(12.dp)
    // 宽固定、高由画面自己的比例定（有帧用帧尺寸，无帧用本机型 1080×2400），不跟旁边步骤的高度走
    val ratio = if (img != null) PhoneCards.previewAspect(img.width, img.height) else PhoneCards.previewAspect(c.frameW, c.frameH)
    val m = Modifier.width(68.dp).aspectRatio(ratio).clip(shape).background(Muse.fill).border(1.dp, Muse.divider, shape)
    if (img == null) Column(m.padding(6.dp).semantics { contentDescription = tr(R.string.phc_no_screen) }, horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Icon(FamiliarIcons.phone, null, Modifier.size(20.dp), tint = Muse.textTertiary)
        Text(c.app?.takeIf { it.isNotBlank() } ?: tr(R.string.phc_phone), style = MuseType.caption.copy(color = Muse.textSecondary, fontWeight = FontWeight.SemiBold), maxLines = 2,
            modifier = Modifier.padding(top = 4.dp))
        Text(c.frameNote.ifBlank { tr(R.string.phc_no_screen) }, style = MuseType.caption.copy(fontSize = androidx.compose.ui.unit.TextUnit(10f, androidx.compose.ui.unit.TextUnitType.Sp)), maxLines = 4)
    } else Box(m.clickable(onClickLabel = tr(R.string.phc_zoom)) { onZoom() }) {
        Image(img, tr(R.string.phc_screen_desc), Modifier.fillMaxSize(), contentScale = ContentScale.Crop, alignment = Alignment.TopCenter)
        val behind = PhoneCards.framesBehind(c, imgTs)
        Text(if (behind > 0) tr(R.string.phc_behind, behind) else if (PhoneCards.frameStale(c, imgTs)) tr(R.string.phc_stale) else tr(R.string.phc_live), style = MuseType.caption.copy(color = Color.White, fontSize = androidx.compose.ui.unit.TextUnit(10f, androidx.compose.ui.unit.TextUnitType.Sp)),
            modifier = Modifier.align(Alignment.BottomStart).padding(4.dp).clip(RoundedCornerShape(7.dp)).background(Color(0xAA000000)).padding(horizontal = 5.dp))
    }
}

/** 收着：最近 STEPS_SHOWN 步、每步最多 STEP_LINES 行，和小画面差不多高；展开：全部步骤在限高的框里滚（停在最新一步），卡不再跟着变长 */
@Composable
private fun Steps(c: PhoneCardInfo, all: Boolean, onAll: () -> Unit, onFold: () -> Unit) {
    val (list, hidden) = PhoneCards.shownSteps(c, all)
    if (list.isEmpty()) { Text(tr(R.string.phc_opening), style = MuseType.body.copy(color = Muse.textTertiary)); return }
    // 不到 STEPS_SHOWN 步但某一步被截成两行：也要给个入口看全，不然那句话就看不到了。
    // 只按 runId 记：步骤只往后加，被截的那步不会消失；按步骤列表记的话展开后来了新步骤会清掉它，「收起」跟着没了
    var clipped by remember(c.runId) { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (hidden > 0) Text(tr(R.string.phc_more, hidden), style = MuseType.caption.copy(color = Muse.link), modifier = Modifier.clickable(role = Role.Button) { onAll() })
        if (all) {
            ScrollingSteps(list, Modifier.heightIn(max = PhoneCards.EXPANDED_STEPS_MAX_DP.dp), currentIsLive = c.state == "working")
            if (c.steps.size > PhoneCards.STEPS_SHOWN || clipped) Text(tr(R.string.phc_collapse), style = MuseType.caption.copy(color = Muse.link), modifier = Modifier.clickable(role = Role.Button) { onFold() })
        } else {
            list.forEachIndexed { i, s -> StepRow(s.text, cur = c.state == "working" && i == list.lastIndex, steer = s.steer, maxLines = PhoneCards.STEP_LINES, onOverflow = { if (it) clipped = true }) }
            if (hidden == 0 && clipped) Text(tr(R.string.phc_expand), style = MuseType.caption.copy(color = Muse.link), modifier = Modifier.clickable(role = Role.Button) { onAll() })
        }
    }
}

/** 全部步骤在给定限高里滚（verticalScroll 有界高，放在聊天 LazyColumn 的条目里合法；滚到头再交给外层列表）。
 *  打开时和来了新步骤时滚到最新一步，但他往上翻着看的时候不拽回去 */
@Composable
private fun ScrollingSteps(steps: List<PhoneStep>, modifier: Modifier, currentIsLive: Boolean = false) {
    val scrollState = rememberScrollState()
    // 规则在 FollowBottom：maxValue 量出来之前不下结论（按跟随），只有他自己滚离底才脱离；value、maxValue、在不在滚三样一起看
    LaunchedEffect(scrollState) {
        var follow = FollowBottomState()
        var autoScrolling = false
        snapshotFlow { Triple(scrollState.value, scrollState.maxValue, scrollState.isScrollInProgress) }.collect { (value, maxValue, inProgress) ->
            follow = FollowBottom.observe(follow, value, maxValue, userScrolling = inProgress && !autoScrolling)
            if (!FollowBottom.wantsAutoScroll(follow, value, maxValue)) return@collect
            autoScrolling = true
            try {
                scrollState.scrollTo(maxValue)
            } catch (interrupted: CancellationException) {
                // 他的手势抢走了滚动（用户输入优先级更高）：不当失败处理，接下来的「在滚」会照手势重新判定
                if (!currentCoroutineContext().isActive) throw interrupted
            } finally {
                autoScrolling = false
            }
        }
    }
    Column(modifier.verticalScroll(scrollState), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        steps.forEachIndexed { i, s -> StepRow(s.text, cur = currentIsLive && i == steps.lastIndex, steer = s.steer) }
    }
}

/** 一段可能很长的说明（问题、要你做什么、结果）：先最多 BLURB_LINES 行，放不下才出「展开」（同 GoalBlurb） */
@Composable
private fun BlurbText(text: String, style: androidx.compose.ui.text.TextStyle, modifier: Modifier = Modifier) {
    var open by remember(text) { mutableStateOf(false) }
    var overflowing by remember(text) { mutableStateOf(false) }
    Column(modifier) {
        Text(text, style = style, maxLines = if (open) Int.MAX_VALUE else PhoneCards.BLURB_LINES, overflow = TextOverflow.Ellipsis,
            onTextLayout = { if (!open) overflowing = it.hasVisualOverflow })
        if (overflowing || open) Text(tr(if (open) R.string.phc_collapse else R.string.phc_expand), style = MuseType.caption.copy(color = Muse.link),
            modifier = Modifier.padding(top = 2.dp).clip(RoundedCornerShape(8.dp)).clickable(role = Role.Button) { open = !open }.padding(vertical = 4.dp))
    }
}

@Composable
private fun StepRow(text: String, cur: Boolean, steer: Boolean = false, maxLines: Int = Int.MAX_VALUE, onOverflow: (Boolean) -> Unit = {}) {
    Row(verticalAlignment = Alignment.Top) {
        val a = if (cur && !LocalReduceMotion.current) rememberInfiniteTransition(label = "pc").animateFloat(1f, 0.35f, infiniteRepeatable(tween(800), RepeatMode.Reverse), label = "pd").value else 1f
        Box(Modifier.padding(top = 7.dp).size(6.dp).alpha(a).clip(CircleShape).background(if (cur) Muse.accent else Muse.textTertiary.copy(alpha = 0.5f)))
        // 聊天里送进来的那句（kind=steer）用强调色，与 web .ph-steps li.steer 同
        Text(text, style = MuseType.body.copy(color = if (steer) Muse.accent else if (cur) Muse.text else Muse.textSecondary, fontWeight = if (cur) FontWeight.Medium else FontWeight.Normal),
            maxLines = maxLines, overflow = TextOverflow.Ellipsis, onTextLayout = { onOverflow(it.hasVisualOverflow) }, modifier = Modifier.padding(start = 8.dp))
    }
}

/** 按状态放要你做的事 */
@Composable
private fun StateBlock(c: PhoneCardInfo, vm: ChatViewModel) {
    val st by vm.state.collectAsState()
    when (c.state) {
        "choose" -> Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            PcDivider()
            BlurbText(c.question, style = MuseType.body.copy(fontWeight = FontWeight.Medium))
            val options = c.cardOptions.takeIf { MainShare.optionLabels(it).isNotEmpty() } ?: c.options
            Choices(c.optionCard, options, st.messages, vm, primary = null, labels = MainShare.optionLabels(options))
        }
        "approve" -> Column {
            PcDivider()
            val a = PhoneCards.approvalFor(c, st.approvals)
            if (a == null) Text(tr(R.string.phc_wait_approve, c.label.ifBlank { tr(R.string.phc_place_order) }), style = MuseType.body.copy(fontWeight = FontWeight.Medium), modifier = Modifier.padding(top = 12.dp))
            else ApprovalCardView(a, vm, assistantName())
        }
        "hands_on" -> Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            PcDivider()
            BlurbText(c.reason.ifBlank { tr(R.string.phc_hands_default) }, style = MuseType.body.copy(color = Muse.warn, fontWeight = FontWeight.Medium))
            if (c.locked || !c.foreground) {
                Text(tr(if (c.locked) R.string.phone_step_open_locked else R.string.phone_step_open_manually), style = MuseType.caption.copy(color = Muse.textSecondary))
            }
            val ctx = LocalContext.current
            // 那一页已经挪到手机主屏：「我来处理」先把那一页带到前台；带不成才把 Familiar 退到后台
            Choices(c.optionCard, c.cardOptions, st.messages, vm, primary = c.cardOptions.firstOrNull(), labels = MainShare.optionLabels(c.cardOptions),
                lead = if (c.foreground) ({ PillButton(tr(R.string.phc_take_over), primary = true) { dev.yoli.pam.hands.display.AgentScreen.bringHandedPage { (ctx as? Activity)?.moveTaskToBack(true) } } }) else null)
        }
        "queued" -> Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(aheadLine(c), style = MuseType.body.copy(fontWeight = FontWeight.Medium))
            // Core phone_use 的队列选项是 [jump?, wait, drop]。仅翻译按钮，选择和回传仍用原值。
            val options = c.cardOptions
            val labels = listOf(R.string.phc_queue_jump, R.string.phc_queue_wait, R.string.phc_queue_drop)
                .takeLast(options.size).takeIf { options.size in 2..3 }.orEmpty()
            Choices(c.optionCard, options, st.messages, vm, primary = options.getOrNull(options.size - 2), labels = labels)
        }
        else -> {}
    }
}

@Composable
private fun PcDivider() = Box(Modifier.fillMaxWidth().height(1.dp).background(Muse.divider))

/** 一排按钮：点的是 Core 给这件事出的选项卡（同一套 chat.option.select，Core 直接送回手机那一页）。
 *  聊天正在写回复时这几个按钮照样能点（BUG-47）：手机任务常常在后台跑，它问的话不能因为主聊天在忙就点不动；
 *  忙时这一下由 Core 定去向（并进当前这一轮 / 排队），送出去之前按钮上转圈、别让人点两下。 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Choices(pid: String?, options: List<String>, msgs: List<ChatMsg>, vm: ChatViewModel, primary: String?, labels: List<Int> = emptyList(), lead: (@Composable () -> Unit)? = null) {
    val p = pid?.let { id -> msgs.firstNotNullOfOrNull { m -> m.presentations.firstOrNull { it.id == id } } }
    if ((p == null || options.isEmpty()) && lead == null) return
    val picked = p?.selectedText
    var sending by remember(p?.id) { mutableStateOf<String?>(null) } // 这一下还在路上（要等主模型把动作送进任务）
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        lead?.invoke()
        if (p != null) options.forEachIndexed { index, o ->
            val i = p.options.indexOf(o).takeIf { it >= 0 } ?: options.indexOf(o)
            PillButton(labels.getOrNull(index)?.let { tr(it) } ?: o, primary = o == primary && lead == null, selected = picked == o, busy = sending == o,
                enabled = picked == null && sending == null) { sending = o; vm.selectOption(p, i) { sending = null } }
        }
    }
}

@Composable
private fun PillButton(text: String, primary: Boolean = false, selected: Boolean = false, busy: Boolean = false, enabled: Boolean = true, onClick: () -> Unit) {
    val bg = when { selected -> Modifier.background(Muse.accentSoft); primary -> Modifier.background(Muse.primaryGradient); else -> Modifier.background(Muse.fill) }
    Box(Modifier.heightIn(min = 36.dp).clip(RoundedCornerShape(18.dp)).then(bg).clickable(enabled = enabled, role = Role.Button) { onClick() }
        .alpha(if (!enabled && !selected) 0.4f else 1f).padding(horizontal = 14.dp, vertical = 8.dp), contentAlignment = Alignment.Center) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            if (busy) CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 1.5.dp, color = Muse.accent)
            Text(text, style = MuseType.body.copy(color = when { selected -> Muse.accent; primary -> Muse.onAccent; else -> Muse.text }, fontWeight = FontWeight.SemiBold))
        }
    }
}

/** 这件事里他定过的：答过的问题一行一句，批过的审批卡收成一行、点开是整张卡 */
@Composable
private fun Decided(c: PhoneCardInfo, vm: ChatViewModel, modifier: Modifier = Modifier) {
    val st by vm.state.collectAsState()
    val (asked, approvals) = PhoneCards.decided(c.runId, st.approvals, st.messages)
    if (asked.isEmpty() && approvals.isEmpty()) return
    val name = assistantName()
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        PcDivider()
        asked.forEach { (q, picked) ->
            Column {
                if (q.isNotBlank()) Text(q, style = MuseType.body.copy(color = Muse.textSecondary))
                Text(tr(R.string.phc_picked_fmt, picked), style = MuseType.caption)
            }
        }
        approvals.forEach { a -> androidx.compose.runtime.key(a.id) { DecidedApprovalRow(a, vm, name) } }
    }
}

/** 结束后收成一行：结果一句话，「查看过程」展开全部步骤；他定过的问题和审批卡留在下面 */
@Composable
private fun EndedCard(c: PhoneCardInfo, vm: ChatViewModel) {
    var open by remember(c.runId) { mutableStateOf(false) }
    val ok = c.state == "done"
    Column(Modifier.fillMaxWidth(BUBBLE_MAX).clip(CardShape).background(Muse.agentBubble).padding(horizontal = 14.dp, vertical = 12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            // 没做成是个状态标记：不画成圆底的 ✕（像关闭按钮）
            Box(Modifier.size(22.dp).clip(CircleShape).background(if (ok) Muse.successFill else Color.Transparent), contentAlignment = Alignment.Center) {
                Icon(if (ok) FamiliarIcons.check else FamiliarIcons.warn, null, Modifier.size(14.dp), tint = if (ok) Muse.success else Muse.textSecondary)
            }
            Column(Modifier.padding(start = 10.dp).weight(1f)) {
                Text(c.title, style = MuseType.body.copy(fontWeight = FontWeight.SemiBold), maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(subLine(c, 0), style = MuseType.caption)
            }
            if (c.steps.isNotEmpty()) Text(tr(if (open) R.string.phc_collapse else R.string.phc_view), style = MuseType.caption.copy(color = Muse.link),
                modifier = Modifier.clip(RoundedCornerShape(8.dp)).clickable(role = Role.Button) { open = !open }.padding(6.dp))
        }
        BlurbText(resultLine(c), style = MuseType.body.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 32.dp, top = 4.dp))
        Decided(c, vm, Modifier.padding(start = 32.dp, top = 8.dp))
        if (open) Column(Modifier.padding(start = 32.dp, top = 8.dp)) {
            Box(Modifier.fillMaxWidth().height(1.dp).background(Muse.divider))
            Spacer(Modifier.height(8.dp))
            ScrollingSteps(c.steps, Modifier.heightIn(max = PhoneCards.EXPANDED_STEPS_MAX_DP.dp))
        }
    }
}
