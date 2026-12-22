// 群聊界面（collab §3.6、§3.7）：新建群聊屏（「发给：」收件人 chip、新建 Bot 行、群名、第一条消息、三种失败）、群信息面板、
// 以及聊天页按 kind=group 打开时用的小件：标题行、作者行、多人输入中、用量提示、@ 成员菜单。
// 建群顺序：groups.create 成功 → 进群 → 发第一条（chat.stream）；失败时草稿和成员留在本页，第一条不发。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.tr
import kotlinx.coroutines.launch

/** 新建群聊。onCreated(群, 第一条消息)：调用方进群并发出第一条 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun NewGroupScreen(onBack: () -> Unit, onCreated: (BotGroup, String) -> Unit) {
    val bvm = LocalBots.current ?: return
    val s by bvm.state.collectAsStateWithLifecycle()
    val lang = tr(R.string.lang_code).ifBlank { "zh" }
    val scope = rememberCoroutineScope()
    // 草稿和成员留在本页（失败时不清），转屏也在
    var picked by remember { mutableStateOf(listOf<Recipient>()) }
    var input by rememberSaveable { mutableStateOf("") }
    var name by rememberSaveable { mutableStateOf("") }
    var text by rememberSaveable { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var err by remember { mutableStateOf<BotsLogic.CreateError?>(null) }
    var usage by remember { mutableStateOf(!bvm.usageNoticeSeen()) } // 第一次显示，× 关掉后这台设备不再出现（Figma N3）
    val all = s.bots + s.archivedBots
    val options = if (input.isBlank()) emptyList() else BotsLogic.recipientOptions(all, picked, input)
    val archived = BotsLogic.archivedPicked(all, picked)
    val can = picked.isNotEmpty() && archived.isEmpty() && !busy
    fun add(o: RecipientOption) {
        picked = when (o) {
            is RecipientOption.Existing -> if (picked.any { it.botId == o.bot.id }) picked else picked + Recipient(o.bot.name, o.bot.id)
            is RecipientOption.Create -> BotsLogic.pick(all, picked, o.name)
        }
        input = ""; err = null
    }
    fun create() {
        if (!can) return
        busy = true; err = null
        scope.launch {
            runCatching { bvm.createGroup(name, picked) }
                .onSuccess { gr -> if (gr != null) onCreated(gr, text.trim()) else err = BotsLogic.CreateError.Unsure }
                .onFailure { e -> err = BotsLogic.createError((e as? RpcException)?.code).also { if (it == BotsLogic.CreateError.Archived) bvm.refresh() } }
            busy = false
        }
    }
    Column(Modifier.fillMaxSize().background(Muse.bg).navigationBarsPadding().imePadding()) {
        SubHead(tr(R.string.gr_new_title), onBack) { Pill(tr(R.string.gr_create), ::create, Modifier.height(36.dp), kind = PillKind.Primary, compact = true, enabled = can) } // Figma N1：顶栏「建群」，少于 1 个 Bot 不可点
        Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)) {
            // 「发给：」+ chip + 输入
            FlowRow(
                Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(Muse.fill).padding(horizontal = 12.dp, vertical = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(tr(R.string.gr_to), style = MuseType.body.copy(color = Muse.textSecondary), modifier = Modifier.align(Alignment.CenterVertically).padding(end = 2.dp))
                picked.forEach { r ->
                    Row(Modifier.widthIn(max = 240.dp).clip(CircleShape).background(Muse.surface).border(1.dp, Muse.divider, CircleShape).padding(start = 10.dp, end = 4.dp, top = 2.dp, bottom = 2.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        // 名字可缩、带省略号，后面的标签和 28dp 关闭按钮始终留得下
                        Text(r.name, style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                        if (r.botId == null) Text(tr(R.string.gr_new_tag), style = MuseType.caption.copy(color = Muse.accent), modifier = Modifier.padding(start = 4.dp)) // 新建的 Bot（Figma N3）
                        if (archived.any { it.id == r.botId }) Text(tr(R.string.gr_archived_tag), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 4.dp))
                        Box(Modifier.size(28.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.gr_remove_chip_fmt, r.name)) { picked = picked - r; err = null }
                            .semantics { contentDescription = tr(R.string.gr_remove_chip_fmt, r.name) }, contentAlignment = Alignment.Center) {
                            Icon(FamiliarIcons.close, null, Modifier.size(14.dp), tint = Muse.textSecondary)
                        }
                    }
                }
                Box(Modifier.weight(1f).widthIn(min = 120.dp).align(Alignment.CenterVertically).padding(vertical = 6.dp)) { // 和「发给：」、chip 同一行，放不下才换行（Figma N1）
                    if (input.isEmpty() && picked.isEmpty()) Text(tr(R.string.gr_to_hint), style = MuseType.body, color = Muse.textTertiary)
                    // 框里垫一个零宽占位：输入为空时按退格（硬键盘、软键盘都一样）会删掉它，据此删最后一个 chip
                    val raw = BotsLogic.CHIP_SENTINEL + input
                    BasicTextField(TextFieldValue(raw, TextRange(raw.length)), { v ->
                        val (next, rest) = BotsLogic.recipientInput(v.text, picked)
                        if (rest.size != picked.size) { picked = rest; err = null }
                        if (next.length <= BotsLogic.NAME_MAX) input = next
                    }, singleLine = true, textStyle = MuseType.body.copy(color = Muse.text),
                        cursorBrush = SolidColor(Muse.accent),
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                        keyboardActions = KeyboardActions(onDone = { picked = BotsLogic.pick(all, picked, input); input = ""; err = null }),
                        modifier = Modifier.fillMaxWidth().semantics { contentDescription = tr(R.string.gr_to) })
                }
            }
            // 下拉：已有 Bot；最后一行新建
            if (options.isNotEmpty()) MuseCard(Modifier.padding(top = 6.dp), padding = PaddingValues(vertical = 4.dp), elevated = true) {
                options.forEach { o ->
                    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(role = Role.Button) { add(o) }.padding(horizontal = 14.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        when (o) {
                            is RecipientOption.Existing -> {
                                BotAvatar(o.bot.avatar, o.bot.name, 28, o.bot.isMain); Spacer(Modifier.size(10.dp))
                                Text(o.bot.name, style = MuseType.body, modifier = Modifier.weight(1f))
                                if (o.bot.isMain) Text(tr(R.string.bt_main), style = MuseType.caption)
                                else if (o.bot.archived) Text(tr(R.string.gr_archived_tag), style = MuseType.caption)
                            }
                            is RecipientOption.Create -> {
                                Icon(FamiliarIcons.plus, null, Modifier.size(20.dp), tint = Muse.accent); Spacer(Modifier.size(10.dp))
                                Text(tr(R.string.gr_create_bot_fmt, o.name), style = MuseType.body.copy(color = Muse.accent))
                            }
                        }
                    }
                }
            }
            OutlinedTextField(name, { if (it.length <= 60) name = it }, Modifier.fillMaxWidth().padding(top = 12.dp), singleLine = true, textStyle = MuseType.body,
                placeholder = { Text(BotsLogic.displayName("", picked.map { it.name }, lang).ifBlank { tr(R.string.gr_name) }, style = MuseType.body, color = Muse.textTertiary) },
                label = { Text(tr(R.string.gr_name), style = MuseType.caption) })
            // 选中了已归档的 Bot（或 Core 回 bot_archived）：一行说明 +「恢复」，没恢复时「建群」不可点
            archived.forEach { b ->
                Row(Modifier.fillMaxWidth().padding(top = 12.dp).clip(RoundedCornerShape(16.dp)).background(Muse.fill).padding(horizontal = 14.dp, vertical = 10.dp)
                    .semantics { liveRegion = LiveRegionMode.Polite }, verticalAlignment = Alignment.CenterVertically) {
                    Text(tr(R.string.gr_archived_fmt, b.name), style = MuseType.body, modifier = Modifier.weight(1f))
                    Pill(tr(R.string.gr_restore), { scope.launch { runCatching { bvm.archiveBot(b.id, false) }; if (err == BotsLogic.CreateError.Archived) err = null } }, compact = true)
                }
            }
            if (picked.isNotEmpty() && usage) UsageNotice({ bvm.dismissUsageNotice(); usage = false }, Modifier.padding(top = 12.dp))
        }
        // 建群失败：输入框上方一张警告条（Figma E1–E3），文案照 §3.6；前两种带「重试」
        err?.takeIf { it != BotsLogic.CreateError.Archived || archived.isEmpty() }?.let { e ->
            Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp).padding(top = 8.dp).clip(RoundedCornerShape(16.dp)).background(Muse.warnFill)
                .padding(horizontal = 14.dp, vertical = 12.dp).semantics { liveRegion = LiveRegionMode.Polite }, verticalAlignment = Alignment.Top) {
                Icon(FamiliarIcons.warn, null, Modifier.size(20.dp), tint = Muse.destructive); Spacer(Modifier.size(10.dp))
                Column(Modifier.weight(1f)) {
                    Text(tr(when (e) { BotsLogic.CreateError.Failed, BotsLogic.CreateError.Archived -> R.string.gr_err_failed; BotsLogic.CreateError.Rollback -> R.string.gr_err_rollback; BotsLogic.CreateError.Unsure -> R.string.gr_err_unsure }),
                        style = MuseType.body)
                    if (e != BotsLogic.CreateError.Unsure) Pill(tr(R.string.gr_retry), ::create, Modifier.padding(top = 8.dp).height(36.dp), compact = true, enabled = can)
                }
            }
        }
        // 第一条消息：占位「发给群」；建群成功后才发
        Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 8.dp).clip(RoundedCornerShape(28.dp)).background(Muse.agentBubble).padding(horizontal = 14.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.weight(1f).padding(vertical = 8.dp)) {
                if (text.isEmpty()) Text(tr(R.string.gr_placeholder), style = MuseType.body, color = Muse.textTertiary)
                BasicTextField(text, { text = it }, textStyle = MuseType.body.copy(color = Muse.text), cursorBrush = SolidColor(Muse.accent), maxLines = 6,
                    modifier = Modifier.fillMaxWidth().semantics { contentDescription = tr(R.string.gr_placeholder) })
            }
            Box(Modifier.size(40.dp).clip(CircleShape).background(if (can) Muse.accent else Muse.textTertiary.copy(alpha = 0.5f))
                .clickable(enabled = can, onClickLabel = tr(R.string.gr_create), onClick = ::create).semantics { contentDescription = tr(R.string.gr_create) },
                contentAlignment = Alignment.Center) { Icon(FamiliarIcons.send, null, Modifier.size(20.dp), tint = Muse.onAccent) }
        }
    }
}

/** 群信息面板（聊天页右上进）：群名、头像、成员（移除）、添加成员、归档。移除到 0 个时提示「群里至少要有一个 Bot」，不生效 */
@Composable
fun GroupInfoScreen(groupId: String, onBack: () -> Unit, onRenamed: (BotGroup) -> Unit = {}) {
    val bvm = LocalBots.current ?: return
    val s by bvm.state.collectAsStateWithLifecycle()
    val gr = s.groups.firstOrNull { it.id == groupId } ?: return CenteredSettingsShell(tr(R.string.gr_info), onBack) { Placeholder(tr(R.string.err_not_found)) }
    val scope = rememberCoroutineScope()
    val snack = LocalSnack.current
    var name by remember(gr.id) { mutableStateOf(gr.name) }
    var avatar by remember(gr.id) { mutableStateOf(gr.avatar) }
    var adding by remember { mutableStateOf(false) }
    var hint by remember { mutableStateOf<String?>(null) }
    fun run(method: String, extra: Map<String, Any?>, after: (BotGroup) -> Unit = {}) {
        hint = null
        scope.launch {
            runCatching { bvm.groupCall(method, gr.id, extra) }
                .onSuccess { it?.let(after) }
                .onFailure { e -> if ((e as? RpcException)?.code == "group_needs_bot") hint = tr(R.string.gr_needs_bot) else snack.show(tr(R.string.gr_failed)) }
        }
    }
    CenteredSettingsShell(tr(R.string.gr_info), onBack) {
        Box(Modifier.padding(top = 8.dp, bottom = 16.dp)) { AvatarPicker(avatar, gr.displayName, big = true) { url -> avatar = url; run("groups.update", mapOf("avatar" to url), onRenamed) } }
        Text(tr(R.string.gr_info_name), style = MuseType.section, modifier = Modifier.padding(start = 4.dp, bottom = 6.dp))
        OutlinedTextField(name, { if (it.length <= 60) name = it }, Modifier.fillMaxWidth(), singleLine = true, textStyle = MuseType.body,
            placeholder = { Text(BotsLogic.displayName("", gr.members.map { it.name }, tr(R.string.lang_code)), style = MuseType.body, color = Muse.textTertiary) },
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { if (name.trim() != gr.name) run("groups.update", mapOf("name" to name.trim()), onRenamed) }))
        Text(tr(R.string.gr_name_empty_hint), style = MuseType.caption, modifier = Modifier.padding(start = 4.dp, top = 4.dp)) // Figma I1 按实现改
        if (name.trim() != gr.name) Pill(tr(R.string.gr_save), { run("groups.update", mapOf("name" to name.trim()), onRenamed) },
            Modifier.padding(top = 10.dp).height(36.dp), kind = PillKind.Primary, compact = true)
        Text(tr(R.string.gr_members), style = MuseType.section, modifier = Modifier.padding(start = 4.dp, top = 20.dp, bottom = 6.dp))
        MuseCard(padding = PaddingValues(0.dp)) {
            Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(tr(R.string.gr_you), style = MuseType.body)
            }
            gr.members.forEach { m ->
                HorizontalDivider(color = Muse.divider)
                Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).padding(start = 16.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    BotAvatar(m.avatar, m.name, 28, m.isMain); Spacer(Modifier.size(10.dp))
                    Column(Modifier.weight(1f)) {
                        Text(m.name, style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        if (m.label.isNotBlank()) Text(m.label, style = MuseType.caption, maxLines = 1) // Figma I1：名字下标签
                    }
                    androidx.compose.material3.TextButton({
                        if (gr.members.size <= 1) hint = tr(R.string.gr_needs_bot)
                        else run("groups.remove_members", mapOf("bot_ids" to listOf(m.botId)))
                    }, modifier = Modifier.semantics { contentDescription = tr(R.string.gr_remove_fmt, m.name) }) { Text(tr(R.string.gr_remove), style = MuseType.body, color = Muse.destructive) }
                }
            }
            HorizontalDivider(color = Muse.divider)
            Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(role = Role.Button) { adding = !adding }.padding(horizontal = 16.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(FamiliarIcons.plus, null, Modifier.size(20.dp), tint = Muse.accent); Spacer(Modifier.size(10.dp))
                Text(tr(R.string.gr_add_members), style = MuseType.body.copy(color = Muse.accent))
            }
            if (adding) {
                val ids = gr.members.map { it.botId }.toSet()
                val rest = s.bots.filter { !it.archived && it.id !in ids }
                if (rest.isEmpty()) Text(tr(R.string.gr_no_more_bots), style = MuseType.caption, modifier = Modifier.padding(start = 46.dp, bottom = 12.dp))
                rest.forEach { b ->
                    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(role = Role.Button) { run("groups.add_members", mapOf("bot_ids" to listOf(b.id))) }.padding(start = 46.dp, end = 16.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        BotAvatar(b.avatar, b.name, 24, b.isMain); Spacer(Modifier.size(10.dp)); Text(b.name, style = MuseType.body)
                    }
                }
            }
        }
        hint?.let { // Figma I2：警告条
            Row(Modifier.fillMaxWidth().padding(top = 12.dp).clip(RoundedCornerShape(14.dp)).background(Muse.warnFill).padding(horizontal = 14.dp, vertical = 12.dp)
                .semantics { liveRegion = LiveRegionMode.Polite }, verticalAlignment = Alignment.CenterVertically) {
                Icon(FamiliarIcons.warn, null, Modifier.size(20.dp), tint = Muse.destructive); Spacer(Modifier.size(10.dp))
                Text(it, style = MuseType.body)
            }
        }
        HorizontalDivider(color = Muse.divider, modifier = Modifier.padding(top = 20.dp))
        Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clip(RoundedCornerShape(12.dp)).clickable(role = Role.Button) {
            run(if (gr.archived) "groups.unarchive" else "groups.archive", emptyMap()) { if (it.archived) onBack(); onRenamed(it) }
        }.padding(horizontal = 4.dp), verticalAlignment = Alignment.CenterVertically) { // Figma I1：分隔线下一行「归档群聊」
            Icon(FamiliarIcons.archive, null, Modifier.size(22.dp), tint = Muse.text); Spacer(Modifier.size(12.dp))
            Text(tr(if (gr.archived) R.string.gr_unarchive else R.string.gr_archive), style = MuseType.body)
        }
    }
}

