// 记忆条目的原图（docs/design/portrait.md §D.2）：条目来自截图 / 照片时点开看原图，全屏、可缩放，多张左右滑。
// 取图 GET /v1/ingest/image/{观察 id}（proto/CONTRACT.md「读图」），带令牌走 FileTransfer.getBytes（同预览页的小文件取法）；404 = 原图不在了（过了 90 天、判了敏感或整源删除）。
// 用法：SourceImagesDialog(ids, onClose)，ids 是 memory.page 条目 source.images 里 available 的观察 id。
package dev.yoli.pam.ui

import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import dev.yoli.pam.R
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

private sealed interface SrcImg {
    data object Gone : SrcImg
    data object Failed : SrcImg
    class Ok(val bmp: ImageBitmap) : SrcImg
}

private suspend fun fetchSourceImage(g: dev.yoli.pam.Graph, id: String): SrcImg = try {
    val bytes = FileTransfer.getBytes(g, MemLogic.imagePath(id))
    withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap() }?.let { SrcImg.Ok(it) } ?: SrcImg.Failed
} catch (e: CancellationException) { throw e } catch (e: FileTransfer.DownloadException) {
    if (e.reason == FileTransfer.Reason.Gone) SrcImg.Gone else SrcImg.Failed
} catch (e: Exception) { SrcImg.Failed }

@Composable
fun SourceImagesDialog(ids: List<String>, onClose: () -> Unit) {
    if (ids.isEmpty()) return
    val pager = rememberPagerState { ids.size }
    var zoomed by remember { mutableStateOf(false) } // 放大后单指是拖图，不翻页
    Dialog(onClose, DialogProperties(usePlatformDefaultWidth = false)) {
        Box(Modifier.fillMaxSize().background(Color(0xF0000000))) {
            HorizontalPager(pager, Modifier.fillMaxSize(), userScrollEnabled = !zoomed, key = { ids[it] }) { page -> SourceImagePage(ids[page]) { zoomed = it } }
            if (ids.size > 1) Text(tr(R.string.img_count_fmt, pager.currentPage + 1, ids.size), style = MuseType.caption.copy(color = Color.White),
                modifier = Modifier.align(Alignment.TopCenter).statusBarsPadding().padding(top = 20.dp))
            IconButton(onClose, Modifier.align(Alignment.TopEnd).statusBarsPadding().padding(8.dp)) { Icon(FamiliarIcons.close, tr(R.string.close), tint = Color.White) }
        }
    }
}

/** 一张：加载中白色转圈；不在了写「原图已经不在了」；别的失败可重试；出来后双指缩放、双击 2× */
@Composable
private fun SourceImagePage(id: String, onZoom: (Boolean) -> Unit) {
    val g = LocalGraph.current
    var n by remember { mutableIntStateOf(0) }
    var st by remember(id, n) { mutableStateOf<SrcImg?>(null) }
    LaunchedEffect(id, n) { st = fetchSourceImage(g, id) }
    val scale = remember(id) { mutableStateOf(1f) }
    val offset = remember(id) { mutableStateOf(Offset.Zero) }
    LaunchedEffect(scale.value > 1f) { onZoom(scale.value > 1f) }
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        when (val s = st) {
            null -> CircularProgressIndicator(color = Color.White, strokeWidth = 3.dp, modifier = Modifier.size(28.dp).semantics { contentDescription = tr(R.string.loading) })
            is SrcImg.Ok -> Image(s.bmp, tr(R.string.image), Modifier.fillMaxSize().pinchZoom(scale, offset), contentScale = ContentScale.Fit)
            SrcImg.Gone -> Text(tr(R.string.mp_image_gone), style = MuseType.body.copy(color = Color.White), modifier = Modifier.padding(16.dp))
            SrcImg.Failed -> Text(tr(R.string.image_failed_retry), style = MuseType.body.copy(color = Color.White),
                modifier = Modifier.clickable(onClickLabel = tr(R.string.retry)) { n++ }.padding(16.dp))
        }
    }
}
