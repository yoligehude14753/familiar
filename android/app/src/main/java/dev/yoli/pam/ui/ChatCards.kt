// 聊天里的卡片（specs/cards-widgets.md）：presentation（option / idea / file / letter / generic_list / external_link / browser_task / navigation / local_map），
// 任务卡和选项沿用聊天底色，选中时强调。选项卡与清单卡点了代发（chat.option.select / chat.list.select），简报卡记已打开；不认识的 kind 不渲染。审批卡在 ApprovalCards.kt。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.content.Intent
import android.net.Uri
import androidx.compose.animation.animateColorAsState
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.sp
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.layout.Placeable
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionOnScreen
import androidx.compose.ui.unit.toSize
import androidx.compose.ui.unit.dp
import dev.yoli.pam.hands.MainShare
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.launch
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.bool

/** Android 能渲染的 presentation kind（cards-widgets §2.6），连上后报给 Core；和 web 的 lib/chat.ts 同一份清单（image 由 ChatMessage 画） */
val SUPPORTED_PRESENTATIONS = listOf("option", "idea", "file", "letter", "generic_list", "external_link", "browser_task", "navigation", "local_map", "image", "workflow_run", "html_widget", "image_picker", "proactive_card", "module_switch", "forget")

@Composable
fun PresentationCard(p: Presentation, vm: ChatViewModel, onOpenArtifact: (String) -> Unit, onOpenSession: (String) -> Unit, host: ChatMsg? = null,
                     shape: androidx.compose.ui.graphics.Shape = Squircle24, // shape：消息流里按分组角帽给（chat-messages E06 E20）
                     corners: Corners = Corners.all(24f)) { // corners：长按挖空用，与 shape 同值
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val d = p.data
    fun open(url: String?, fail: String = tr(R.string.card_link_fail)) {
        if (url.isNullOrBlank()) return
        if (runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }.isFailure) snack.show(fail)
    }
    // 在建立外壳、菜单和长按区域之前，按消息分组使用的同一规则过滤空卡。
    if (p.kind !in SUPPORTED_PRESENTATIONS || !ChatLogic.hasCardContent(p)) return
    if (LocalModules.current.cardOff(p.kind)) return // 关着的功能模块的卡片不画（client.cards，docs/design/modules.md）
    CardLongPress(p, host, vm, corners) { more ->
        val width = Modifier.fillMaxWidth(if (host != null && p.kind != "file") 1f else BUBBLE_MAX)
        if (p.kind == "option") {
            OptionCard(p, vm, width, more)
            return@CardLongPress
        }
        Row(width.clip(shape).background(Muse.agentBubble).border(1.dp, Muse.divider, shape)) {
            Column(Modifier.weight(1f).padding(start = 14.dp, top = 14.dp, bottom = 14.dp, end = if (more == null) 14.dp else 0.dp)) {
                when (p.kind) {
                    "idea" -> if (d.str("idea_id") != null) IdeaChatCard(d, onOpenSession)
                    "file" -> if (d.str("artifact_id") != null || d.str("viewer") == "bundle") FileCard(d, p.id, vm::fileOpened) else CardHead(FamiliarIcons.file, null, d.str("title") ?: tr(R.string.kind_file), null, null)
                    "letter" -> LetterCard(p, vm) { u -> open(u) }
                    "generic_list" -> ListCard(p, vm) { u -> open(u) }
                    "external_link" -> {
                        val url = d.str("url")?.takeIf { it.startsWith("http://") || it.startsWith("https://") } ?: return@Column
                        val host2 = d.str("domain")?.takeIf { it.isNotBlank() } ?: Uri.parse(url).host?.removePrefix("www.")
                        val t = d.str("title")?.trim()?.takeIf { it.isNotBlank() }
                        Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).clickable(onClickLabel = tr(R.string.open)) { open(url) }, verticalAlignment = Alignment.Top) {
                            // 没有标题时第一行是域名，第三行就不再重复（§6.2）
                            Box(Modifier.weight(1f)) { CardHead(FamiliarIcons.globe, null, t ?: host2 ?: "", d.str("description"), host2?.takeIf { t != null && t != it }) }
                            Icon(FamiliarIcons.ext, null, tint = Muse.textTertiary, modifier = Modifier.padding(start = 8.dp, top = 2.dp).size(16.dp))
                        }
                    }
                    "local_map" -> MapCard(d) { u -> open(u, tr(R.string.card_map_fail)) }
                    "navigation" -> NavCard(d)
                    "html_widget" -> HtmlWidgetCard(p, onOpenArtifact) // 网页卡、图片选择卡在 WidgetCards.kt
                    "image_picker" -> ImagePickerCard(p, vm)
                    "module_switch" -> ModuleSwitchCard(p) // 助理替你开关功能后的一行结果 +「撤销」（T-325）
                    "workflow_run" -> WorkflowRunCard(p) // 工作流运行卡（workflows 模块关着不画内容）
                    "proactive_card" -> ProactiveExitCard(p, onOpenSession, host?.label) // 主动出口卡（ProactiveDiscovery.kt）
                    "forget" -> ForgetCardView(p) // 「忘掉 X」三类预览卡（ForgetCard.kt，T-097）
                    "browser_task" -> BrowserTaskCard((d["browserTask"] as? kotlinx.serialization.json.JsonObject) ?: d) // 卡片本体在 Browser.kt（browser-ui BU-02…BU-08）
                }
            }
            if (more != null) CardMoreButton(more)
        }
    }
}

