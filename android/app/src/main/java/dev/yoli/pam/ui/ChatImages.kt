// 聊天里的图片（chat-messages E21、media-images）：image 卡、viewer=image 的文件卡（后缀在白名单里）、正文里 Core 地址的 markdown 图片。
// 单张按比例（夹 0.4–3，宽不超过气泡、高不超过 320dp，长图从顶部裁）；2–4 张两列方格；超过 4 张第 4 格盖 +N（黑 40%）；加载中呼吸骨架 + 转圈（单张另有一行文字）；失败「图片加载失败 · 重试」；
// 点任意一格打开整组全屏看图：左右滑（未放大时）、顶部“2 / 6”、双指缩放 / 双击 适应·2×、长图宽度铺满上下滚、宽图高度铺满左右滚、加载转圈、失败重试、分享 / 存相册 / 关闭。
// 解码走 ImageDecode（EXIF 转正、HEIC、动图、目标尺寸、内存缓存），下载走 FileTransfer（同一份缓存与鉴权），不加依赖。只接受 /v1/artifacts/{id}/file 与 /v1/files/{id} 地址。
package dev.yoli.pam.ui

import dev.yoli.pam.R
import dev.yoli.pam.tr

import android.graphics.drawable.AnimatedImageDrawable
import android.widget.ImageView
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.keyframes
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ShaderBrush
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import dev.yoli.pam.net.FileTransfer
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import java.io.File

data class ChatImage(val artifactId: String, val url: String, val name: String, val alt: String, val width: Int?, val height: Int?) {
    val info get() = FileTransfer.Info(artifactId, name, alt.ifBlank { name }, name.substringAfterLast('.', "png").lowercase(), FileTransfer.mimeOf(name.substringAfterLast('.', "png").lowercase()),
        0, url, "image", null, null, null, null)
    /** 保存 / 分享用的文件名：name 带后缀就用它，否则 Familiar-<时间>.<真实后缀>（media-images M4） */
    fun saveName(ext: String): String = if (Regex("\\.[A-Za-z0-9]{2,5}$").containsMatchIn(name)) name
        else "Familiar-" + java.text.SimpleDateFormat("yyyyMMdd-HHmmss", java.util.Locale.US).format(java.util.Date()) + "." + ext

    companion object {
        private val ART = Regex("^/v1/artifacts/([^/?#]+)/file")
        /** image 卡的 data.images[] */
        fun of(o: JsonObject): ChatImage? {
            val url = o.str("url") ?: return null
            val id = o.str("artifact_id") ?: ART.find(url)?.groupValues?.get(1) ?: return null
            return ChatImage(id, url, o.str("name") ?: id, o.str("alt") ?: "", o.long("width")?.toInt(), o.long("height")?.toInt())
        }
        /** viewer=image 的文件卡 */
        fun ofFile(d: JsonObject): ChatImage? {
            if (d.str("viewer") != "image") return null
            if (!ImageDecode.isChatImage(d.str("name") ?: d.str("path"))) return null // svg / tiff / 低版本 avif 照文件卡（media-images M3）
            val id = d.str("artifact_id") ?: return null
            return ChatImage(id, d.str("url") ?: "/v1/artifacts/$id/file", d.str("name") ?: id, d.str("title") ?: "", null, null)
        }
        private val FILE = Regex("^/v1/files/([^/?#]+)")
        /** 正文里的 ![alt](/v1/artifacts/…/file) 或 ![alt](/v1/files/…)（用户附件）：只认 Core 自己的地址；附件缓存键加 file: 前缀，不与产物撞 */
        fun ofMarkdown(alt: String, url: String): ChatImage? =
            ART.find(url)?.groupValues?.get(1)?.let { ChatImage(it, url, it, alt, null, null) }
                ?: FILE.find(url)?.groupValues?.get(1)?.let { ChatImage("file:$it", url.substringBefore('?') + "?inline=1", it, alt, null, null) }
    }
}


private fun cacheKey(img: ChatImage, spec: ImageDecode.Spec) = "${img.artifactId}|${img.url}|${spec.tag}"

/** 读屏标签：手机操作器的最后一屏用本地化文案（Core / 模型给的 alt 是英文「last screen」），其余用 alt，没有 alt 读「图片」 */
private fun imageAlt(img: ChatImage, phone: Boolean): String =
    if (phone) tr(R.string.img_phone_last_screen) else img.alt.ifBlank { tr(R.string.image) }

/** 认出 phone.use 落盘的最后一屏截图（Core 写到工作区 phone/<run_id>/last_screen.jpg）。纯函数，测试：PhoneLastScreenLabelTest */
object ImageLabel {
    private val ALTS = setOf("last screen", "phone last screen", "phone's last screen", "最后一屏", "手机最后一屏")
    private val FILE = Regex("(^|[/_-])last_screen\\.(jpe?g|png|webp)$", RegexOption.IGNORE_CASE)
    private val PATH = Regex("(^|/)phone/[^/]+/last_screen\\.(jpe?g|png|webp)$", RegexOption.IGNORE_CASE)

