// 灵感演示录屏预览页（灵感弹层「看演示」推入）；由父层提供数据与已授权媒体 URL。
// Compose 页面复用 Muse 组件；原生 ImageDecoder 播放 GIF / 动画 WebP，无新增依赖。
// 不猜 Core API；添加不运行，录屏仅点击加载，暂停、后台及离页停止动画。
package dev.yoli.pam.ui

import android.graphics.ImageDecoder
import android.graphics.drawable.Animatable2
import android.graphics.drawable.AnimatedImageDrawable
import android.graphics.drawable.Drawable
import android.widget.ImageView
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import dev.yoli.pam.R
import dev.yoli.pam.tr
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.nio.ByteBuffer

/** Independent UI input. The parent owns catalog mapping, auth, persistence and navigation. */
data class InspirationDetailData(
    val id: String,
    val name: String,
    val summary: String,
    val category: String,
    val inputs: List<String>,
    val outputs: List<String>,
    val prerequisites: List<String>,
    val sources: List<String>,
    val limitations: List<String>,
    val added: Boolean,
    val enabled: Boolean,
    val mediaUrl: String?,
    /** 历史示意录屏（recording_kind=illustrative），不是本版本真实运行；预览页标「示意」 */
    val mediaIllustrative: Boolean = false,
    /** 同 InspirationCard.canRun：entry.actions.run_demo */
    val canRun: Boolean = false,
)

@Composable
private fun InspirationFields(title: String, values: List<String>) {
    val entries = values.filter { it.isNotBlank() }
    if (entries.isEmpty()) return
    MuseCard {
        Text(title, style = MuseType.cardTitle, modifier = Modifier.semantics { heading() })
        Column(Modifier.padding(top = MuseSpacing.sm), verticalArrangement = Arrangement.spacedBy(MuseSpacing.sm)) {
            entries.forEach { Text(it, style = MuseType.list, color = Muse.textSecondary) }
        }
    }
}

/** Only the parent-provided authorized asset URL is loaded; no API paths or auth headers are inferred.
 * Supports actual GIF / animated WebP. Other media is explicitly unavailable rather than simulated.
 */