/** 卡片外壳的头部（§3）：40×40 图标块（emoji 直接放）+ 标题 type-card-title + 副标题 type-body 次要色 + 补充 type-caption，居左。
 *  图标块用强调色底 + 强调色图标（同 web `.pc-icon` 的 accent-bg / accent），在实体卡面上看得清；emoji 用中性底。 */
@Composable
fun CardHead(icon: ImageVector, emoji: String?, title: String, subtitle: String?, extra: String?) {
    Row(verticalAlignment = Alignment.Top) {
        val hasEmoji = !emoji.isNullOrBlank()
        Box(Modifier.size(40.dp).clip(RoundedCornerShape(12.dp)).background(if (hasEmoji) Muse.fill else Muse.accentSoft), contentAlignment = Alignment.Center) {
            if (hasEmoji) Text(emoji, fontSize = 22.sp) else Icon(icon, null, tint = Muse.accent, modifier = Modifier.size(20.dp))
        }
        Column(Modifier.padding(start = 12.dp).weight(1f)) {
            // 标题最多三行、副标题四行、补充两行：卡上写的是完整一句，不要两行就省略号（BUG-22）
            if (title.isNotBlank()) Text(title, style = MuseType.cardTitle, maxLines = 3, overflow = TextOverflow.Ellipsis)
            if (!subtitle.isNullOrBlank()) Text(subtitle, style = MuseType.bodyCompact.copy(color = Muse.textSecondary), maxLines = 4, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
            if (!extra.isNullOrBlank()) Text(extra, style = MuseType.caption, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp))
        }
    }
}

/** 兼容旧调用：图标 + 标题 + 副标题 + 操作 */
@Composable
fun CardBody(icon: ImageVector, title: String, subtitle: String?, actions: @Composable () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) { CardHead(icon, null, title, subtitle, null); actions() }
}

/** 卡片也能长按出 心情 / 回复（F27，§11）：回复时引用条写卡片标题；不提供复制 */
@Composable
private fun CardLongPress(p: Presentation, host: ChatMsg?, vm: ChatViewModel, corners: Corners, content: @Composable ((() -> Unit)?) -> Unit) {
    if (host == null) { content(null); return }
    val title = listOf(p.data.str("title"), p.data.str("name"), if (p.kind == "external_link") p.data.str("domain") else null)
        .firstOrNull { !it.isNullOrBlank() } ?: tr(R.string.card_generic) // 空串也落到「卡片」（与 web 的 || 一致）
    // 可用时，⋯ 与长按使用同一个菜单。文件卡自带 ⋯，只复用长按和删除操作。
    PieceActions(host, vm, corners, quoteText = title, quoteId = p.id, mute = ChatLogic.muteOnCard(host, p), cards = listOf(p.id).takeIf { ChatLogic.canDeleteCard(host, p.kind, p.id) },
        menu = p.menu, frame = true, ownMore = p.kind == "file") { m, more -> Box(m) { content(more) } }
}

@Composable
private fun CardMoreButton(openMenu: () -> Unit) {
    androidx.compose.material3.IconButton(openMenu, Modifier.size(44.dp)) {
        Icon(FamiliarIcons.more, tr(R.string.card_actions), Modifier.size(20.dp), tint = Muse.textSecondary)
    }
}

/** 卡片自己的 ⋯ 菜单（文件卡）出「删除」时调它：弹同一个确认框、走同一条删除；PieceActions 在能删卡时提供 */
val LocalCardDelete = androidx.compose.runtime.staticCompositionLocalOf<(() -> Unit)?> { null }