/** 聊天页里群的标题行：‹ 回主要聊天 + 群头像 + 群名，右边「群信息」 */
@Composable
fun GroupTitleRow(title: String, avatar: String, onBack: () -> Unit, onInfo: () -> Unit, members: Int = 0, list: List<GroupMember> = emptyList()) {
    Row(Modifier.fillMaxWidth().padding(start = 4.dp, end = 4.dp, top = 2.dp, bottom = 2.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.sc_back_main), onClick = onBack), contentAlignment = Alignment.Center) {
            Icon(FamiliarIcons.back, tr(R.string.sc_back_main), tint = Muse.text)
        }
        // 没设群头像：成员头像叠放（Figma G1）
        if (avatar.isBlank() && list.size > 1) Box(Modifier.size(width = (24 + 14 * (minOf(list.size, 3) - 1)).dp, height = 24.dp)) {
            list.take(3).forEachIndexed { i, m -> Box(Modifier.padding(start = (14 * i).dp).clip(CircleShape).border(1.5.dp, Muse.bg, CircleShape)) { BotAvatar(m.avatar, m.name, 24, m.isMain) } }
        } else BotAvatar(avatar, title, 28)
        Spacer(Modifier.size(8.dp))
        Column(Modifier.weight(1f)) {
            Text(title, style = MuseType.cardTitle, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.semantics { heading() })
            if (members > 0) Text(tr(R.string.gr_member_count_fmt, members), style = MuseType.caption) // Figma G1：群名下「3 个 Bot」
        }
        Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.gr_info), onClick = onInfo).semantics { contentDescription = tr(R.string.gr_info) },
            contentAlignment = Alignment.Center) { Icon(FamiliarIcons.info, null, tint = Muse.text) }
    }
}

