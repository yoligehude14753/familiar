// 视频成果原地播放（docs/design/inline-video.md §3.2）：聊天里的视频文件卡、主动卡里的成片，直接在卡片里出海报帧 + 播放钮，
// 点一下就在卡里播，不进预览页、不先下载（按需 Range 取流，见 OkHttpMediaSource）。同时只播一个；离开屏幕（卡片出组合）就停。
// 同一条消息里有视频时，其余文件卡折成一行「过程文件 N 个」（InlineVideoLogic.splitProcess，规则同 web lib/inlineVideo.ts）。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.graphics.Bitmap
import android.graphics.SurfaceTexture
import android.media.MediaMetadataRetriever
import android.media.MediaPlayer
import android.view.Surface
import android.view.TextureView
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import dev.yoli.pam.Graph
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.OkHttpMediaSource
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import java.util.concurrent.TimeUnit

/** 纯逻辑（单测覆盖）：哪些文件算「能原地播的视频」、哪些折成过程文件。web 同名规则：lib/inlineVideo.ts */
object InlineVideoLogic {
    private val EXT = setOf("mp4", "m4v", "mov", "webm")

    /** 文件卡数据 d 是能原地播放的视频：扩展名在白名单，且有产物 id / 下载地址可取流 */
    fun isInline(d: JsonObject): Boolean {
        val name = d.str("name") ?: d.str("path")?.substringAfterLast('/') ?: ""
        val ext = (d.str("ext") ?: name.substringAfterLast('.', "")).lowercase().trimStart('.')
        return ext in EXT && (!d.str("artifact_id").isNullOrBlank() || !d.str("file_id").isNullOrBlank() || !d.str("url").isNullOrBlank())
    }

    fun isVideoCard(p: Presentation) = p.kind == "file" && isInline(p.data)

    /** 这条消息里有视频：除视频外的文件卡（含清单卡、图片文件卡）都进 fold；没有视频一张都不折。图片卡、选项卡等不动 */
    fun splitProcess(ps: List<Presentation>): Pair<List<Presentation>, List<Presentation>> {
        if (ps.none(::isVideoCard)) return ps to emptyList()
        val fold = ps.filter { it.kind == "file" && !isVideoCard(it) }
        return ps.filter { it !in fold } to fold
    }

    /** 「过程文件 N 个」的 N：清单卡按它自己数的 count 算，其余一张一个 */
    fun foldCount(fold: List<Presentation>): Int = fold.sumOf { p ->
        if (p.data.str("viewer") == "bundle") (p.data.long("count") ?: 1L).coerceAtLeast(1L).toInt() else 1
    }
}

/** 同一时刻只播一个：谁点了播放就把自己的 id 放进来，别的卡看见不是自己就收回到海报 */
internal object OneVideo {
    val playing = MutableStateFlow<String?>(null)
    fun stopAll() { playing.value = null }
}

/** 海报帧（原尺寸比例 + 缩小到长边 ≤ 960 的首帧），卡片滑出再回来不重取 */
private object Posters {
    class Entry(val bmp: Bitmap?, val ratio: Float)
    val cache = android.util.LruCache<String, Entry>(12)
}

private fun streamUrl(g: Graph, info: FileTransfer.Info): Pair<String, String>? {
    val s = g.store.session() ?: return null
    if (!AuthApi.sendsTokenTo(s.coreUrl, info.url)) return null
    val base = if (info.url.startsWith("http")) "" else AuthApi.httpBase(s.coreUrl)
    val v = if (info.mtime > 0) "&v=" + info.mtime else ""
    return (base + withInline(info.url) + v) to s.accessToken
}

private fun streamClient(g: Graph) = g.http.newBuilder().readTimeout(60, TimeUnit.SECONDS).build()

