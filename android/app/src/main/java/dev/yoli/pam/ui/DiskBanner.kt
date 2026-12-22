// 磁盘低水位提示条（docs/design/storage.md）：连接横幅下方，每档一句；ok 不显示。样式同 ConnBanner / web DiskBar。
// 依赖：Graph.client.diskLevel（hello_ok.disk / storage.level）；DepsBanner：Graph.client.depsOk（hello_ok.deps / deps.status，docs/design/deps-mirror.md）。
package dev.yoli.pam.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.yoli.pam.R
import dev.yoli.pam.tr

/** 档位 → 提示文案；ok（及不认识的档）为 null */
fun diskHintRes(level: String): Int? = when (level) {
    "low" -> R.string.disk_low
    "critical" -> R.string.disk_critical
    "readonly" -> R.string.disk_readonly
    else -> null
}

@Composable
fun DiskBanner() {
    val level by LocalGraph.current.client.diskLevel.collectAsStateWithLifecycle()
    val res = diskHintRes(level) ?: return
    Row(
        Modifier.fillMaxWidth().background(Muse.warnFill).padding(horizontal = 20.dp, vertical = 8.dp)
            .semantics { liveRegion = LiveRegionMode.Polite },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(if (level == "low") Muse.warn else Muse.destructive))
        Spacer(Modifier.width(8.dp))
        Text(tr(res), style = MuseType.caption, color = Muse.text)
    }
}

/** 本机核新依赖没装上、先用上一版环境起：一句提示，同 web DepsBar；Core 后台补装好了（deps.status）自动收起 */
@Composable
fun DepsBanner() {
    val ok by LocalGraph.current.client.depsOk.collectAsStateWithLifecycle()
    if (ok) return
    Row(
        Modifier.fillMaxWidth().background(Muse.warnFill).padding(horizontal = 20.dp, vertical = 8.dp)
            .semantics { liveRegion = LiveRegionMode.Polite },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(Muse.warn))
        Spacer(Modifier.width(8.dp))
        Text(tr(R.string.deps_missing), style = MuseType.caption, color = Muse.text)
    }
}