    fun isPhoneLastScreen(alt: String, name: String, url: String): Boolean =
        alt.trim().lowercase().replace('_', ' ') in ALTS || FILE.containsMatchIn(name.trim()) ||
            PATH.containsMatchIn(url.substringBefore('?').substringBefore('#'))
}

/** 下载并解码；n 变化时重试。返回 null = 还在加载，Result.failure = 失败。静态图先查内存缓存，滚回来不闪。
 *  同一张图已在下载（流式重组 / 列表回收时格子被重建）也要 join，否则新格子收不到结果一直停在加载中 */
@Composable
internal fun rememberPic(img: ChatImage, spec: ImageDecode.Spec, n: Int): Result<ImageDecode.Pic>? {
    val g = LocalGraph.current
    val still = LocalReduceMotion.current
    val key = cacheKey(img, spec)
    var r by remember(key, n) { mutableStateOf(ImageDecode.cached(key)?.let { Result.success(it) }) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(key, n) {
        if (r != null) return@LaunchedEffect
        FileTransfer.fetch(g, img.info, onError = { r = Result.failure(IllegalStateException()) }, join = true) { f ->
            scope.launch { r = withContext(Dispatchers.IO) { ImageDecode.decode(f, spec, still, key)?.let { Result.success(it) } ?: Result.failure(IllegalStateException()) } }
        }
    }
    return r
}

/** 动图（GIF / 动画 WebP）：ImageView 播放，离开组合时停 */
@Composable
private fun AnimatedPic(d: android.graphics.drawable.Drawable, crop: Boolean, desc: String, modifier: Modifier) {
    AndroidView(
        factory = { c -> ImageView(c).apply { scaleType = if (crop) ImageView.ScaleType.CENTER_CROP else ImageView.ScaleType.FIT_CENTER; contentDescription = desc } },
        update = { v -> if (v.drawable !== d) { v.setImageDrawable(d); (d as? AnimatedImageDrawable)?.start() } },
        onRelease = { (d as? AnimatedImageDrawable)?.stop() },
        modifier = modifier,
    )
}

/** 一组图片；shape 由调用方按分组角帽给（E06）；点任意一格打开整组 */
@Composable
fun ImageGrid(images: List<ChatImage>, caption: String? = null, shape: androidx.compose.ui.graphics.Shape = RoundedCornerShape(16.dp), modifier: Modifier = Modifier) {
    if (images.isEmpty()) return
    var view by remember { mutableStateOf<Int?>(null) }
    val shown = images.take(4)
    val more = images.size - shown.size
    Column(modifier) {
        if (shown.size == 1) ImageCell(shown[0], single = true, more = 0, onOpen = { view = 0 }, modifier = Modifier.clip(shape))
        else Column(Modifier.fillMaxWidth().clip(shape), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            shown.chunked(2).forEachIndexed { r, row ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                    row.forEachIndexed { c, im ->
                        val idx = r * 2 + c
                        ImageCell(im, single = false, more = if (idx == 3) more else 0, onOpen = { view = idx }, modifier = Modifier.weight(1f))
                    }
                    if (row.size == 1) Box(Modifier.weight(1f))
                }
            }
        }
        if (!caption.isNullOrBlank()) Text(caption, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(start = 6.dp, top = 4.dp))
    }
    view?.let { ImageViewer(images, it) { view = null } }
}

/** 加载骨架：与 web pulse 同节奏的明暗呼吸（1.4 s）；系统“移除动画”时静止 */
@Composable
private fun Modifier.breathing(): Modifier {
    if (LocalReduceMotion.current) return this
    val a by rememberInfiniteTransition(label = "skel").animateFloat(
        1f, 1f, infiniteRepeatable(keyframes { durationMillis = 1400; 0.25f at 0; 1f at 560; 0.25f at 1120; 0.25f at 1400 }), label = "skel-a")
    return this.graphicsLayer { alpha = a }
}

