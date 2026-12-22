package dev.yoli.pam.ui

// 动态卡上的图片 / 视频（feedstream 搜集卡的 attachment）：漫画、每日图点开看大图；B 站视频封面点了在卡内开官方播放器，同一时间只开一个、划走即停。
// Android WebView 会被 B 站分到移动版播放器：不自动播、带弹幕（用户 10-30 定：封面 + 点播，接受弹幕，不改 UA；feed-stream/compat/results.md）。
// 外站图用 OkHttp 直接拉，不带 Referer（B 站封面、IT之家图按 Referer 防盗链）。
import android.annotation.SuppressLint
import android.content.Intent
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.LruCache
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.Canvas
import androidx.compose.ui.text.drawText
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import dev.yoli.pam.R
import dev.yoli.pam.tr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import okhttp3.Request
import java.util.concurrent.TimeUnit

private val cache = object : LruCache<String, ImageBitmap>(24 * 1024 * 1024) {
    override fun sizeOf(key: String, value: ImageBitmap) = value.width * value.height * 4
}

/** 外站图的体积上限：整份读进内存再解码，对方给一个几百 MB 的「图」不能把进程撑爆（下采样只管像素，管不了字节） */
internal object RemoteImage {
    const val MAX_BYTES = 16 * 1024 * 1024

    fun readCapped(input: java.io.InputStream, max: Int): ByteArray {
        val out = java.io.ByteArrayOutputStream()
        val buf = ByteArray(8192)
        var total = 0
        while (true) {
            val n = input.read(buf)
            if (n < 0) break
            total += n
            check(total <= max) { "too large" }
            out.write(buf, 0, n)
        }
        return out.toByteArray()
    }
}

/** 拉外站图并按 maxPx 下采样；null = 加载中，failure = 失败 */
@Composable
private fun rememberRemote(url: String, maxPx: Int): Result<ImageBitmap>? {
    val g = LocalGraph.current
    val key = "$url@$maxPx"
    return produceState<Result<ImageBitmap>?>(cache.get(key)?.let { Result.success(it) }, key) {
        if (value != null) return@produceState
        value = withContext(Dispatchers.IO) {
            runCatching {
                val http = g.http.newBuilder().readTimeout(20, TimeUnit.SECONDS).build()
                val bytes = http.newCall(Request.Builder().url(url).header("User-Agent", "Mozilla/5.0 (Linux; Android) FamiliarFeed/0.1").build()).execute().use { r ->
                    check(r.isSuccessful) { "HTTP ${r.code}" }; r.body!!.byteStream().use { RemoteImage.readCapped(it, RemoteImage.MAX_BYTES) }
                }
                val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, o)
                var s = 1
                while (maxOf(o.outWidth, o.outHeight) / (s * 2) >= maxPx) s *= 2
                val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = s })?.asImageBitmap() ?: error("decode")
                cache.put(key, bmp); bmp
            }
        }
    }.value
}

/** 正在开着的 B 站播放器（bvid）：开另一个就关掉这个 */
private val playing = mutableStateOf<String?>(null)

@Composable
fun FeedMedia(a: JsonObject, title: String, url: String?, visible: Boolean) {
    when (a.str("kind")) {
        "video" -> if (a.str("provider") == "bilibili") a.str("bvid")?.let { Bilibili(it, a, title, visible) }
        "image" -> a.str("src")?.let { Picture(it, a, title, url) }
        "hero" -> a.str("src")?.let { Hero(it) }
        "chart" -> Chart(a, title)
    }
}

@Composable
private fun Hero(src: String) {
    val r = rememberRemote(src, 1080)
    if (r?.isFailure == true) return // 头图挂了就不占位
    Box(Modifier.padding(bottom = 10.dp).fillMaxWidth().aspectRatio(16f / 9f).clip(RoundedCornerShape(12.dp)).background(Muse.fill)) {
        r?.getOrNull()?.let { Image(it, null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
    }
}

@Composable
private fun Picture(src: String, a: JsonObject, title: String, url: String?) {
    val ctx = LocalContext.current
    val r = rememberRemote(src, 1440)
    var open by remember { mutableStateOf(false) }
    val alt = a.str("alt")?.takeIf { it.isNotBlank() } ?: title
    if (r?.isFailure == true) {
        Text(tr(R.string.feed_image_failed), style = MaterialTheme.typography.bodySmall, color = Muse.textSecondary, textAlign = TextAlign.Center,
            modifier = Modifier.padding(bottom = 10.dp).fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Muse.fill)
                .clickable(enabled = url != null) { runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) } }.padding(24.dp))
        return
    }
    val bmp = r?.getOrNull()
    Box(Modifier.padding(bottom = 10.dp).fillMaxWidth().heightIn(min = if (bmp == null) 160.dp else 0.dp, max = 420.dp).clip(RoundedCornerShape(12.dp)).background(Muse.fill)
        .clickable(onClickLabel = tr(R.string.feed_view_image)) { open = true }.semantics { contentDescription = alt }) {
        bmp?.let { Image(it, null, Modifier.fillMaxWidth().aspectRatio(it.width.toFloat() / it.height), contentScale = ContentScale.Fit) }
    }
    if (open) RemoteViewer(a.str("full") ?: src, src, alt, title, a, url) { open = false }
}

