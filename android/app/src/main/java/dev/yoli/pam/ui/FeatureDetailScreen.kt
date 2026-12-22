// 设置 › 管理 › 某个功能 ›（SettingsPage("feature:<模块>")，同 web #/admin?p=feature&id=<模块>，pages/FeatureDetail.tsx）：
// 这个功能的总开关、「在主栏显示」、子功能开关、它的设置去处，以及只属于它的细项（Bot 的合并显示、语音输入的识别方式和识别模型）。
// 管理页只放开关和放主栏，细项都在这里（用户 11-12 设置 IA 第 3 步）。开实验项（含实验子功能）先确认，关掉直接关。
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.tr

/** 详情页的数据（同 web lib/featureDetail.ts），单测 FeatureDetailTest */
object FeatureDetail {
    /** 功能 -> 能放主栏的页；记忆、产物是基础功能，按自己的页算 */
    fun tabOf(id: String): Tab? = when (id) {
        "memory" -> Tab.Memory; "artifacts" -> Tab.Artifacts
        else -> Tab.entries.firstOrNull { it.module == id }
    }

    /** 「在主栏显示」下面那行：不放主栏时从哪进（抽屉和底栏只画主栏）；移出主栏的功能在设置首页出现一行（Core settings.rows 的 own_page）。同 web pages/FeatureDetail.tsx offBarHint */
    fun offBarHint(t: Tab): String = when (t) {
        Tab.Inspiration -> tr(R.string.fd_pin_note_insp)
        Tab.Browser -> tr(R.string.fd_pin_note_browser)
        Tab.Memory, Tab.Skills, Tab.Feed, Tab.Goals, Tab.Artifacts, Tab.Workflows -> tr(R.string.fd_pin_note_settings_fmt, t.label)
        else -> tr(R.string.fd_pin_note_sync)
    }

    /** 功能 -> 它的设置去处（文字, 设置 key）；key 走 MainScaffold settingsOverlay。语音输入的识别方式、识别模型直接画在本页，不在这张表 */
    fun links(id: String): List<Pair<Int, String>> = when (id) {
        "feed" -> listOf(R.string.fd_l_output to "appearance")
        "inspiration" -> listOf(R.string.insp_vis_title to "inspiration-visibility")
        "skills" -> listOf(R.string.sk_title to "skills")
        "proactive" -> listOf(R.string.pro_title to "proactive", R.string.row_notifications to "notifications")
        "ingest" -> listOf(R.string.ds_title to "data-sources")
        "model_sources" -> listOf(R.string.row_model to "model")
        "compute_share" -> listOf(R.string.shr_title to "share")
        "connectors" -> listOf(R.string.row_connectors to "connectors")
        "permissions" -> listOf(R.string.row_permissions to "permissions")
        "data_controls" -> listOf(R.string.row_data_controls_backup to "data-controls")
        "bots" -> listOf(R.string.row_bots to "bots")
        "app_lock" -> listOf(R.string.row_app_lock to "app-lock")
        "soul" -> listOf(R.string.nm_settings to "naming")
        else -> emptyList()
    }
}