/** 作者行（Grok sand-group-author）：Bot 头像 + 名字，在这个 Bot 连续几条的第一条上方 */
@Composable
fun AuthorRow(m: GroupMember?, bot: Bot?, botId: String?) {
    val main = m?.isMain ?: bot?.isMain ?: (botId == null || botId == BotsLogic.MAIN_BOT_ID)
    val n = m?.name ?: bot?.name ?: if (main) assistantName() else botId.orEmpty()
    Row(Modifier.padding(top = 12.dp, bottom = 2.dp), verticalAlignment = Alignment.CenterVertically) {
        BotAvatar(m?.avatar ?: bot?.avatar.orEmpty(), n, 20, main); Spacer(Modifier.size(6.dp))
        Text(n, style = MuseType.caption.copy(color = Muse.textSecondary))
    }
}

/** 多人输入中：每个正在处理的 Bot 一行「X 正在输入…」 */
@Composable
fun GroupTyping(members: List<GroupMember>) {
    // Figma G1（照 Grok typing dots + 作者）：每个在写的 Bot 一行：头像、三点气泡、「X 正在输入…」
    Column(Modifier.padding(top = 10.dp).semantics { liveRegion = LiveRegionMode.Polite }, verticalArrangement = Arrangement.spacedBy(6.dp)) {
        members.forEach { m ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                BotAvatar(m.avatar, m.name, 20, m.isMain); Spacer(Modifier.size(6.dp))
                Box(Modifier.clip(RoundedCornerShape(12.dp)).background(Muse.agentBubble).padding(horizontal = 9.dp, vertical = 7.dp)) { TypingDots(5.dp) }
                Spacer(Modifier.size(8.dp))
                Text(tr(R.string.gr_typing_fmt, m.name), style = MuseType.caption.copy(color = Muse.textSecondary))
            }
        }
    }
}

