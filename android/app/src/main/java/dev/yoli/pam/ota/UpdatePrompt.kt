// OTA 更新弹窗：新版下载并校验好（Updater.State.Ready）就主动弹「有新版本 x」+ 这次更新的条目（manifest notes 按「；」拆开）+「立即更新」「稍后」。
// 立即更新 = Updater.install（没开“安装未知应用”先去设置页，回来接着装）；稍后 = 至少 30 分钟不再弹，之后回前台时再问（Updater.onForeground），侧边抽屉的小标记（UpdateBadge）保留；更新的一版照弹。
// 系统拒绝安装（Updater.rejected：会话被拒后 ACTION_VIEW 也没出安装页）时改弹「没装成：系统没让装」+「再试一次」「用浏览器下载安装包」；你自己点了取消只提示一句可以稍后再装。
// 挂载点：MainScaffold 里和「恢复 / 重置确认」弹窗并列，应用锁锁着时不弹。
package dev.yoli.pam.ota

import android.app.Activity
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.ui.Muse
import dev.yoli.pam.ui.MuseType

@Composable
fun UpdatePrompt() {
    val s by Updater.state.collectAsStateWithLifecycle()
    val snoozed by Updater.snoozed.collectAsStateWithLifecycle()
    val rejected by Updater.rejected.collectAsStateWithLifecycle()
    val rejectedSeen by Updater.rejectedSeen.collectAsStateWithLifecycle()
    val ready = s as? Updater.State.Ready ?: return
    val ctx = LocalContext.current
    // 系统安装器连 ACTION_VIEW 也打不开：说清原因，给浏览器下载（不受「稍后」影响，点过「知道了」不再弹）
    if (rejected == ready.rel.build && rejectedSeen != ready.rel.build) {
        val url = Updater.browserUrlOf(ready.rel)
        AlertDialog(
            onDismissRequest = { Updater.ackRejected(ready.rel.build) },
            title = { Text(tr(R.string.ota_rejected_title), style = MuseType.cardTitle) },
            text = { Text(tr(R.string.ota_rejected_body), style = MuseType.body, color = Muse.textSecondary) },
            confirmButton = {
                if (url != null) TextButton({ Updater.ackRejected(ready.rel.build); Updater.openInBrowser(ctx, ready.rel) }) {
                    Text(tr(R.string.ota_open_browser), color = Muse.accent)
                } else TextButton({ Updater.ackRejected(ready.rel.build) }) { Text(tr(R.string.ota_rejected_ok)) }
            },
            // 两个出口：再试一次 / 用浏览器下载；点框外 = 知道了
            dismissButton = { TextButton({ Updater.ackRejected(ready.rel.build); (ctx as? Activity)?.let(Updater::install) }) { Text(tr(R.string.ota_retry)) } },
            containerColor = Muse.surface,
        )
        return
    }
    if (ready.rel.build == snoozed) return
    val items = Updater.noteItems(ready.rel.notes)
    AlertDialog(
        onDismissRequest = { Updater.snooze(ready.rel.build) },
        title = { Text(tr(R.string.ota_prompt_title_fmt, ready.rel.version.substringBefore('+')), style = MuseType.cardTitle) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                if (items.isEmpty()) Text(tr(R.string.ota_prompt_body), style = MuseType.body, color = Muse.textSecondary)
                else {
                    Text(tr(R.string.ota_prompt_notes), style = MuseType.body, color = Muse.textSecondary)
                    items.forEach { Text("• $it", style = MuseType.body, color = Muse.text, modifier = Modifier.padding(top = 6.dp)) }
                }
            }
        },
        confirmButton = {
            TextButton({ Updater.snooze(ready.rel.build); (ctx as? Activity)?.let(Updater::install) }) { Text(tr(R.string.ota_prompt_now), color = Muse.accent) }
        },
        dismissButton = { TextButton({ Updater.snooze(ready.rel.build) }) { Text(tr(R.string.ota_prompt_later)) } },
        containerColor = Muse.surface,
    )
}