/** 消息里正文以外的条目（卡片、图片、用户附件）的长按浮层 + TalkBack 自定义操作（F27，RU-A1-7）：心情 / 回复，用户附件另有删除；不提供复制。
 *  quoteText / quoteId：回复时引用条写什么、reply_to 发哪个 id（卡片发 presentation_id，null = 宿主消息）。
 *  content 将 Modifier 挂在条目本身上（长按区域、挖空框就是它），仅在菜单可用时布局按钮。 */
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
fun PieceActions(host: ChatMsg, vm: ChatViewModel, corners: Corners, quoteText: String, quoteId: String? = null, canDelete: Boolean = false,
                 cards: List<String>? = null, // 非空：这是消息里的卡 / 图片，删除只删这几张（ChatLogic.canDeleteCard）
                 mute: String? = null, // 仅旧 Core（menu 为 null）回退用：「这类事以后不用管」的文字，落在第一张非选项卡上（ChatLogic.muteOnCard）
                 menu: List<CardMenuItem>? = null, // Core 声明的 ⋯ 菜单项（Presentation.menu）；frame=true 时以它为准，null = 老 Core 回退
                 ownMore: Boolean = false, // 卡自己已经画了可见的 ⋯（文件卡）：不叠第二个，长按仍打开这个浮层
                 frame: Boolean = false, // true = 这是一张卡，点 ⋯ 和长按打开同一个浮层；气泡 / 用户附件 / 图片不画
                 content: @Composable (Modifier, (() -> Unit)?) -> Unit) {
    val ft = cardMenuFallbackText()
    val items = if (!frame) emptyList() else CardMenuLogic.resolve(menu) {
        CardMenuLogic.fallbackCard(host.id, quoteId, !cards.isNullOrEmpty(), mute, host.label?.muted == true, ft)
    }
    val deletable = !frame && (canDelete || !cards.isNullOrEmpty())
    val haptic = androidx.compose.ui.platform.LocalHapticFeedback.current
    val viewport = LocalChatViewport.current
    var bounds by remember { mutableStateOf<androidx.compose.ui.geometry.Rect?>(null) }
    var press by remember { mutableStateOf<PressFrame?>(null) }
    var picker by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }
    val density = androidx.compose.ui.platform.LocalDensity.current
    val user = host.role == "user"
    val ok = !host.streaming && host.stable && !host.failed
    val canReact = ok && Reactions.on && !user // 用户消息没有心情入口（RU-M3）
    val mine = host.userReaction
    val reply = { vm.setQuote(host, quoteText, quoteId) }
    val g = LocalGraph.current
    val snack = LocalSnack.current
    var ask by remember { mutableStateOf<CardMenuItem?>(null) }
    val cardDeleteItem = items.firstOrNull { it.id == "delete" }
    fun pick(i: CardMenuItem) { if (i.hasConfirm) ask = i else runCardMenu(g, snack, i) { vm.dropAfterGone(i) } }
    val actions = buildList {
        if (canReact) add(androidx.compose.ui.semantics.CustomAccessibilityAction(tr(R.string.react)) { picker = true; true })
        if (canReact && mine != null) add(androidx.compose.ui.semantics.CustomAccessibilityAction(tr(R.string.remove_reaction, mine)) { vm.react(host, null); true })
        if (ok) add(androidx.compose.ui.semantics.CustomAccessibilityAction(tr(R.string.reply)) { reply(); true })
        if (deletable) add(androidx.compose.ui.semantics.CustomAccessibilityAction(tr(R.string.delete)) { confirmDelete = true; true })
        items.filter { !it.done }.forEach { i -> add(androidx.compose.ui.semantics.CustomAccessibilityAction(i.label) { pick(i); true }) }
    }
    fun openMenu(): Boolean {
        val b = bounds ?: return false
        if (!ok) return false
        press = pressFrame(b, viewport.rect) ?: return false
        haptic.performHapticFeedback(androidx.compose.ui.hapticfeedback.HapticFeedbackType.LongPress)
        return true
    }
    androidx.compose.runtime.CompositionLocalProvider(LocalCardDelete provides (if (frame) cardDeleteItem?.let { { pick(it) } } else if (cards.isNullOrEmpty()) null else ({ confirmDelete = true }))) {
        val more: (() -> Unit)? = if (frame && !ownMore && ok) ({ openMenu() }) else null
        content(Modifier.onGloballyPositioned { c ->
            val r = androidx.compose.ui.geometry.Rect(c.positionOnScreen(), c.size.toSize())
            val old = bounds; bounds = r
            // 浮层开着时条目挪动（滚动、新消息、键盘、窗口变化）超过 1dp 就关闭（RU-A1-6，与气泡同）
            if (press != null && old != null && (kotlin.math.abs(old.top - r.top) > density.density || kotlin.math.abs(old.left - r.left) > density.density)) press = null
        }
        .combinedClickable(onClick = {}, onLongClickLabel = tr(if (frame) R.string.card_actions else R.string.more_options), onLongClick = { openMenu() })
        .semantics { customActions = actions }, more)
    }
    press?.let { f ->
        MessageActionsOverlay(f, user, host.createdAt, corners = corners, canReact = canReact, reaction = mine, canReply = ok, canCopy = false,
            onReact = { e -> press = null; vm.react(host, Reactions.next(mine, e)) }, onMore = { press = null; picker = true },
            onReply = { press = null; reply() }, onCopy = {}, onDismiss = { press = null },
            canDelete = deletable, onDelete = { press = null; confirmDelete = true },
            items = items, onItem = { i -> press = null; pick(i) },
            source = if (user) null else host.modelSource?.takeIf { !host.streaming }?.let { ModelSourceLogic.line(it, { n -> tr(R.string.mdl_from_fmt, n) }, tr(R.string.mdl_platform), tr(R.string.mdl_paid)) })
    }
    ask?.let { i -> CardMenuConfirm(i, onConfirm = { ask = null; runCardMenu(g, snack, i) { vm.dropAfterGone(i) } }, onDismiss = { ask = null }) }
    if (confirmDelete) DeleteMessageDialog(onConfirm = { confirmDelete = false; if (cards.isNullOrEmpty()) vm.deleteMessage(host) else vm.deleteCards(host, cards) },
        onDismiss = { confirmDelete = false }, card = !cards.isNullOrEmpty(),
        preview = { if (cards.isNullOrEmpty()) vm.deletePreview("messages.delete_preview", "message_id", host.id) else emptyList() })
    if (picker) ReactionPickerSheet(mine, onPick = { e -> picker = false; vm.react(host, Reactions.next(mine, e)) }, onDismiss = { picker = false })
}

