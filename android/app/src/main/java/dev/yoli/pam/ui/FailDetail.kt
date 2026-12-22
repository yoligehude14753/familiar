// 模型失败的说明 + 可展开「详情」（原始错误）：设置 › 模型「测试」、共享来源测试、聊天里回复出错共用。
// 说明由 Core 按类型给（连不上服务商 / key 不对 / 额度用完 / 地区限制，pam.model_errors）；旧 Core 只回原始错误时 detail 为空，原样显示。
package dev.yoli.pam.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import dev.yoli.pam.R
import dev.yoli.pam.tr

/** 「详情」开关 + 原始错误（等宽）。detail 为空不画 */
@Composable
fun FailDetail(detail: String?, modifier: Modifier = Modifier) {
    if (detail.isNullOrBlank()) return
    var open by remember(detail) { mutableStateOf(false) }
    Column(modifier) {
        Text(tr(R.string.fail_details), style = MuseType.caption.copy(color = Muse.link),
            modifier = Modifier.clickable(onClickLabel = tr(R.string.fail_details)) { open = !open }.padding(vertical = 4.dp))
        if (open) Text(detail, style = MuseType.caption.copy(color = Muse.textSecondary, fontFamily = FontFamily.Monospace))
    }
}

/** 测试失败的一块：有 detail 时 message 是说明（正文色），否则 message 就是原始错误（等宽，同旧版） */
@Composable
fun FailExplain(message: String, detail: String?, style: TextStyle = MuseType.body) {
    if (detail.isNullOrBlank()) {
        Text(message, style = MuseType.caption.copy(color = Muse.text, fontFamily = FontFamily.Monospace), modifier = Modifier.padding(top = 4.dp))
        return
    }
    Text(message, style = style.copy(color = Muse.text), modifier = Modifier.padding(top = 4.dp))
    FailDetail(detail)
}