/** 全屏看图：双指缩放；底部署名、许可、在原站看。先显示卡片上那张，原图载完再换 */
@Composable
private fun RemoteViewer(full: String, small: String, alt: String, title: String, a: JsonObject, url: String?, onClose: () -> Unit) {
    val ctx = LocalContext.current
    val big = rememberRemote(full, 4096)?.getOrNull() ?: rememberRemote(small, 1440)?.getOrNull()
    var scale by remember { mutableStateOf(1f) }
    var offset by remember { mutableStateOf(Offset.Zero) }
    Dialog(onClose, DialogProperties(usePlatformDefaultWidth = false)) {
        Box(Modifier.fillMaxSize().background(Color.Black)) {
            big?.let { bmp ->
                Image(bmp, alt, Modifier.fillMaxSize()
                    .pointerInput(Unit) { detectTransformGestures { _, pan, zoom, _ -> scale = (scale * zoom).coerceIn(1f, 5f); offset = if (scale <= 1f) Offset.Zero else offset + pan } }
                    .graphicsLayer { scaleX = scale; scaleY = scale; translationX = offset.x; translationY = offset.y },
                    contentScale = ContentScale.Fit)
            }
            IconButton(onClose, Modifier.align(Alignment.TopEnd).statusBarsPadding().padding(8.dp)) { Icon(FamiliarIcons.close, tr(R.string.close), tint = Color.White) }
            Column(Modifier.align(Alignment.BottomCenter).fillMaxWidth().background(Color.Black.copy(alpha = 0.6f)).navigationBarsPadding().padding(16.dp),
                horizontalAlignment = Alignment.CenterHorizontally) {
                if (alt != title) Text(alt, style = MaterialTheme.typography.bodyMedium, color = Color.White, textAlign = TextAlign.Center)
                listOfNotNull(a.str("author"), a.str("license")).filter { it.isNotBlank() }.joinToString(" · ").takeIf { it.isNotBlank() }?.let {
                    Text(it, style = MuseType.caption.copy(color = Color.White.copy(alpha = 0.7f)), modifier = Modifier.padding(top = 4.dp))
                }
                if (url != null) Text("↗ " + tr(R.string.feed_view_on_site), style = MaterialTheme.typography.labelLarge, color = Color.White,
                    modifier = Modifier.padding(top = 8.dp).clip(RoundedCornerShape(8.dp)).clickable { runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) } }.padding(8.dp))
            }
        }
    }
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun Bilibili(bvid: String, a: JsonObject, title: String, visible: Boolean) {
    val on = playing.value == bvid
    LaunchedEffect(visible, on) { if (on && !visible) playing.value = null } // 划走就关
    val vertical = a.bool("vertical") == true
    val box = Modifier.padding(bottom = 10.dp).fillMaxWidth().then(if (vertical) Modifier.heightIn(max = 520.dp).aspectRatio(9f / 16f) else Modifier.aspectRatio(16f / 9f))
        .clip(RoundedCornerShape(12.dp)).background(Color.Black)
    if (on) {
        val url = "https://player.bilibili.com/player.html?bvid=$bvid&page=1&autoplay=1&muted=0&danmaku=0&high_quality=1"
        Box(box) {
            AndroidView(factory = { c ->
                WebView(c).apply {
                    settings.javaScriptEnabled = true
                    settings.domStorageEnabled = true
                    settings.mediaPlaybackRequiresUserGesture = false
                    webChromeClient = WebChromeClient()
                    // B 站用 JS 跳到移动版 mbplayer.html：http(s) 留在这个 WebView 里；bilibili:// 拉 App 的一律不跳
                    webViewClient = object : WebViewClient() {
                        override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest) = r.url.scheme != "http" && r.url.scheme != "https"
                    }
                    loadUrl(url)
                }
            }, modifier = Modifier.fillMaxSize(), onRelease = { it.stopLoading(); it.loadUrl("about:blank"); it.destroy() })
        }
        return
    }
    val cover = a.str("cover")?.let { rememberRemote(it, 1080) }?.getOrNull()
    Box(box.clickable(onClickLabel = tr(R.string.feed_play)) { playing.value = bvid }.semantics { contentDescription = tr(R.string.feed_play) + "：" + title }) {
        cover?.let { Image(it, null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
        Box(Modifier.align(Alignment.Center).size(52.dp).clip(CircleShape).background(Color.Black.copy(alpha = 0.55f)), contentAlignment = Alignment.Center) {
            Icon(FamiliarIcons.playFilled, null, Modifier.size(22.dp).padding(start = 2.dp), tint = Color.White)
        }
        a.long("duration")?.takeIf { it > 0 }?.let { d ->
            Text("%d:%02d".format(d / 60, d % 60), style = MuseType.caption.copy(color = Color.White),
                modifier = Modifier.align(Alignment.BottomEnd).padding(8.dp).clip(RoundedCornerShape(6.dp)).background(Color.Black.copy(alpha = 0.6f)).padding(horizontal = 6.dp, vertical = 2.dp))
        }
    }
}

/** 数据卡：柱状 / 折线（点数 3–12，Core 已逐个核对原句）；Canvas 画，不渲染模型写的 HTML */
@Composable
private fun Chart(a: JsonObject, title: String) {
    val series = (a["series"] as? kotlinx.serialization.json.JsonArray)?.firstOrNull() as? JsonObject ?: return
    val pts = (series["points"] as? kotlinx.serialization.json.JsonArray)?.mapNotNull { p ->
        (p as? JsonObject)?.let { o -> (o.str("x") ?: "") to ((o["y"] as? kotlinx.serialization.json.JsonPrimitive)?.content?.toDoubleOrNull() ?: return@let null) }
    } ?: return
    if (pts.size < 3) return
    val unit = a.str("unit") ?: ""
    val line = a.str("type") == "line"
    val accent = Muse.accent
    val axis = Muse.divider
    val textColor = Muse.textSecondary
    val strong = Muse.text
    val measurer = androidx.compose.ui.text.rememberTextMeasurer()
    val small = MuseType.caption.copy(fontSize = androidx.compose.ui.unit.TextUnit(10f, androidx.compose.ui.unit.TextUnitType.Sp))
    val fmt = { v: Double -> if (v == Math.floor(v)) v.toLong().toString() else v.toString() }
    Column(Modifier.padding(bottom = 10.dp).fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Muse.fill).padding(10.dp)
        .semantics { contentDescription = title + "：" + pts.joinToString("，") { "${it.first} ${fmt(it.second)}$unit" } }) {
        Canvas(Modifier.fillMaxWidth().aspectRatio(320f / 168f)) {
            val top = 18.dp.toPx(); val bottom = 26.dp.toPx()
            val max = maxOf(pts.maxOf { it.second }, 0.0); val min = minOf(pts.minOf { it.second }, 0.0)
            val span = (max - min).takeIf { it > 0 } ?: 1.0
            fun y(v: Double) = (top + (size.height - top - bottom) * (1 - (v - min) / span)).toFloat()
            val step = size.width / pts.size
            fun cx(i: Int) = step * (i + 0.5f)
            val base = y(maxOf(min, 0.0))
            drawLine(axis, androidx.compose.ui.geometry.Offset(0f, base), androidx.compose.ui.geometry.Offset(size.width, base), 1.dp.toPx())
            if (line) {
                val path = androidx.compose.ui.graphics.Path().apply { pts.forEachIndexed { i, p -> if (i == 0) moveTo(cx(i), y(p.second)) else lineTo(cx(i), y(p.second)) } }
                drawPath(path, accent, style = androidx.compose.ui.graphics.drawscope.Stroke(2.dp.toPx()))
            }
            pts.forEachIndexed { i, p ->
                if (line) drawCircle(accent, 3.dp.toPx(), androidx.compose.ui.geometry.Offset(cx(i), y(p.second)))
                else drawRoundRect(accent.copy(alpha = 0.85f), topLeft = androidx.compose.ui.geometry.Offset(cx(i) - step * 0.3f, minOf(y(p.second), base)),
                    size = androidx.compose.ui.geometry.Size(step * 0.6f, kotlin.math.abs(base - y(p.second))), cornerRadius = androidx.compose.ui.geometry.CornerRadius(3.dp.toPx()))
                val v = measurer.measure(fmt(p.second), small.copy(color = strong))
                drawText(v, topLeft = androidx.compose.ui.geometry.Offset(cx(i) - v.size.width / 2f, y(p.second) - v.size.height - 2.dp.toPx()))
                val x = measurer.measure(if (p.first.length > 6) p.first.take(6) + "…" else p.first, small.copy(color = textColor))
                drawText(x, topLeft = androidx.compose.ui.geometry.Offset(cx(i) - x.size.width / 2f, size.height - x.size.height))
            }
        }
        listOfNotNull(a.str("y_label")?.takeIf { it.isNotBlank() }, unit.takeIf { it.isNotBlank() }?.let { "（$it）" }).joinToString("").takeIf { it.isNotBlank() }?.let {
            Text(it, style = MuseType.caption.copy(color = Muse.textTertiary), modifier = Modifier.align(Alignment.CenterHorizontally).padding(top = 2.dp))
        }
    }
}