/** 菜单只占首行，剩下的回复和自由输入按整行可用宽度换行。每个子项只测量一次。 */
@Composable
private fun OptionRows(modifier: Modifier, more: (() -> Unit)?, choices: @Composable () -> Unit) {
    Layout(content = {
        choices()
        if (more != null) CardMoreButton(more)
    }, modifier = modifier) { children, bounds ->
        val loose = bounds.copy(minWidth = 0, minHeight = 0)
        val menu = if (more != null) children.last().measure(loose) else null
        val count = children.size - if (menu == null) 0 else 1
        val gap = 8.dp.roundToPx()
        val lineGap = 6.dp.roundToPx()
        val positions = ArrayList<Triple<Placeable, Int, Int>>(count)
        var width = if (menu == null) bounds.maxWidth else bounds.maxWidth - menu.width - gap
        var x = 0
        var y = 0
        var rowHeight = menu?.height ?: 0
        fun nextLine() {
            y += rowHeight + lineGap
            rowHeight = 0
            x = 0
            width = bounds.maxWidth
        }
        if (menu != null && width < 44.dp.roundToPx()) nextLine()
        for (i in 0 until count) {
            val child = children[i].measure(if (x == 0) loose.copy(maxWidth = width) else loose)
            if (x > 0 && x + child.width > width) nextLine()
            positions.add(Triple(child, x, y))
            x += child.width + gap
            rowHeight = maxOf(rowHeight, child.height)
        }
        layout(bounds.maxWidth, (y + rowHeight).coerceIn(bounds.minHeight, bounds.maxHeight)) {
            positions.forEach { (child, left, top) -> child.placeRelative(left, top) }
            menu?.placeRelative(bounds.maxWidth - menu.width, 0)
        }
    }
}

