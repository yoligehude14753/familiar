// 语音输入的「识别方式」卡：自动 / 只用这台手机 / 只用服务器（voice/AsrRoute，docs/design/voice-input.md「服务器识别与自动切换」）。
// 只存在这台手机上。放在「语音输入」功能的详情页（设置 IA：管理页只放开关和放主栏，详细配置进各功能自己的页面）。
package dev.yoli.pam.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.voice.AsrRoute
import dev.yoli.pam.voice.VoiceInput

private val MODES = listOf(AsrRoute.Mode.Auto to R.string.vs_mode_auto, AsrRoute.Mode.Local to R.string.vs_mode_local, AsrRoute.Mode.Server to R.string.vs_mode_server)

/** voice_input 关着时不显示。 */
@Composable
fun VoiceRecognitionModeCard(modifier: Modifier = Modifier) {
    if (!LocalModules.current.isOn(VoiceInput.MODULE)) return
    val ctx = LocalContext.current
    remember { AsrRoute.load(ctx) }
    val mode by AsrRoute.mode.collectAsStateWithLifecycle()
    MuseCard(modifier = modifier, padding = PaddingValues(0.dp)) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(tr(R.string.vs_mode_title), style = MuseType.body)
            SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
                MODES.forEachIndexed { i, (m, label) ->
                    SegmentedButton(selected = mode == m, onClick = { if (mode != m) AsrRoute.setMode(ctx, m) },
                        shape = SegmentedButtonDefaults.itemShape(i, MODES.size), icon = {},
                        colors = SegmentedButtonDefaults.colors(
                            activeContainerColor = Muse.accentSoft, activeContentColor = Muse.accent, activeBorderColor = Muse.accent,
                            inactiveContainerColor = Color.Transparent, inactiveContentColor = Muse.textSecondary, inactiveBorderColor = Muse.divider)) {
                        Text(tr(label), style = MuseType.body.copy(color = Color.Unspecified, fontWeight = if (mode == m) FontWeight.SemiBold else FontWeight.Normal), maxLines = 1)
                    }
                }
            }
            Text(tr(when (mode) {
                AsrRoute.Mode.Auto -> R.string.vs_mode_auto_desc
                AsrRoute.Mode.Local -> R.string.vs_mode_local_desc
                AsrRoute.Mode.Server -> R.string.vs_mode_server_desc
            }), style = MuseType.caption.copy(color = Muse.textSecondary))
        }
    }
}