/** 原地播放器。onPlay 是主动卡的首次点按，文件卡的 onOpenResult 由首帧或打开失败触发。 */
@Composable
fun InlineVideo(info: FileTransfer.Info, title: String, modifier: Modifier = Modifier, onPlay: () -> Unit = {}, onDownload: (() -> Unit)? = null,
                onOpenResult: ((Boolean) -> Unit)? = null) {
    val g = LocalGraph.current
    val key = info.artifactId + ":" + info.mtime
    val cached = remember(key) { Posters.cache.get(key) }
    var poster by remember(key) { mutableStateOf(cached?.bmp) }
    var ratio by remember(key) { mutableFloatStateOf(cached?.ratio ?: 0f) }
    var started by remember(key) { mutableStateOf(false) }
    var err by remember(key) { mutableStateOf(false) }
    var tries by remember(key) { mutableIntStateOf(0) }
    var notified by remember(key) { mutableStateOf(false) }
    val active by OneVideo.playing.collectAsState()
    // 别的视频 / 音频开播了：这张收回海报（播放器出组合时释放）
    LaunchedEffect(active) { if (started && active != info.artifactId) started = false }

    LaunchedEffect(key) {
        if (cached != null) return@LaunchedEffect
        val (url, token) = streamUrl(g, info) ?: return@LaunchedEffect
        val src = OkHttpMediaSource(streamClient(g), url, token)
        val killer = launch { delay(8_000); src.close() }  // 取不到就放弃：卡还能点播放，不拿海报挡着
        val e = withContext(Dispatchers.IO) {
            runCatching {
                val r = MediaMetadataRetriever()
                try {
                    r.setDataSource(src)
                    var w = r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)?.toIntOrNull() ?: 0
                    var h = r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)?.toIntOrNull() ?: 0
                    val rot = r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION)?.toIntOrNull() ?: 0
                    if (rot == 90 || rot == 270) { val t = w; w = h; h = t }
                    val f = r.getFrameAtTime(0, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
                    val shown = f?.let { b ->
                        val m = maxOf(b.width, b.height)
                        if (m <= 960) b else Bitmap.createScaledBitmap(b, b.width * 960 / m, b.height * 960 / m, true)
                    }
                    val rr = if (w > 0 && h > 0) w.toFloat() / h else shown?.let { it.width.toFloat() / it.height } ?: 0f
                    Posters.Entry(shown, rr)
                } finally { runCatching { r.release() }; src.close() }
            }.getOrNull()
        }
        killer.cancel()
        if (e != null) { Posters.cache.put(key, e); poster = e.bmp; if (e.ratio > 0) ratio = e.ratio }
    }

    BoxWithConstraints(modifier.fillMaxWidth().padding(end = 8.dp, bottom = 8.dp), contentAlignment = Alignment.Center) {
        val r = if (ratio > 0f) ratio else 16f / 9f
        // 高度不超过屏高的 60% / 460dp，宽度不超过卡片宽；比例不变、居中（同 web --iv-h）
        val maxH = minOf(LocalConfiguration.current.screenHeightDp * 0.6f, 460f).dp
        val w = minOf(maxWidth, maxH * r)
        Box(Modifier.width(w).aspectRatio(r).clip(RoundedCornerShape(12.dp)).background(Color.Black), contentAlignment = Alignment.Center) {
            poster?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
            when {
                err -> Column(Modifier.fillMaxSize().background(Color(0x99000000)), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(tr(R.string.fc_play_failed), style = MuseType.body, color = Color.White,
                        modifier = Modifier.heightIn(min = 44.dp).clickable { err = false; tries++; started = true; OneVideo.playing.value = info.artifactId }.padding(horizontal = 12.dp, vertical = 10.dp))
                    if (onDownload != null) Text(tr(R.string.fc_download), style = MuseType.body, color = Color.White.copy(alpha = 0.8f),
                        modifier = Modifier.heightIn(min = 44.dp).clickable { onDownload() }.padding(horizontal = 12.dp, vertical = 10.dp))
                }
                started -> androidx.compose.runtime.key(tries) {
                    VideoSurface(info, Modifier.fillMaxSize(), onRatio = { if (it > 0f) ratio = it }, onFail = { started = false; err = true },
                        onOpenResult = onOpenResult)
                }
                else -> Box(Modifier.size(56.dp).clip(CircleShape).background(Color(0x8C000000))
                    .clickable(onClickLabel = tr(R.string.fc_play_fmt, title)) {
                        started = true; OneVideo.playing.value = info.artifactId; AudioOne.stop()
                        if (!notified) { notified = true; onPlay() }
                    }.semantics { contentDescription = tr(R.string.fc_play_fmt, title) }, contentAlignment = Alignment.Center) {
                    Icon(FamiliarIcons.playFilled, null, tint = Color.White, modifier = Modifier.size(26.dp))
                }
            }
        }
    }
}