/** 短回复同排，长回复换行。选中状态同时显示勾选标志和浅色背景。 */
@Composable
private fun OptionCard(p: Presentation, vm: ChatViewModel, modifier: Modifier, more: (() -> Unit)?) {
    val phoneLabels = if (p.data.obj("phone") != null) MainShare.optionLabels(p.options) else emptyList()
    val sel = p.selectedIndex?.minus(1) ?: p.selectedText?.let { t -> p.options.indexOf(t).takeIf { it >= 0 } }
    val pending = p.state?.str("pending") == "true"
    val decided = p.selectedText != null
    val busy = vm.state.collectAsState().value.turnActive
    OptionRows(modifier.semantics { contentDescription = tr(R.string.options_group) }, more) {
        p.options.forEachIndexed { i, t ->
            if (t.isBlank()) return@forEachIndexed // 同 web optionRows：没有文字的不画，序号仍是原列表里的
            val isSel = sel == i
            val src = remember { MutableInteractionSource() }
            val focused by src.collectIsFocusedAsState()
            val neutral = Muse.accentTint
            val bg by animateColorAsState(if (isSel) Muse.accentSoft else neutral, motion(150), label = "obg")
            val edge by animateColorAsState(when {
                focused -> Muse.brand
                isSel -> Muse.accentBorder
                else -> Muse.divider.copy(alpha = 0.7f)
            }, motion(150), label = "oedge")
            val enabled = !decided && !busy
            val shape = RoundedCornerShape(12.dp)
            Row(
                Modifier.sizeIn(minWidth = 44.dp, minHeight = 44.dp).clip(shape).background(bg).border(if (focused) 2.dp else 1.dp, edge, shape)
                    .clickable(src, androidx.compose.material3.ripple(), enabled = enabled, role = Role.Button) { vm.selectOption(p, i) }
                    .semantics {
                        selected = isSel
                        stateDescription = when { isSel && pending -> tr(R.string.sending); isSel -> tr(R.string.selected); decided -> tr(R.string.not_selected); else -> tr(R.string.selectable) }
                    }
                    .padding(horizontal = 12.dp, vertical = 7.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(phoneLabels.getOrNull(i)?.let { tr(it) } ?: t, style = MuseType.list, color = when { isSel -> Muse.link; enabled -> Muse.text; else -> Muse.textSecondary },
                    modifier = Modifier.weight(1f, fill = false))
                if (isSel && pending) CircularProgressIndicator(Modifier.padding(start = 8.dp).size(14.dp), strokeWidth = 1.5.dp, color = Muse.accent)
                else if (isSel) Icon(FamiliarIcons.check, null, Modifier.padding(start = 8.dp).size(16.dp), tint = Muse.accent)
            }
        }
        // 自由输入（Core 的 data.free_input）：这张卡上没有可点的答案时，他打的字就是这次回答；忙态 / 已答都停（同上）
        if (ChatLogic.showsFreeInput(p)) FreeInputRow(p, vm, decided, busy)
    }
}

/** 选项卡尾部的自由输入（Core 的 data.free_input，docs/design/options.md §3.1）：模型一个选项都没给时 Core 补「继续 / 取消」并开它。
 *  打的字走 chat.option.select{presentation_id, text}（ChatViewModel.selectOptionText），不是普通聊天发送——这样卡才算答过，
 *  会话里也只留一条回答。忙态 / 已答都停；没发出去（not_found 等）把那句字放回框里，不用重打（同 web）。
 *  输入与选项共用中性表面，发送操作有单独的 44dp 点击区域。 */
@Composable
private fun FreeInputRow(p: Presentation, vm: ChatViewModel, decided: Boolean, busy: Boolean) {
    var draft by remember(p.id) { mutableStateOf("") }
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val off = decided || busy
    val canSend = draft.isNotBlank() && !off
    val submit: () -> Unit = {
        val t = draft.trim()
        if (t.isNotEmpty() && !off) {
            draft = ""
            scope.launch { if (!vm.selectOptionText(p, t)) draft = t } // 没发出去：字放回框里，重新可打
        }
    }
    val shape = RoundedCornerShape(22.dp)
    Row(
        Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(shape).background(Muse.surface).border(1.dp, Muse.divider, shape)
            .alpha(if (off) 0.4f else 1f) // 忙态 / 已答：和上面的胶囊一样淡下去，看得出点不了
            .padding(start = 15.dp, end = 2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.weight(1f)) {
            if (draft.isEmpty()) Text(tr(R.string.option_free_hint), style = MuseType.body.copy(color = Muse.textTertiary), maxLines = 1, overflow = TextOverflow.Ellipsis)
            BasicTextField(
                value = draft, onValueChange = { draft = it.take(200) }, enabled = !off, singleLine = true,
                textStyle = MuseType.body.copy(color = Muse.text), cursorBrush = SolidColor(Muse.accent),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send), keyboardActions = KeyboardActions(onSend = { submit() }),
                modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp).semantics { contentDescription = tr(R.string.option_free_hint) },
            )
        }
        Box(
            Modifier.size(44.dp).clip(CircleShape).clickable(enabled = canSend, role = Role.Button, onClickLabel = tr(R.string.send)) { submit() }
                .semantics { contentDescription = tr(R.string.send) }
                .padding(4.dp).background(if (canSend) Muse.primary else Muse.fill, CircleShape),
            contentAlignment = Alignment.Center,
        ) { Icon(FamiliarIcons.send, null, tint = if (canSend) Muse.onAccent else Muse.textTertiary, modifier = Modifier.size(20.dp)) }
    }
}