/** 用量提示；onDismiss = null 时不给关闭钮（新建群聊屏里只是告知） */
@Composable
fun UsageNotice(onDismiss: (() -> Unit)?, modifier: Modifier = Modifier) {
    Row(modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(Muse.fill).padding(start = 14.dp, end = 4.dp, top = 6.dp, bottom = 6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Text(tr(R.string.gr_usage), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.weight(1f).padding(vertical = 4.dp))
        if (onDismiss != null) Box(Modifier.size(36.dp).clip(CircleShape).clickable(onClickLabel = tr(R.string.gr_usage_dismiss), onClick = onDismiss)
            .semantics { contentDescription = tr(R.string.gr_usage_dismiss) }, contentAlignment = Alignment.Center) {
            Icon(FamiliarIcons.close, null, Modifier.size(16.dp), tint = Muse.textSecondary)
        }
    }
}

/** @ 成员菜单（输入框上方，同斜杠菜单样式） */
@Composable
fun MentionMenu(items: List<GroupMember>, onPick: (GroupMember) -> Unit) {
    Column(Modifier.fillMaxWidth().padding(bottom = 6.dp).clip(RoundedCornerShape(18.dp)).background(Muse.elevated)
        .semantics { contentDescription = tr(R.string.gr_mention_menu, items.size) }.padding(vertical = 4.dp)) {
        items.forEach { m ->
            Row(Modifier.fillMaxWidth().clickable(onClickLabel = m.name) { onPick(m) }.padding(horizontal = 16.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                BotAvatar(m.avatar, m.name, 24, m.isMain); Spacer(Modifier.size(10.dp))
                Text(m.name, style = MuseType.body)
                if (m.label.isNotBlank()) Text(m.label, style = MuseType.caption, modifier = Modifier.padding(start = 8.dp))
            }
        }
    }
}