@Composable
fun FeatureDetailPage(id: String, onOpen: (String) -> Unit) {
    val sw = rememberModuleSwitcher()
    val mods = LocalModules.current
    val snack = LocalSnack.current
    val m = mods.table[id]
    var ask by remember { mutableStateOf<ModuleInfo?>(null) }
    if (m == null) { Text(tr(R.string.nm_loading), style = MuseType.caption.copy(color = Muse.textSecondary)); return }
    val flip = { k: ModuleInfo, v: Boolean -> if (v && k.group == ModuleGroups.EXPERIMENT && k.id !in ModuleGroups.PLAIN_CHILD) ask = k else sw.flip(k.id, v) }
    val tab = FeatureDetail.tabOf(id)
    val saved = TabOrder.state.collectAsStateWithLifecycle().value
    val isOn = { t: Tab -> t.module?.let(mods::isOff) != true }
    val mb = TabOrder.bar(saved, isOn)
    val allKids = ModuleGroups.childrenOf(id).mapNotNull { mods.table[it] }.filter { !it.core }
    val kids = allKids.filter { it.id !in ModuleGroups.PLAIN_CHILD }
    val plain = if (m.enabled) allKids.filter { it.id in ModuleGroups.PLAIN_CHILD } else emptyList() // 只有行名的子开关：所属功能关着时不出现
    val links = FeatureDetail.links(id)
    MuseCard(padding = PaddingValues(0.dp)) {
        DetailRow(tr(R.string.fd_on), when { m.core -> tr(R.string.fd_core); m.group == ModuleGroups.EXPERIMENT -> tr(R.string.mg_ask_note); else -> null }) {
            if (!m.core) FamiliarSwitch(m.enabled, m.name, sw.busy != id && !(id in ModuleGroups.NO_SWITCH && m.enabled)) { v -> flip(m, v) }
        }
        if (tab != null && tab != Tab.Chat) {
            HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val hint = when {
                !m.enabled -> tr(R.string.fd_off)
                tab !in mb.bar -> FeatureDetail.offBarHint(tab)
                else -> null
            }
            DetailRow(tr(R.string.fd_pin), hint, dim = !m.enabled) {
                FamiliarSwitch(tab in mb.bar, tr(R.string.admin_bar_show_fmt, tab.label), m.enabled) { v ->
                    val next = TabOrder.toggle(mb.pinned, isOn, tab, v)
                    if (next == null) snack.show(tr(R.string.admin_bar_full_fmt, TabOrder.MAX)) else TabOrder.save(next)
                }
            }
        }
    }
    if (kids.isNotEmpty()) {
        Head(tr(R.string.fd_children))
        MuseCard(padding = PaddingValues(0.dp)) {
            kids.forEachIndexed { i, c ->
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                DetailRow(c.name, if (m.enabled) c.summary else tr(R.string.fd_parent_off_fmt, m.name), dim = !m.enabled) {
                    FamiliarSwitch(c.enabled, c.name, m.enabled && sw.busy != c.id) { v -> flip(c, v) }
                }
            }
        }
    }
    if (id == "bots") BotsMergeRow() // 多 Bot / 群聊的「合并显示」（本机偏好，collab §3.7）
    if (id == dev.yoli.pam.voice.VoiceInput.MODULE) {
        VoiceRecognitionModeCard(Modifier.padding(top = 16.dp)) // 识别方式：自动 / 只用这台手机 / 只用服务器（voice-server 包 VoiceRecognitionMode.kt，每台设备各自设）
        VoiceModelRow() // 语音输入自带识别模型：已下的大小、删除（voice/AsrModel）
    }
    if (links.isNotEmpty() || plain.isNotEmpty()) {
        Head(tr(R.string.settings))
        MuseCard(padding = PaddingValues(0.dp)) {
            links.forEachIndexed { i, (label, key) ->
                if (i > 0) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                Row(Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(role = Role.Button) { onOpen(key) }.padding(start = 16.dp, end = 8.dp),
                    verticalAlignment = Alignment.CenterVertically) {
                    Text(tr(label), style = MuseType.body, modifier = Modifier.weight(1f))
                    Icon(FamiliarIcons.chev, null, tint = Muse.textTertiary)
                }
            }
            plain.forEachIndexed { i, c ->
                if (i > 0 || links.isNotEmpty()) HorizontalDivider(color = Muse.divider, thickness = 1.dp)
                DetailRow(c.name, null) { FamiliarSwitch(c.enabled, c.name, sw.busy != c.id) { v -> flip(c, v) } }
            }
        }
    }
    val a = ask ?: return
    ExperimentAskDialog(a, onYes = { ask = null; sw.flip(a.id, true) }, onNo = { ask = null })
}

@Composable
private fun Head(text: String) {
    Spacer(Modifier.padding(top = 8.dp))
    Text(text, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 4.dp, top = 12.dp, bottom = 6.dp))
}

@Composable
private fun DetailRow(title: String, desc: String?, dim: Boolean = false, trailing: @Composable () -> Unit) {
    Row(Modifier.fillMaxWidth().heightIn(min = 60.dp).padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Column(Modifier.weight(1f)) {
            Text(title, style = MuseType.body.copy(color = if (dim) Muse.textTertiary else Muse.text))
            if (!desc.isNullOrBlank()) Text(desc, style = MuseType.caption.copy(color = if (dim) Muse.textTertiary else Muse.textSecondary), modifier = Modifier.padding(top = 2.dp))
        }
        trailing()
    }
}