/** 清单卡（§5）：有 title 才显示标题行；每项 标题 type-body + 副标题 type-caption，行间分隔线；send_text 项行尾箭头、点了代发、只能点一项；url 项行尾外链 */
@Composable
private fun ListCard(p: Presentation, vm: ChatViewModel, open: (String) -> Unit) {
    val d = p.data
    val picked = p.selectedIndex
    val pending = p.state?.str("pending") == "true"
    val busy = vm.state.collectAsState().value.turnActive
    d.str("title")?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.cardTitle, modifier = Modifier.padding(bottom = 4.dp)) }
    val items = d.objs("items")
    items.forEachIndexed { i, it2 ->
        if (i > 0) Box(Modifier.fillMaxWidth().height(1.dp).background(Muse.divider))
        val send = it2.str("sendText")
        val url = it2.str("url")?.takeIf { u -> u.startsWith("http://") || u.startsWith("https://") }
        val isSel = picked == i + 1
        val off = send != null && ((picked != null && !isSel) || (picked == null && busy))
        val mod = when {
            url != null -> Modifier.clickable(onClickLabel = tr(R.string.open)) { open(url) }
            send != null -> Modifier.clickable(enabled = !off && picked == null, role = Role.Button) { vm.selectList(p, i, send) }
            else -> Modifier
        }
        Row(Modifier.fillMaxWidth().then(mod).alpha(if (off) 0.4f else 1f).padding(vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(it2.str("title") ?: "", style = MuseType.body)
                it2.str("subtitle")?.takeIf { s -> s.isNotBlank() }?.let { st -> Text(st, style = MuseType.caption, modifier = Modifier.padding(top = 2.dp)) }
            }
            when {
                url != null -> Icon(FamiliarIcons.ext, null, tint = Muse.textTertiary, modifier = Modifier.size(16.dp))
                send != null && isSel && pending -> CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 1.5.dp, color = Muse.accent)
                send != null && isSel -> Icon(FamiliarIcons.check, null, tint = Muse.accent, modifier = Modifier.size(16.dp))
                send != null -> Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.size(16.dp))
            }
        }
    }
}

/** 简报卡（§7）：图标块放 emoji；标题、署名、要点（没有就预览 3 行）、来源；底部全宽“打开简报”，打开时记 presentations.opened */
@Composable
private fun LetterCard(p: Presentation, vm: ChatViewModel, open: (String) -> Unit) {
    val d = p.data
    val openLetter = LocalOpenLetter.current
    CardHead(FamiliarIcons.letter, d.str("emoji"), d.str("title")?.takeIf { it.isNotBlank() } ?: tr(R.string.kind_brief), null, d.str("byline"))
    val points = (d["points"] as? kotlinx.serialization.json.JsonArray).orEmpty().mapNotNull { (it as? kotlinx.serialization.json.JsonPrimitive)?.content?.takeIf { s -> s.isNotBlank() } }
    val table = ChatLogic.letterTable(d)
    if (points.isNotEmpty()) Column(Modifier.padding(top = 10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        points.forEach { x -> Row { Text("•", style = MuseType.body, modifier = Modifier.padding(end = 8.dp)); Text(x, style = MuseType.body) } }
    } else if (table == null) d.str("body_preview")?.takeIf { it.isNotBlank() }?.let { Text(it, style = MuseType.body.copy(color = Muse.textSecondary), maxLines = 5, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 10.dp)) }
    table?.let { (cols, rows) -> LetterTable(cols, rows) }
    val sources = d.objs("sources")
    if (sources.isNotEmpty()) Column(Modifier.padding(top = 10.dp)) {
        Text(tr(R.string.card_sources), style = MuseType.caption)
        sources.forEach { s ->
            val u = s.str("url")?.takeIf { it.startsWith("http") }
            Text(s.str("title")?.takeIf { it.isNotBlank() } ?: u?.let { Uri.parse(it).host?.removePrefix("www.") } ?: "", style = MuseType.caption.copy(color = if (u != null) Muse.accent else Muse.textSecondary),
                modifier = Modifier.padding(top = 2.dp).then(if (u != null) Modifier.clickable { open(u) } else Modifier))
        }
    }
    d.str("artifact_id")?.let { aid -> Pill(tr(R.string.card_letter_open), { vm.letterOpened(p.id); openLetter(aid) }, Modifier.fillMaxWidth().padding(top = 12.dp)) }
}

