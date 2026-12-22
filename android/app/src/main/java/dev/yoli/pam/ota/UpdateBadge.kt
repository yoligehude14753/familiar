// OTA 小标记：新版下载并校验好之后，在侧边抽屉底部常驻一个和圆钮同高的胶囊「⬆ 新版本已就绪」，直到装上新版；点一下直接走 Updater.install。
// 挂载点：NavDrawer footer（A:shell SH-03：顶栏右侧让给 ⋯，顶栏汉堡上另有角点）。没就绪时不占位。Figma：A10 / 第 0 页“OTA 小标记 / 顶栏”。
package dev.yoli.pam.ota

import android.app.Activity
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.ui.Muse
import dev.yoli.pam.ui.MuseType
import dev.yoli.pam.ui.FamiliarIcons

@Composable
private fun ready(): Boolean {
    val s by Updater.state.collectAsStateWithLifecycle()
    return s is Updater.State.Ready
}

/** 和圆钮同高（46dp）的胶囊：强调色升级图标 +「新版本已就绪」（和 web 侧栏一致）；读屏读“新版本已就绪”，点了直接安装。 */
@Composable
fun UpdateBadge(modifier: Modifier = Modifier) {
    if (!ready()) return
    val ctx = LocalContext.current
    val desc = tr(R.string.ota_ready)
    Row(
        modifier.height(46.dp).clip(CircleShape).border(1.dp, Muse.divider, CircleShape).background(Muse.surface)
            .clickable(onClickLabel = tr(R.string.ota_install)) { (ctx as? Activity)?.let(Updater::install) }
            .semantics(mergeDescendants = true) { contentDescription = desc }
            .padding(start = 12.dp, end = 16.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(FamiliarIcons.update, null, Modifier.size(20.dp), tint = Muse.accent)
        Text(desc, style = MuseType.body, color = Muse.text)
    }
}