@Composable
private fun ImageCell(img: ChatImage, single: Boolean, more: Int, onOpen: () -> Unit, modifier: Modifier) {
    var n by remember { mutableIntStateOf(0) }
    val r = rememberPic(img, if (single) ImageDecode.Spec.single else ImageDecode.Spec.cell, n)
    val pic = r?.getOrNull()
    val raw = when {
        pic != null -> pic.ratio
        img.width != null && img.height != null && img.height > 0 -> img.width.toFloat() / img.height
        else -> 4f / 3f
    }
    val ratio = raw.coerceIn(0.4f, 3f)
    val phone = ImageLabel.isPhoneLastScreen(img.alt, img.name, img.url)
    val alt = imageAlt(img, phone)
    val m = if (single) modifier.widthIn(max = (320 * ratio).dp).fillMaxWidth().aspectRatio(ratio).heightIn(max = 320.dp) else modifier.aspectRatio(1f)
    Box(m, contentAlignment = Alignment.Center) {
        when {
            // 加载中：呼吸骨架上放转圈，单张另写一行在加载什么；读屏读「正在加载…」，不是只有一块灰
            r == null -> {
                val loading = tr(if (phone) R.string.img_loading_phone_last_screen else R.string.img_loading)
                Box(Modifier.fillMaxSize().breathing().background(Muse.agentBubble))
                Column(Modifier.semantics(mergeDescendants = true) { contentDescription = loading }.padding(12.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp, color = Muse.textTertiary)
                    if (single) Text(loading, style = MuseType.caption.copy(color = Muse.textSecondary), modifier = Modifier.padding(top = 8.dp))
                }
            }
            pic == null -> Box(Modifier.fillMaxSize().background(Muse.agentBubble), contentAlignment = Alignment.Center) {
                Text(
                    tr(if (phone) R.string.img_phone_last_screen_failed else R.string.image_failed_retry), style = MuseType.caption.copy(color = Muse.textSecondary),
                    textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                    modifier = Modifier.clickable(onClickLabel = tr(R.string.retry)) { n++ }.padding(12.dp),
                )
            }
            else -> {
                val open = Modifier.fillMaxSize().background(Muse.agentBubble).clickable(onClick = onOpen)
                // 长图从顶部裁（ImageDecode 已按比例裁好，这里再保底一次对齐）
                if (pic.anim != null) AnimatedPic(pic.anim, crop = true, desc = alt, modifier = open)
                else Image(pic.bmp!!, alt, open, contentScale = ContentScale.Crop, alignment = if (raw < 1f) Alignment.TopCenter else Alignment.Center)
                if (more > 0) Box(Modifier.fillMaxSize().background(Color(0x66000000)), contentAlignment = Alignment.Center) {
                    Text("+$more", style = MuseType.pageTitle.copy(color = Color.White))
                }
            }
        }
    }
}

/** 全屏看图（media-images M1 M2 M4）：一组图左右滑，从 start 开始；背景黑 94%；顶部居中计数；右上 分享 / 保存图片 / 关闭 */
@Composable
fun ImageViewer(images: List<ChatImage>, start: Int, onClose: () -> Unit) {
    if (images.isEmpty()) return
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    val pager = rememberPagerState(initialPage = start.coerceIn(0, images.lastIndex)) { images.size }
    val zoomed = remember { mutableStateMapOf<Int, Boolean>() }
    val many = images.size > 1
    fun withCurrent(act: suspend (ChatImage, File, String, String) -> Unit) {
        val img = images[pager.currentPage]
        FileTransfer.fetch(g, img.info, onError = { snack.show(tr(R.string.img_save_failed)) }) { f ->
            scope.launch { val (mime, ext) = withContext(Dispatchers.IO) { ImageDecode.sniff(f) }; act(img, f, mime, ext) }
        }
    }
    Dialog(onClose, DialogProperties(usePlatformDefaultWidth = false)) {
        Box(Modifier.fillMaxSize().background(Color(0xF0000000))) {
            HorizontalPager(pager, Modifier.fillMaxSize(), userScrollEnabled = zoomed[pager.currentPage] != true, key = { it }) { page ->
                ViewerPage(images[page]) { zoomed[page] = it }
            }
            if (many) {
                val a11y = tr(R.string.img_count_a11y_fmt, pager.currentPage + 1, images.size)
                Text(tr(R.string.img_count_fmt, pager.currentPage + 1, images.size), style = MuseType.caption.copy(color = Color.White),
                    modifier = Modifier.align(Alignment.TopCenter).statusBarsPadding().padding(top = 20.dp)
                        .semantics {
                            contentDescription = a11y; liveRegion = LiveRegionMode.Polite
                            customActions = listOf(
                                CustomAccessibilityAction(tr(R.string.img_prev)) { scope.launch { pager.animateScrollToPage((pager.currentPage - 1).coerceAtLeast(0)) }; true },
                                CustomAccessibilityAction(tr(R.string.img_next)) { scope.launch { pager.animateScrollToPage((pager.currentPage + 1).coerceAtMost(images.lastIndex)) }; true },
                            )
                        })
            }
            Row(Modifier.align(Alignment.TopEnd).statusBarsPadding().padding(8.dp)) {
                IconButton({ withCurrent { img, f, mime, ext ->
                    runCatching { FileTransfer.share(ctx, f, mime, tr(R.string.img_share_title)) }.onFailure { snack.show(tr(R.string.img_save_failed)) }
                } }) { Icon(FamiliarIcons.share, tr(R.string.img_share), tint = Color.White) }
                IconButton({ withCurrent { img, f, mime, ext ->
                    runCatching { FileTransfer.saveToPictures(ctx, f, img.saveName(ext), mime) }
                        .onSuccess { snack.show(tr(R.string.img_saved_photos)) }.onFailure { snack.show(tr(R.string.img_save_failed)) }
                } }) { Icon(FamiliarIcons.down, tr(R.string.save_image), tint = Color.White) }
                IconButton(onClose) { Icon(FamiliarIcons.close, tr(R.string.close), tint = Color.White) }
            }
        }
    }
}

