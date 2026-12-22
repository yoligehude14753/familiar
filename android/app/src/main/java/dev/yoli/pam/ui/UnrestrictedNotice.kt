// 无限制模式开 / 关之后给用户看的一张卡（hands/shell/UnrestrictedGrant.kt 的 notice）：
// 开齐的结果按系统此刻回读分「已打开」「没打开」「没法确认」「系统不让 Familiar 替你开」，没开成的每项给「去开启」（定位到权限页那一行，复用那里的跳转）；
// 关掉后收不回的列出来，给一个「打开系统设置」。确认框里列的名字也从这里取（unrestrictedItemLabel），和结果卡同一套。
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.hands.shell.ShellGrants
import dev.yoli.pam.hands.shell.UnrestrictedGrant
import dev.yoli.pam.tr

/** 无限制模式确认框、结果卡里一项的名字：权限页有这一行就用行名，清单里另外几项（权限页没有行）用自己的名字 */
internal fun unrestrictedItemLabel(key: String): String = sysRowLabel(key)?.let(::tr) ?: when (key) {
    UnrestrictedGrant.WRITE_SECURE -> tr(R.string.ug_item_write_secure)
    ShellGrants.INSTALL -> tr(R.string.ug_item_install)
    ShellGrants.MIUI_APPS -> tr(R.string.ug_item_miui_apps)
    ShellGrants.MIUI_NO_FREEZE -> tr(R.string.ug_item_miui_no_freeze)
    else -> key
}

/** 主界面上挂一次；[openRow] 打开权限页并定位到那一行（那里点一下就走原来的跳转 / 授权框） */
@Composable
fun UnrestrictedNoticeHost(openRow: (String) -> Unit) {
    val notice by UnrestrictedGrant.notice.collectAsStateWithLifecycle()
    when (val current = notice) {
        is UnrestrictedGrant.Notice.GrantResult -> GrantResultCard(current.result, openRow)
        is UnrestrictedGrant.Notice.RevokeLeftovers -> RevokeLeftoversCard(current.keys)
        null -> Unit
    }
}

@Composable
private fun GrantResultCard(result: UnrestrictedGrant.Granted, openRow: (String) -> Unit) {
    val goEnable: (String) -> Unit = { key -> UnrestrictedGrant.dismiss(); openRow(key) }
    AlertDialog(
        onDismissRequest = UnrestrictedGrant::dismiss,
        title = { Text(tr(if (result.needsYou.isEmpty()) R.string.ug_result_title_all else R.string.ug_result_title_some), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.heightIn(max = 460.dp).verticalScroll(rememberScrollState())) {
                ItemGroup(tr(R.string.ug_group_on), result.turnedOn, null)
                ItemGroup(tr(R.string.ug_group_not_on), result.notOn, goEnable)
                ItemGroup(tr(R.string.ug_group_unknown), result.unknown, goEnable)
                ItemGroup(tr(R.string.ug_group_system_only), result.systemOnly, goEnable)
            }
        },
        confirmButton = { TextButton(UnrestrictedGrant::dismiss) { Text(tr(R.string.ug_ok), color = Muse.accent) } },
        containerColor = Muse.surface,
    )
}

/** 一组：组名 + 每项一行；[open] 不为 null 时有行名的项右边带「去开启」 */
@Composable
private fun ItemGroup(title: String, keys: List<String>, open: ((String) -> Unit)?) {
    if (keys.isEmpty()) return
    val jumpable = SYS_ROW_KEYS.toSet()
    Text(title, style = MuseType.section, modifier = Modifier.padding(top = 12.dp, bottom = 4.dp))
    keys.forEach { key ->
        Row(Modifier.fillMaxWidth().heightIn(min = 36.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(unrestrictedItemLabel(key), style = MuseType.body, modifier = Modifier.weight(1f))
            if (open != null && key in jumpable) TextButton({ open(key) }) { Text(tr(R.string.ug_go_enable), color = Muse.accent) }
        }
    }
}

@Composable
private fun RevokeLeftoversCard(keys: List<String>) {
    val ctx = LocalContext.current
    AlertDialog(
        onDismissRequest = UnrestrictedGrant::dismiss,
        title = { Text(tr(R.string.ug_revoke_title), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                Text(tr(R.string.ug_revoke_body), style = MuseType.body, color = Muse.textSecondary)
                keys.forEach { Text("· " + unrestrictedItemLabel(it), style = MuseType.body, modifier = Modifier.padding(top = 6.dp)) }
            }
        },
        confirmButton = { TextButton({ UnrestrictedGrant.dismiss(); SysPerms.openAppDetails(ctx) }) { Text(tr(R.string.ug_open_settings), color = Muse.accent) } },
        dismissButton = { TextButton(UnrestrictedGrant::dismiss) { Text(tr(R.string.ug_later), color = Muse.text) } },
        containerColor = Muse.surface,
    )
}