private class Held { var mp: MediaPlayer? = null; var src: OkHttpMediaSource? = null; var surface: Surface? = null }

/** TextureView + MediaPlayer（列表里滚动比 SurfaceView 稳）；底部一条：播放 / 暂停、进度条、时间。点画面切换播放 / 暂停 */
@Composable
private fun VideoSurface(info: FileTransfer.Info, modifier: Modifier, onRatio: (Float) -> Unit, onFail: () -> Unit, onOpenResult: ((Boolean) -> Unit)?) {
    val g = LocalGraph.current
    val held = remember { Held() }
    var ready by remember { mutableStateOf(false) }
    var on by remember { mutableStateOf(false) }
    var pos by remember { mutableIntStateOf(0) }
    var dur by remember { mutableIntStateOf(0) }
    var drag by remember { mutableFloatStateOf(-1f) }
    val client = remember { streamClient(g) }

    DisposableEffect(Unit) {
        onDispose {
            held.src?.close()
            runCatching { held.mp?.release() }
            held.surface?.release()
            held.mp = null; held.src = null; held.surface = null
        }
    }
    LaunchedEffect(ready) {
        while (ready) {
            held.mp?.let { p -> runCatching { if (drag < 0f) pos = p.currentPosition; on = p.isPlaying } }
            delay(250)
        }
    }

    fun start(st: SurfaceTexture) {
        val (url, token) = streamUrl(g, info) ?: run { onOpenResult?.invoke(false); onFail(); return }
        val src = OkHttpMediaSource(client, url, token)
        val surface = Surface(st)
        val p = MediaPlayer()
        held.src = src; held.surface = surface; held.mp = p
        var pendingOpen = onOpenResult
        fun reportOpen(ok: Boolean) {
            val notify = pendingOpen ?: return
            pendingOpen = null
            notify(ok)
        }
        fun failed() {
            if (held.mp !== p) return
            reportOpen(false)
            onFail()
        }
        runCatching {
            p.setDataSource(src)
            p.setSurface(surface)
            p.setOnVideoSizeChangedListener { _, w, h -> if (w > 0 && h > 0) onRatio(w.toFloat() / h) }
            p.setOnPreparedListener {
                if (held.mp === it) {
                    try { it.start(); ready = true; on = true; dur = it.duration.coerceAtLeast(0) }
                    catch (_: IllegalStateException) { failed() }
                }
            }
            p.setOnInfoListener { player, what, _ ->
                if (held.mp === player && what == MediaPlayer.MEDIA_INFO_VIDEO_RENDERING_START) reportOpen(true)
                false
            }
            p.setOnCompletionListener { on = false; pos = dur }
            p.setOnErrorListener { _, _, _ -> failed(); true }
            p.prepareAsync()
        }.onFailure { failed() }
    }

    Box(modifier) {
        AndroidView(
            factory = { c ->
                TextureView(c).apply {
                    keepScreenOn = true
                    surfaceTextureListener = object : TextureView.SurfaceTextureListener {
                        override fun onSurfaceTextureAvailable(st: SurfaceTexture, width: Int, height: Int) { if (held.mp == null) start(st) }
                        override fun onSurfaceTextureSizeChanged(st: SurfaceTexture, width: Int, height: Int) {}
                        override fun onSurfaceTextureDestroyed(st: SurfaceTexture) = true
                        override fun onSurfaceTextureUpdated(st: SurfaceTexture) {}
                    }
                }
            },
            modifier = Modifier.fillMaxSize(),
        )
        fun toggle() {
            val p = held.mp?.takeIf { ready } ?: return
            runCatching {
                if (p.isPlaying) { p.pause(); on = false }
                else { if (dur > 0 && p.currentPosition >= dur - 200) p.seekTo(0); p.start(); on = true }
            }
        }
        // 点画面：播放 / 暂停（无障碍文案同按钮）
        Box(Modifier.fillMaxSize().clickable(enabled = ready, onClickLabel = tr(R.string.fc_pause)) { toggle() })
        if (!ready) CircularProgressIndicator(Modifier.size(28.dp).align(Alignment.Center), color = Color.White, strokeWidth = 2.dp)
        if (ready) Row(
            Modifier.align(Alignment.BottomCenter).fillMaxWidth().background(Color(0x66000000)).padding(start = 4.dp, end = 12.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            val desc = if (on) tr(R.string.fc_pause) else tr(R.string.fc_play_fmt, info.title)
            Box(Modifier.size(44.dp).clip(CircleShape).clickable(onClickLabel = desc) { toggle() }.semantics { contentDescription = desc }, contentAlignment = Alignment.Center) {
                Icon(if (on) FamiliarIcons.pause else FamiliarIcons.playFilled, null, tint = Color.White, modifier = Modifier.size(18.dp))
            }
            Slider(
                value = if (drag >= 0f) drag else pos.toFloat(), onValueChange = { drag = it },
                onValueChangeFinished = { held.mp?.seekTo(drag.toInt()); pos = drag.toInt(); drag = -1f },
                valueRange = 0f..dur.coerceAtLeast(1).toFloat(), enabled = dur > 0, modifier = Modifier.weight(1f),
                colors = SliderDefaults.colors(thumbColor = Color.White, activeTrackColor = Color.White, inactiveTrackColor = Color(0x55FFFFFF)),
            )
            Text(if (dur > 0) "${fmtTime(if (drag >= 0f) drag.toInt() else pos)} / ${fmtTime(dur)}" else fmtTime(pos), style = MuseType.caption, color = Color.White)
        }
    }
}

/** 「过程文件 N 个」：一行，点开才展开成原来的那一串文件卡，再点收起 */
@Composable
internal fun ProcessFold(
    items: List<Presentation>, count: Int, key: String, vm: ChatViewModel, onOpenArtifact: (String) -> Unit, onOpenSession: (String) -> Unit,
    host: ChatMsg, shape: androidx.compose.ui.graphics.Shape,
) {
    var open by androidx.compose.runtime.saveable.rememberSaveable(key) { mutableStateOf(false) }
    val state = tr(if (open) R.string.expanded else R.string.collapsed)
    Column(Modifier.fillMaxWidth(BUBBLE_MAX), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(shape).background(Muse.agentBubble)
                .clickable(role = androidx.compose.ui.semantics.Role.Button) { open = !open }
                .semantics(mergeDescendants = true) { stateDescription = state }
                .padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(tr(R.string.fc_process_files_fmt, count), style = MuseType.body, color = Muse.textSecondary, modifier = Modifier.weight(1f))
            Icon(FamiliarIcons.expand, null, tint = Muse.textTertiary, modifier = Modifier.size(16.dp).rotate(if (open) 180f else 0f))
        }
        if (open) items.forEach { p -> androidx.compose.runtime.key(p.id) { PresentationCard(p, vm, onOpenArtifact, onOpenSession, host = host) } }
    }
}