/** 简报卡里的小表（docs/design/output-format.md）：表头浅底加粗，行间细线；三列以内按宽度均分，多了横向滑动、每列定宽 */
@Composable
private fun LetterTable(cols: List<String>, rows: List<List<String>>) {
    val wide = cols.size > 3
    val cell: @Composable RowScope.(String, Boolean) -> Unit = { x, head ->
        Text(x, style = MuseType.caption.copy(color = Muse.text, fontWeight = if (head) FontWeight.SemiBold else FontWeight.Normal),
            modifier = (if (wide) Modifier.width(120.dp) else Modifier.weight(1f)).padding(horizontal = 8.dp, vertical = 6.dp))
    }
    Column(Modifier.padding(top = 10.dp).fillMaxWidth().then(if (wide) Modifier.horizontalScroll(rememberScrollState()) else Modifier)) {
        Row(Modifier.background(Muse.fill)) { cols.forEach { cell(it, true) } }
        rows.forEach { r ->
            Box(Modifier.then(if (wide) Modifier.width(120.dp * cols.size) else Modifier.fillMaxWidth()).height(1.dp).background(Muse.divider))
            Row { r.forEach { cell(it, false) } }
        }
    }
}

/** 地点卡（§9，自定）：每个地点一行，点了用系统地图按地址打开（geo:）；只有一个地点时底部“在地图中打开” */
@Composable
private fun MapCard(d: kotlinx.serialization.json.JsonObject, open: (String) -> Unit) {
    val places = d.objs("places").filter { it.str("name") != null && it.str("address") != null }
    if (places.isEmpty()) return
    fun geo(pl: kotlinx.serialization.json.JsonObject) = "geo:0,0?q=" + Uri.encode(listOfNotNull(pl.str("name"), pl.str("address")).joinToString(" "))
    CardHead(FamiliarIcons.pin, null, d.str("title")?.takeIf { it.isNotBlank() } ?: if (places.size == 1) places[0].str("name")!! else tr(R.string.card_map_count, places.size), null, null)
    Column(Modifier.padding(top = 4.dp)) {
        places.forEachIndexed { i, pl ->
            if (i > 0) Box(Modifier.fillMaxWidth().height(1.dp).background(Muse.divider))
            Row(Modifier.fillMaxWidth().clickable(onClickLabel = tr(R.string.card_map_open)) { open(geo(pl)) }.padding(vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(pl.str("name")!!, style = MuseType.body)
                    Text(listOfNotNull(pl.str("address"), pl.str("note")?.takeIf { it.isNotBlank() }).joinToString(" · "), style = MuseType.caption, modifier = Modifier.padding(top = 2.dp))
                }
                Icon(FamiliarIcons.ext, null, tint = Muse.textTertiary, modifier = Modifier.size(16.dp))
            }
        }
    }
    if (places.size == 1) Pill(tr(R.string.card_map_open), { open(geo(places[0])) }, Modifier.fillMaxWidth().padding(top = 12.dp))
}

// 审批卡见 ApprovalCards.kt（cards-approval）