@Composable
fun InspirationShow(data: InspirationDetailData, onBack: () -> Unit) {
    val url = data.mediaUrl?.takeIf { it.isNotBlank() }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var attempt by remember(data.id, url) { mutableIntStateOf(0) }
    var loading by remember(data.id, url) { mutableStateOf(false) }
    var playing by remember(data.id, url) { mutableStateOf(false) }
    var requestedPlayback by remember(data.id, url) { mutableStateOf(false) }
    var drawable by remember(data.id, url) { mutableStateOf<AnimatedImageDrawable?>(null) }
    var failed by remember(data.id, url) { mutableStateOf(false) }
    // Dedicated asset transport: don't forward Core credentials, follow redirects, or load third-party resources.
    val client = LocalGraph.current.http
    val assetClient = remember(client) { client.newBuilder().followRedirects(false).followSslRedirects(false).build() }
    val call = remember(data.id, url, attempt) {
        if (attempt > 0) url?.toHttpUrlOrNull()?.let { assetClient.newCall(Request.Builder().url(it).build()).also { call -> call.timeout().timeout(30, java.util.concurrent.TimeUnit.SECONDS) } } else null
    }
    DisposableEffect(call) { onDispose { call?.cancel() } }
    LaunchedEffect(call, attempt) {
        if (attempt == 0) return@LaunchedEffect
        loading = true
        failed = false
        try {
            val decoded = withContext(Dispatchers.IO) {
                requireNotNull(call).execute().use { response ->
                    check(response.isSuccessful)
                    val body = requireNotNull(response.body)
                    val mime = body.contentType()?.let { "${it.type}/${it.subtype}" }
                    check(mime == "image/gif" || mime == "image/webp" || mime == "application/octet-stream" || mime == null)
                    // Bound one downloaded recording; do not retain unbounded compressed media in memory.
                    val limit = 16L * 1024 * 1024
                    check(body.contentLength() <= limit)
                    val source = body.source()
                    source.request(limit + 1)
                    check(source.buffer.size <= limit)
                    val bytes = source.readByteArray()
                    val image = ImageDecoder.decodeDrawable(ImageDecoder.createSource(ByteBuffer.wrap(bytes))) { decoder, info, _ ->
                        val largest = maxOf(info.size.width, info.size.height)
                        if (largest > 1440) decoder.setTargetSize(
                            (info.size.width * 1440L / largest).toInt().coerceAtLeast(1),
                            (info.size.height * 1440L / largest).toInt().coerceAtLeast(1),
                        )
                    }
                    check(image is AnimatedImageDrawable)
                    image
                }
            }
            drawable = decoded
            // Opening / resuming the page never starts playback without the explicit play action.
            playing = requestedPlayback && lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            failed = true
        } finally {
            loading = false
        }
    }
    DisposableEffect(drawable, lifecycle) {
        val image = drawable
        val end = object : Animatable2.AnimationCallback() {
            override fun onAnimationEnd(drawable: Drawable?) { playing = false }
        }
        image?.registerAnimationCallback(end)
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE || event == Lifecycle.Event.ON_STOP) {
                image?.stop()
                requestedPlayback = false
                playing = false
            }
        }
        lifecycle.addObserver(observer)
        onDispose {
            lifecycle.removeObserver(observer)
            image?.unregisterAnimationCallback(end)
            image?.stop()
        }
    }
    LaunchedEffect(drawable, playing) {
        if (playing) drawable?.start() else drawable?.stop()
    }
    val close = { drawable?.stop(); playing = false; onBack() }
    Column(Modifier.fillMaxSize().background(Muse.bg)) {
        SubHead(dev.yoli.pam.tr(dev.yoli.pam.R.string.insp_show_demo), close)
        Column(
            Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).navigationBarsPadding(),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Column(
                Modifier.widthIn(max = MuseType.CONTENT_MAX_DP.dp).fillMaxWidth().padding(MuseSpacing.xl),
                verticalArrangement = Arrangement.spacedBy(MuseSpacing.lg),
            ) {
                Text(data.name, style = MuseType.pageTitle, modifier = Modifier.semantics { heading() })
                if (data.mediaIllustrative) Text(tr(R.string.insp_illustrative), style = MuseType.caption.copy(color = Muse.textSecondary))
                Box(
                    Modifier.fillMaxWidth().heightIn(min = 240.dp).clip(Squircle24).background(Muse.fill),
                    contentAlignment = Alignment.Center,
                ) {
                    val image = drawable
                    if (image != null) AndroidView(
                        factory = { context -> ImageView(context).apply { scaleType = ImageView.ScaleType.FIT_CENTER } },
                        modifier = Modifier.fillMaxWidth().heightIn(min = 240.dp, max = 420.dp),
                        onRelease = { it.setImageDrawable(null) },
                        update = { it.setImageDrawable(image); it.contentDescription = data.name },
                    ) else if (loading) LoadingDots(label = tr(R.string.insp_rec_loading), alignment = Alignment.Center)
                    else Column(Modifier.padding(MuseSpacing.xxl), verticalArrangement = Arrangement.spacedBy(MuseSpacing.sm)) {
                        Text(
                            when {
                                url == null || failed -> tr(R.string.insp_rec_unplayable)
                                else -> tr(R.string.insp_rec_tap_play)
                            }, style = MuseType.cardTitle,
                        )
                        if (failed) Text(tr(R.string.insp_rec_failed_hint), style = MuseType.caption, color = Muse.textSecondary)
                    }
                }
                Pill(
                    if (loading) tr(R.string.insp_rec_loading)
                    else if (playing) tr(R.string.insp_pause)
                    else if (failed) tr(R.string.insp_reload)
                    else tr(R.string.insp_play),
                    onClick = {
                        if (drawable != null) playing = !playing
                        else { requestedPlayback = true; attempt++ }
                    },
                    modifier = Modifier.fillMaxWidth(), kind = PillKind.Primary, enabled = url != null && !loading,
                )
                InspirationFields(tr(R.string.insp_rec_sources), data.sources)
                InspirationFields(tr(R.string.insp_rec_limits), data.limitations)
                Pill(tr(R.string.insp_close_preview), close, Modifier.fillMaxWidth())
            }
        }
    }
}
