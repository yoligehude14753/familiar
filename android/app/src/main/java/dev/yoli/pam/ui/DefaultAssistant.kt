// 「设为默认助手」照 Muse（muse-android.md §5）：设置行点了先看是否已是默认——不是就用 RoleManager 申请系统弹窗，返回后仍不是再依次跳系统设置；
// 已是默认才进子页「默认助手」：一行「设为默认助手」（跳系统设置，用来改回或更换）+ 一行开关「旁聊中的对话」（默认关，浮层据此发到新旁聊）。
// 设置行由 Core settings.rows 第二组提供（应用锁之后；绑 default_assistant 模块，模块开着才显示）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.app.role.RoleManager
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.layout.Column

object DefaultAssistant {
    private const val PREFS = "pam_plain"
    private const val KEY_SIDE = "default_assistant_conversations_in_side_chat" // 同 Muse internalPrefs 键名语义，本机存，默认关

    private fun roles(c: Context): RoleManager? = c.getSystemService(RoleManager::class.java)

    fun held(c: Context): Boolean = runCatching { roles(c)?.isRoleHeld(RoleManager.ROLE_ASSISTANT) == true }.getOrDefault(false)

    /** 系统角色申请弹窗；系统不支持这个角色（厂商关了数字助理）时返回 null，直接走系统设置 */
    fun requestIntent(c: Context): Intent? = runCatching {
        roles(c)?.takeIf { it.isRoleAvailable(RoleManager.ROLE_ASSISTANT) }?.createRequestRoleIntent(RoleManager.ROLE_ASSISTANT)
    }.getOrNull()

    /** 依次试「助手和语音输入」→ 默认应用 → 系统设置首页；都打不开返回 false */
    fun openSystemSettings(c: Context): Boolean {
        val actions = listOf(Settings.ACTION_VOICE_INPUT_SETTINGS, Settings.ACTION_MANAGE_DEFAULT_APPS_SETTINGS, Settings.ACTION_SETTINGS)
        for (a in actions) {
            val i = Intent(a).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            if (i.resolveActivity(c.packageManager) == null) continue
            try { c.startActivity(i); return true } catch (_: ActivityNotFoundException) {} catch (_: SecurityException) {}
        }
        return false
    }

    /** 「旁聊中的对话」：开着时浮层发出的对话进一条新旁聊，关着时进主要聊天 */
    fun sideChat(c: Context): Boolean = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY_SIDE, false)
    fun setSideChat(c: Context, on: Boolean) = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(KEY_SIDE, on).apply()
}

/** 设置行的点击：已是默认 → onHeld（进子页）；不是 → 系统角色弹窗，返回后仍不是（或弹不出）→ 跳系统设置，全打不开给 Snackbar。
 *  官方版（SystemGrantPolicy）取消系统弹窗后留在原页，不再自动跳系统设置 */
@Composable
fun rememberDefaultAssistantOpener(onHeld: () -> Unit): () -> Unit {
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val held by rememberUpdatedState(onHeld)
    fun fallback() { if (!DefaultAssistant.openSystemSettings(ctx)) snack.show(tr(R.string.da_open_failed), long = true) }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        // 成为默认后行文字由设置页 ON_RESUME 重读；节点命令目前不依赖默认助手，不重报（DA-24）
        if (dev.yoli.pam.SystemGrantPolicy.appMayChangeSystemGrants && !DefaultAssistant.held(ctx)) fallback()
    }
    return remember(ctx) {
        {
            if (DefaultAssistant.held(ctx)) held()
            else {
                val i = DefaultAssistant.requestIntent(ctx)
                if (i == null || runCatching { launcher.launch(i) }.isFailure) fallback()
            }
        }
    }
}

/** 子页「默认助手」：只在已是默认助手时进来 */
@Composable
fun DefaultAssistantScreen(onBack: () -> Unit) {
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    var side by remember { mutableStateOf(DefaultAssistant.sideChat(ctx)) }
    SettingsShell(tr(R.string.da_title_held), onBack) {
        MuseCard(padding = PaddingValues(0.dp)) {
            val setLabel = tr(R.string.da_title)
            Row(
                Modifier.fillMaxWidth().heightIn(min = 56.dp)
                    .clickable(onClickLabel = setLabel, role = Role.Button) { if (!DefaultAssistant.openSystemSettings(ctx)) snack.show(tr(R.string.da_open_failed), long = true) }
                    .padding(horizontal = 16.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(setLabel, style = MuseType.body, modifier = Modifier.weight(1f))
                Icon(FamiliarIcons.chev, null, Modifier.size(20.dp), tint = Muse.textTertiary)
            }
            HorizontalDivider(color = Muse.divider, thickness = 1.dp)
            val sideLabel = tr(R.string.da_side_chat)
            fun toggle(v: Boolean) { DefaultAssistant.setSideChat(ctx, v); side = v }
            Row(
                Modifier.fillMaxWidth().heightIn(min = 56.dp).clickable(role = Role.Switch) { toggle(!side) }.padding(horizontal = 16.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text(sideLabel, style = MuseType.body)
                    Text(tr(R.string.da_side_chat_desc), style = MuseType.caption, modifier = Modifier.padding(top = 2.dp))
                }
                Switch(side, { toggle(it) }, modifier = Modifier.padding(start = 12.dp).semantics { contentDescription = sideLabel },
                    colors = SwitchDefaults.colors(checkedTrackColor = Muse.accent, checkedThumbColor = Muse.surface, uncheckedTrackColor = Muse.fill, uncheckedBorderColor = Muse.divider, uncheckedThumbColor = Muse.textTertiary))
            }
        }
    }
}