/** 查看器里的一张：先拿网格已解出的小图垫底，再换成大图；加载中白色转圈，失败白字可重试。
 *  比例 < 0.5 的长图宽度铺满、上下滚；> 2.5 的宽图高度铺满、左右滚（滚到头再滑给翻页）；其余适应屏幕，可缩放 */
@Composable
private fun ViewerPage(img: ChatImage, onZoom: (Boolean) -> Unit) {
    val screenW = with(LocalDensity.current) { LocalConfiguration.current.screenWidthDp.dp.roundToPx() }
    var n by remember { mutableIntStateOf(0) }
    val r = rememberPic(img, ImageDecode.Spec.viewer(screenW), n)
    val pic = r?.getOrNull()
    val ph = remember(img) { ImageDecode.cached(cacheKey(img, ImageDecode.Spec.single)) ?: ImageDecode.cached(cacheKey(img, ImageDecode.Spec.cell)) }
    val alt = imageAlt(img, ImageLabel.isPhoneLastScreen(img.alt, img.name, img.url))
    val scale = remember { mutableStateOf(1f) }
    val offset = remember { mutableStateOf(Offset.Zero) }
    LaunchedEffect(scale.value > 1f) { onZoom(scale.value > 1f) }
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        when {
            pic?.anim != null -> AnimatedPic(pic.anim, crop = false, desc = alt, modifier = Modifier.fillMaxSize())
            pic?.bmp != null && pic.ratio < 0.5f -> Image(pic.bmp, alt, Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).aspectRatio(pic.ratio).checker(pic), contentScale = ContentScale.FillWidth)
            pic?.bmp != null && pic.ratio > 2.5f -> Image(pic.bmp, alt, Modifier.fillMaxHeight().horizontalScroll(rememberScrollState()).aspectRatio(pic.ratio).checker(pic), contentScale = ContentScale.FillHeight)
            pic?.bmp != null -> Image(pic.bmp, alt, Modifier.fillMaxSize().pinchZoom(scale, offset).checker(pic), contentScale = ContentScale.Fit)
            r == null && ph?.bmp != null -> Image(ph.bmp, alt, Modifier.fillMaxSize(), contentScale = ContentScale.Fit)
        }
        when {
            r == null -> CircularProgressIndicator(color = Color.White, strokeWidth = 3.dp, modifier = Modifier.size(28.dp).semantics { contentDescription = tr(R.string.loading) })
            pic == null -> Text(tr(R.string.image_failed_retry), style = MuseType.body.copy(color = Color.White),
                modifier = Modifier.clickable(onClickLabel = tr(R.string.retry)) { n++ }.padding(16.dp))
        }
    }
}

/** 带透明的图在查看器里垫棋盘格（与 web 同：#d9d9d9 / 白，8px 一格）：黑线稿在 94% 黑底上看得见。自定，Muse 未取证；不透明图不画 */
private val checkerBrush: ShaderBrush by lazy {
    val b = android.graphics.Bitmap.createBitmap(2, 2, android.graphics.Bitmap.Config.ARGB_8888)
    b.setPixel(0, 0, 0xFFD9D9D9.toInt()); b.setPixel(1, 1, 0xFFD9D9D9.toInt()); b.setPixel(1, 0, -1); b.setPixel(0, 1, -1)
    val sh = android.graphics.BitmapShader(b, android.graphics.Shader.TileMode.REPEAT, android.graphics.Shader.TileMode.REPEAT)
    object : ShaderBrush() { override fun createShader(size: Size): android.graphics.Shader = sh }
}

private fun Modifier.checker(pic: ImageDecode.Pic): Modifier =
    if (pic.bmp?.hasAlpha != true) this else drawBehind {
        // 只铺在图片实际所占的区域（Fit 后的矩形），不铺满整屏
        val r = pic.ratio
        val w = if (size.width / size.height > r) size.height * r else size.width
        val h = w / r
        val left = (size.width - w) / 2f; val top = (size.height - h) / 2f
        val cell = 8.dp.toPx()
        drawContext.canvas.save()
        drawContext.canvas.translate(left, top)
        drawContext.canvas.scale(cell, cell)
        drawRect(checkerBrush, size = Size(w / cell, h / cell))
        drawContext.canvas.restore()
    }
