// 带视频的卡上的一行缓存状态（net/MediaPrefetch.kt、docs/design/media-fetch.md）：手机在后台把视频存下来时写进度，存好了写「点开就能看」，没有视频的卡什么都不画。
// 卡片画出来时顺手补一次预取（事件到达时在后台 / Wi-Fi 没通而漏掉的），不重复排队。
package dev.yoli.pam.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext
import dev.yoli.pam.R
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.MediaPrefetch
import dev.yoli.pam.tr
import kotlinx.serialization.json.JsonObject

@Composable
fun MediaPrefetchLine(file: JsonObject?) {
    val info = remember(file) { file?.let { FileTransfer.Info.of(it) }?.takeIf { MediaPrefetch.Logic.isVideo(it) } } ?: return
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val prog = FileTransfer.state.collectAsState().value[FileTransfer.keyOf(info)] as? FileTransfer.Progress.Running
    LaunchedEffect(info.artifactId) { MediaPrefetch.offer(g, info) }
    val cached = remember(info, prog) { prog == null && FileTransfer.cached(ctx, info) != null }
    when {
        prog != null -> Text(tr(if (prog.retrying) R.string.mf_retrying_fmt else R.string.mf_caching_fmt, prog.percent), style = MuseType.caption)
        cached -> Text(tr(R.string.mf_cached), style = MuseType.caption)
    }
}