/** 聊天里的点子卡（specs/ideas-cards.md C1–C3、I4；ideas-detail D21）：结构同点子行；整宽主按钮，点了变成不可点的“正在做…”；主按钮下是次按钮“查看详情”，点卡片其他区域也进详情 */
@Composable
private fun IdeaChatCard(d: kotlinx.serialization.json.JsonObject, onOpenSession: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val openIdea = LocalOpenIdea.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    val id = d.str("idea_id") ?: return
    val bs = d.str("build_status")
    val sid = d.str("session_id")
    var doing by remember(id, bs, sid) { mutableStateOf(false) } // Core 推来新状态（delta.presentation update）后按新状态出按钮
    val start: () -> Unit = {
        doing = true
        scope.launch {
            runCatching { g.client.request("ideas.execute", jsonOf("idea_id" to id), timeoutMs = 60_000) }
                .onSuccess { r ->
                    // 成功但没给 session_id：没会话可进，改进点子详情看进度，按钮不能永远停在「正在做…」
                    when (val next = IdeaStart.after(r.str("session_id"))) {
                        is IdeaStart.Next.Session -> onOpenSession(next.id)
                        IdeaStart.Next.Detail -> { doing = false; openIdea(id) }
                    }
                }
                .onFailure { e ->
                    doing = false
                    snack.show(tr(when ((e as? dev.yoli.pam.net.RpcException)?.code) {
                        "idea_unavailable" -> R.string.idea_unavailable
                        "not_found" -> R.string.idea_gone
                        else -> R.string.idea_start_failed
                    }))
                }
        }
    }
    // 主按钮文案与状态同点子详情底部（specs/ideas-detail.md D12）；样式按 cards-widgets §3 用全宽浅色胶囊（D21）；卡片是消息快照，以详情为准
    val toChat: () -> Unit = { sid?.let(onOpenSession) }
    val ended = d.str("status") in setOf("dismissed", "expired", "retired")
    val main: Pair<String, () -> Unit>? = when {
        d.bool("show_do_it_button") == false && bs != "in_progress" && bs != "complete" -> null
        bs == "in_progress" -> sid?.let { tr(if (d.bool("waiting_approval") == true) R.string.idea_review else R.string.idea_see_progress) to toChat }
        bs == "complete" -> sid?.let { tr(R.string.idea_see_result) to toChat }
        ended -> null
        bs == "failed" -> tr(R.string.idea_try_again_run) to start
        else -> tr(R.string.do_it) to start
    }
    Column {  // 外壳已有 14dp 内边距，这里不再加，左缘和别的卡对齐（同 web .idea-row padding:0）
        IdeaRow(
            icon = d.str("icon"), title = d.str("title") ?: tr(R.string.idea), summary = d.str("summary"),
            // R6：有主按钮表达进行中时行上不重复“正在做…”；没有 session_id、按钮出不来时保留这一行
            meta = ideaMeta(if (bs == "in_progress" && main != null) null else bs, d.str("source"), d.str("date_label")),
            modifier = Modifier.clip(RoundedCornerShape(12.dp)).clickable(onClickLabel = tr(R.string.idea_view_details)) { openIdea(id) },
        )
        // C3：点了以后变成不可点的“正在做…”（同 web）
        main?.let { (label, run) -> Pill(if (doing) tr(R.string.idea_building) else label, run, Modifier.fillMaxWidth().padding(top = 12.dp), enabled = !doing) }
        // D21：次按钮“查看详情”，同点子详情底部次按钮的 Ghost 样式，和点子页同一个入口（Overlay.Idea）
        Pill(tr(R.string.idea_view_details), { openIdea(id) }, Modifier.fillMaxWidth().padding(top = if (main != null) 8.dp else 12.dp), kind = PillKind.Ghost)
    }
}

/** navigation 卡（proactive-ui PU-30–32）：主动推送里带人去目标详情 / 动态 / 任务运行记录；整行可点，文字居左 */
@Composable
private fun NavCard(d: kotlinx.serialization.json.JsonObject) {
    val open = LocalOpenNav.current
    val target = d.str("target") ?: return
    val title = d.str("title") ?: return
    val mods = LocalModules.current
    if (mods.isOff(when (target) { "goal", "task" -> "goals"; "feed_unit" -> "feed"; else -> "" })) return // 跳转目标的模块关着：不画
    val (icon, kind, id) = when (target) {
        "goal" -> Triple(FamiliarIcons.goal, tr(R.string.pro_nav_goal), d.str("goal_id"))
        "feed_unit" -> Triple(FamiliarIcons.feed, tr(R.string.pro_nav_feed), d.str("unit_id"))
        "task" -> Triple(FamiliarIcons.clock, tr(R.string.pro_nav_task), d.str("job_id"))
        else -> return
    }
    if (id == null) return
    // 外壳同本区域其他卡（§3 / E04）：40×40 图标块 + 标题 + 摘要，不放类型小标签；类型名只进无障碍名（点击说明）
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).clickable(onClickLabel = kind) { open(target, id, d.str("run_id")) },
        verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.weight(1f)) { CardHead(icon, null, title, d.str("summary"), null) }
        Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary, modifier = Modifier.padding(start = 8.dp).size(16.dp))
    }
}

/** 点「做吧」成功后去哪：有会话进会话；没有就进点子详情（按钮随之恢复，不永久「正在做…」） */
internal object IdeaStart {
    sealed interface Next { data class Session(val id: String) : Next; data object Detail : Next }
    fun after(sessionId: String?): Next = sessionId?.takeIf { it.isNotBlank() }?.let { Next.Session(it) } ?: Next.Detail
}
