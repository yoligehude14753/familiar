// 设置 › Bot（collab §3.2）：列表（主 Bot 置顶标「主 Bot」、其他 Bot、已归档）、新建、编辑页（名字 / 它做什么 / 头像 / 标签 / 模型 / 工具 / 归档）；
// 底部「合并显示」开关（本机，抽屉里 Bot 与群聊并成一个区，§0）。主 Bot 不能改名、不能归档。bots 模块关着时设置里没有这一行。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.tr
import kotlinx.coroutines.launch

@Composable
fun BotsScreen(onBack: () -> Unit, onEdit: (String?) -> Unit) {
    val bvm = LocalBots.current ?: return
    val s by bvm.state.collectAsStateWithLifecycle()
    CenteredSettingsShell(tr(R.string.bt_title), onBack) {
        Text(tr(R.string.bt_intro), style = MuseType.caption, modifier = Modifier.padding(start = 4.dp, bottom = 12.dp)) // Figma S1 说明段
        MuseCard(padding = PaddingValues(0.dp)) {
            s.mainBot?.let { b -> BotRow(b, tr(R.string.bt_main_sub), tag = tr(R.string.bt_main)) { onEdit(b.id) }; HorizontalDivider(color = Muse.divider) }
            s.otherBots.forEach { b -> BotRow(b, BotsLogic.botSub(b.label, b.purpose)) { onEdit(b.id) }; HorizontalDivider(color = Muse.divider) }
            Row(
                Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(onClickLabel = tr(R.string.bt_new), role = Role.Button) { onEdit(null) }.padding(horizontal = 16.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(FamiliarIcons.plus, null, Modifier.size(24.dp), tint = Muse.textSecondary); Spacer(Modifier.size(14.dp))
                Text(tr(R.string.bt_new), style = MuseType.body)
            }
        }
        if (s.otherBots.isEmpty()) Text(tr(R.string.bt_empty), style = MuseType.caption, modifier = Modifier.padding(start = 4.dp, top = 8.dp))
        if (s.archivedBots.isNotEmpty()) {
            Text(tr(R.string.bt_archived), style = MuseType.section, modifier = Modifier.padding(start = 4.dp, top = 20.dp, bottom = 8.dp))
            MuseCard(padding = PaddingValues(0.dp)) {
                s.archivedBots.forEachIndexed { i, b -> if (i > 0) HorizontalDivider(color = Muse.divider); BotRow(b, b.label.ifBlank { null }) { onEdit(b.id) } }
            }
        }
    }
}

@Composable
private fun BotRow(b: Bot, sub: String?, tag: String? = null, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(onClickLabel = b.name, role = Role.Button, onClick = onClick).padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BotAvatar(b.avatar, b.name, isMain = b.isMain)
        Spacer(Modifier.size(12.dp))
        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(b.name, style = MuseType.body, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                if (tag != null) Text(tag, style = MuseType.caption.copy(color = Muse.accent), modifier = Modifier.padding(start = 8.dp).clip(CircleShape).background(Muse.fill).padding(horizontal = 8.dp, vertical = 2.dp))
            }
            if (sub != null) Text(sub, style = MuseType.caption, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
    }
}

/** 编辑页：id = null 是新建（名字 + 它做什么，其余建好后再改） */
@Composable
fun BotEditScreen(id: String?, onBack: () -> Unit) {
    val bvm = LocalBots.current ?: return
    val s by bvm.state.collectAsStateWithLifecycle()
    val b = s.bot(id)
    val scope = rememberCoroutineScope()
    val snack = LocalSnack.current
    var name by remember(b?.id) { mutableStateOf(b?.name ?: "") }
    var purpose by remember(b?.id) { mutableStateOf(b?.purpose ?: "") }
    var avatar by remember(b?.id) { mutableStateOf(b?.avatar ?: "") }
    var label by remember(b?.id) { mutableStateOf(b?.label ?: "") }
    var model by remember(b?.id) { mutableStateOf(b?.model ?: "") }
    var tools by remember(b?.id) { mutableStateOf(b?.tools?.joinToString(", ") ?: "") }
    var err by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val isMain = b?.isMain == true
    fun fail(e: Throwable) { err = tr(if ((e as? RpcException)?.code == "name_taken") R.string.bt_name_taken else R.string.bt_failed) }
    fun save() {
        if (busy || name.isBlank()) return
        busy = true; err = null
        scope.launch {
            runCatching {
                if (b == null) bvm.createBot(name, purpose, label)
                else bvm.updateBot(b.id, buildMap {
                    if (!isMain && name.trim() != b.name) put("name", name.trim())
                    if (!isMain && purpose.trim() != b.purpose) put("purpose", purpose.trim())
                    put("avatar", avatar.trim()); put("label", label.trim())
                    put("model", model.trim().ifBlank { null }); put("tools", BotsLogic.parseTools(tools))
                })
            }.onSuccess { onBack() }.onFailure(::fail)
            busy = false
        }
    }
    // Figma S2 / S3：「保存」「创建」在页头右边，名字为空时不可点；重名写在名字下面
    val dirty = b == null || name.trim() != b.name || purpose.trim() != b.purpose || avatar.trim() != b.avatar || label.trim() != b.label ||
        model.trim() != (b.model ?: "") || BotsLogic.parseTools(tools) != b.tools
    CenteredSettingsShell(if (b == null) tr(R.string.bt_new) else tr(R.string.bt_edit_title), onBack, right = {
        Pill(if (b == null) tr(R.string.bt_create) else tr(R.string.gr_save), ::save, Modifier.height(36.dp), kind = PillKind.Primary, compact = true, enabled = !busy && name.isNotBlank() && dirty)
    }) {
        Field(tr(R.string.bt_name), name, { if (it.length <= BotsLogic.NAME_MAX) name = it; err = null }, enabled = !isMain, hint = if (isMain) tr(R.string.bt_main_rename) else null)
        err?.let { Text(it, style = MuseType.caption.copy(color = Muse.destructive), modifier = Modifier.padding(start = 4.dp, top = 4.dp)) }
        Field(tr(R.string.bt_purpose), purpose, { purpose = it }, enabled = !isMain, hint = tr(R.string.bt_purpose_hint), single = false)
        if (b != null) {
            Field(tr(R.string.bt_avatar), if (BotsLogic.isImageAvatar(avatar)) "" else avatar, { if (it.codePointCount(0, it.length) <= 2) avatar = it }, hint = tr(R.string.gr_avatar_hint))
            Box(Modifier.padding(top = 8.dp)) { AvatarPicker(avatar, name, isMain = isMain) { avatar = it } }
            Field(tr(R.string.bt_label), label, { label = it }, hint = tr(R.string.bt_label_hint))
            Field(tr(R.string.bt_model), model, { model = it }, hint = tr(R.string.bt_same_main))
            ToolToggles(BotsLogic.parseTools(tools)) { tools = it.joinToString(", ") } // Figma S2：同主 Bot / 逐个命名空间开关
        } else {
            Field(tr(R.string.bt_label), label, { label = it }, hint = tr(R.string.bt_label_hint))
            Text(tr(R.string.bt_new_later), style = MuseType.caption, modifier = Modifier.padding(start = 4.dp, top = 12.dp)) // Figma S3 按实现改
        }
        Row(Modifier.fillMaxWidth().padding(top = 16.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            if (b != null && !isMain) Pill(if (b.archived) tr(R.string.bt_unarchive) else tr(R.string.bt_archive), {
                busy = true
                scope.launch { runCatching { bvm.archiveBot(b.id, !b.archived) }.onSuccess { onBack() }.onFailure { snack.show(tr(R.string.bt_failed)) }; busy = false }
            }, kind = PillKind.Ghost, enabled = !busy)
        }
    }
}

@Composable
private fun Field(label: String, v: String, onChange: (String) -> Unit, enabled: Boolean = true, hint: String? = null, single: Boolean = true) {
    Column(Modifier.fillMaxWidth().padding(top = 12.dp)) {
        Text(label, style = MuseType.section, modifier = Modifier.padding(start = 4.dp, bottom = 6.dp))
        OutlinedTextField(v, onChange, Modifier.fillMaxWidth(), enabled = enabled, singleLine = single, textStyle = MuseType.body,
            keyboardOptions = KeyboardOptions(imeAction = if (single) ImeAction.Next else ImeAction.Default))
        if (hint != null) Text(hint, style = MuseType.caption, modifier = Modifier.padding(start = 4.dp, top = 4.dp))
    }
}

/** 工具白名单：「同主 Bot（全部工具）」或勾几个命名空间（Figma S2）；空 = 同主 Bot */
@Composable
private fun ToolToggles(sel: List<String>, onChange: (List<String>) -> Unit) {
    Column(Modifier.fillMaxWidth().padding(top = 12.dp)) {
        Text(tr(R.string.bt_tools), style = MuseType.section, modifier = Modifier.padding(start = 4.dp, bottom = 6.dp))
        MuseCard(padding = PaddingValues(0.dp)) {
            val all = listOf("" to tr(R.string.bt_tools_all)) + BotsLogic.TOOL_SPACES.map { it to tr(BotsLogic.toolLabel(it)) } +
                sel.filter { it !in BotsLogic.TOOL_SPACES }.mapIndexed { index, key -> key to tr(R.string.bt_other_tool_fmt, index + 1) }
            all.forEachIndexed { i, (ns, label) ->
                if (i > 0) HorizontalDivider(color = Muse.divider)
                val on = if (ns.isEmpty()) sel.isEmpty() else ns in sel
                Row(Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(role = Role.Checkbox) { onChange(BotsLogic.toggleTool(sel, ns)) }.padding(horizontal = 16.dp),
                    verticalAlignment = Alignment.CenterVertically) {
                    Text(label, style = MuseType.body, modifier = Modifier.weight(1f))
                    if (on) Icon(FamiliarIcons.check, null, Modifier.size(20.dp), tint = Muse.accent)
                }
            }
        }
    }
}


/** 开发者选项 › 功能模块里「多 Bot」「群聊」下面的一行：抽屉里把 Bot 和群聊并成一个「Bot 与群聊」区（只是客户端入口合并，collab §0）；两个模块都开着才显示 */
@Composable
fun BotsMergeRow() {
    val bvm = LocalBots.current ?: return
    val mods = LocalModules.current
    if (!mods.isOn("bots") || !mods.isOn("groups")) return
    val s by bvm.state.collectAsStateWithLifecycle()
    Spacer(Modifier.size(16.dp))
    MuseCard(padding = PaddingValues(0.dp)) {
        // 整行是一个开关（role = Switch，读屏读标题 + 开关状态，只停一次）；行里的 Switch 不再单独响应
        Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).toggleable(value = s.merged, role = Role.Switch) { bvm.setMerged(it) }.padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Column(Modifier.weight(1f)) {
                Text(tr(R.string.bt_merge), style = MuseType.body)
                Text(tr(R.string.bt_merge_desc), style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 2.dp))
            }
            Switch(s.merged, null, colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, checkedThumbColor = Muse.surface, uncheckedTrackColor = Muse.fill,
                uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
        }
    }
}
