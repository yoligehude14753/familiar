// 扫码加入（user journey 6.2 / 6.3，proto/CONTRACT.md「扫码加入」）：电脑设备页「添加手机」出的二维码 / 链接 `familiar://join#…`。
// JoinEntry：确认码页和首次连不上页下面的「扫码加入」按钮 + 失败提示；JoinDialog：打开就是相机实时取景、连续自动识别（扫到即加入，不用点拍照），
// 取景页底部四键 [相册][手电筒（有闪光灯时）][粘贴链接][取消]、点按对焦、扫描框、15 秒没认到提示「还可以粘贴链接」；
// 相册用系统照片选择器（PickVisualMedia，ImageOnly：Android 11+ 只交出选中的那一张，零存储权限；旧系统契约自己回退 ACTION_OPEN_DOCUMENT），
// 选图后后台协程缩到长边 ≤1600px 再交给同一套 QrFrame.decodeRgb → ScanPolicy.classify，认不出就留在扫码页轻提示，不强退。
// 没授权相机时先申请，被拒给「去设置」+ 从相册选 + 粘贴；相机打不开退回「从相册选二维码」+「粘贴链接」+「拍照识别」+ 手填。
// 解码用 zxing core（已有依赖，消息频道二维码只用了编码这头；逐帧逻辑在 QrFrame.kt、相机在 QrCamera.kt）；认出来交给 Graph.join()，之后按链接里的名册和公钥连、hello 带配对令牌，不走 6 位码。
package dev.yoli.pam.ui

import android.content.ClipboardManager
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.Manifest
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import android.os.SystemClock
import android.view.HapticFeedbackConstants
import android.view.TextureView
import android.graphics.SurfaceTexture
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.google.zxing.PlanarYUVLuminanceSource
import dev.yoli.pam.R
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.net.JoinLink
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

/** 拍照退路（相机实时取景打不开时）：照片里认二维码。
 *  以前把照片缩到长边 ≤1600——4000 像素宽的照片只能按 1/4 缩成 ~1000px，90 多格的加入二维码一格不到 3 像素，认不出；
 *  现在长边 ≤4200 一律原尺寸认，更大的照片才按 2 的幂缩到不超过 4200。 */
object PhotoDecode {
    const val MAX_LONG_EDGE = 4200
    fun sampleFor(w: Int, h: Int): Int { var s = 1; while (maxOf(w, h) / s > MAX_LONG_EDGE) s *= 2; return s }
}

internal suspend fun decodeQrFile(f: File): String? = withContext(Dispatchers.Default) {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }.also { BitmapFactory.decodeFile(f.path, it) }
    val opts = BitmapFactory.Options().apply { inSampleSize = PhotoDecode.sampleFor(bounds.outWidth, bounds.outHeight); inPreferredConfig = Bitmap.Config.RGB_565 }
    val bmp = BitmapFactory.decodeFile(f.path, opts) ?: return@withContext null
    try { decodeQr(bmp) } finally { bmp.recycle() }
}

/** 二维码照片里有加入令牌：用完 / 取消 / 对话框关掉都要删；文件不存在也不报错 */
internal fun discardQrPhoto(f: File) { runCatching { f.delete() } }

/** 位图 → 亮度（分条取像素，不一次开出 w×h 的 Int 数组）→ 同一套解码（原图 + 反色，TRY_HARDER，只认 QR） */
internal fun decodeQr(bmp: Bitmap): String? {
    val w = bmp.width; val h = bmp.height
    val lum = ByteArray(w * h)
    val band = 64; val row = IntArray(w * band)
    var y = 0
    while (y < h) {
        val n = minOf(band, h - y)
        bmp.getPixels(row, 0, w, 0, y, w, n)
        for (i in 0 until w * n) { val p = row[i]; lum[y * w + i] = (((p shr 16 and 255) * 306 + (p shr 8 and 255) * 601 + (p and 255) * 117) shr 10).toByte() }
        y += n
    }
    return QrFrame.decodeLuma(lum, w, h)
}

/** 相册选图的解码尺寸：长边 ≤1600px。整张 4000 万像素的原图一次性读成 Bitmap + 像素数组会 OOM；
 *  1600px 上二维码一格仍有 3 像素以上（93 模块的加入码 ≈ 280px 就够认），够用且稳。 */
object AlbumDecode {
    const val MAX_LONG_EDGE = 1600
    /** 按 2 的幂缩到长边不超过 [MAX_LONG_EDGE]（BitmapFactory.inSampleSize 只认 2 的幂） */
    fun sampleFor(w: Int, h: Int): Int { var s = 1; while (maxOf(w, h) / s > MAX_LONG_EDGE) s *= 2; return s }
}

/** 相册选图的解码结果（P2-6）：「图读不出来」与「图里没码」是两件事——原来都返回 null，
 *  界面只能一律说「没认出二维码」，图本身打不开（HEIC、动图、损坏文件）时用户会一直换图重试。 */
internal sealed interface QrAlbum {
    /** 图读出来了，也认到了码（载荷对不对由 ScanPolicy.classify 再判） */
    data class Hit(val text: String) : QrAlbum
    /** 图能读，但里面没有二维码 */
    data object NoCode : QrAlbum
    /** 图读不出来：不是图片 / 流打不开 / 尺寸为 0 */
    data object Unreadable : QrAlbum

    /** 交给 [ScanPolicy.classify] 的那段字：只有 [Hit] 有 */
    val textOrNull: String? get() = (this as? Hit)?.text
}

/** 相册选出来的图片 → 认码：先只读尺寸，再按 2 的幂缩小解码，取亮度交给 [QrFrame.decodeLuma]（和相机帧、拍照同一套二值化 + 反色）。
 *  走 content:// 流，不需要存储权限；读不到 / 不是图片返回 [QrAlbum.Unreadable]（不抛）。
 *  取像素走 [decodeQr] 的**分条**实现：原来整张图开一个 w×h 的 IntArray（1600² ≈ 10 MB 的 int + 6 MB 的亮度），
 *  峰值 ~18 MB，低内存机型上会掉到解码失败；现在只有一条 64 行高的行缓冲，剩下的只有 w×h 的亮度数组。 */
internal suspend fun decodeQrUri(ctx: Context, uri: Uri): QrAlbum = withContext(Dispatchers.Default) {
    val cr = ctx.contentResolver
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    runCatching { cr.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, bounds) } }
    if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return@withContext QrAlbum.Unreadable
    val opts = BitmapFactory.Options().apply {
        inSampleSize = AlbumDecode.sampleFor(bounds.outWidth, bounds.outHeight)
        inPreferredConfig = Bitmap.Config.RGB_565
    }
    val bmp = runCatching { cr.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, opts) } }.getOrNull()
        ?: return@withContext QrAlbum.Unreadable
    try {
        if (bmp.width <= 0 || bmp.height <= 0) QrAlbum.Unreadable
        else decodeQr(bmp)?.let { QrAlbum.Hit(it) } ?: QrAlbum.NoCode
    } finally { bmp.recycle() }
}

// 扫码加入的两句专属文案（P0-2 的 node_taken、P2 的「有链接但不是本版本认的」）在资源里：
//   `join_node_taken` / `join_clip_not_ours` —— main/res/values（中文）与 global/res/values（英文，整份覆盖档）各一份，
//   调用点直接 tr(...)，本文件不再留任何中英字面量和语言判断（原来那张私有英文表已删）。

/** 剪贴板里那段字是什么：空 / 有链接但不是我们认的 scheme / 我们的加入链接（clipNote 用它选文案） */
internal enum class ClipKind { None, NotOurScheme, Join }

/** 粘贴进来的那段字怎么归类：算力链接（手机不消费）/ 我们的加入链接 / 有链接但不是本版本认的 / 空 */
internal enum class PasteKindOf { Compute, Join, NotOurs, Empty }

internal fun pasteKindOf(text: String?): PasteKindOf {
    val s = text.orEmpty()
    if (s.isBlank()) return PasteKindOf.Empty
    if (ShareCode.fromLink(s) != null) return PasteKindOf.Compute
    // 契约 4 第 4 条：整段粘贴的就是 16 位裸口令，也算算力链接（手机端只提示回电脑打开）
    if (ShareCode.bare(s) != null) return PasteKindOf.Compute
    if (JoinLink.find(s) != null) return PasteKindOf.Join
    return if (JoinLink.looksLikeJoinLink(s)) PasteKindOf.NotOurs else PasteKindOf.Empty
}

/** 「粘贴链接」按钮给出的那一行提示（三种结果各说一句） */
internal fun clipNote(k: ClipKind): String = when (k) {
    ClipKind.None -> tr(R.string.join_clip_empty)
    ClipKind.NotOurScheme -> tr(R.string.join_clip_not_ours)   // 有链接但不是本版本认的 scheme（旧包 / 另一个渠道）
    ClipKind.Join -> tr(R.string.join_bad_link)   // 形状对、载荷坏了（截断 / 版本不对 / 公钥不是 32 字节）
}

/** 「扫码或粘贴加入链接」入口：按钮 + 上一次失败的一行提示（Graph.joinError）。放在首屏 / 连不上页 / 已移除页的 PageState.extra 里。
 *  onActed：加入已经交给连接循环、对话框关掉之后回调（连不上页借它回到「连接中」）。 */
@Composable
fun JoinEntry(modifier: Modifier = Modifier, kind: PillKind = PillKind.Primary, enabled: Boolean = true, onActed: () -> Unit = {}) {
    val g = LocalGraph.current
    val err by g.joinError.collectAsStateWithLifecycle()
    val code by g.joinErrorCode.collectAsStateWithLifecycle()
    var open by remember { mutableStateOf(false) }
    Column(modifier.padding(top = 16.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        if (err != null) Text(err!!, style = MuseType.caption.copy(color = Muse.destructive))
        // 上一次加入失败后怎么脱困（P1-3）：node_taken 只有「换新设备标识」有用（Core 没消费这条一次性令牌，
        // 占着名额的是这台设备现在的 node_id，同一个 node_id 再试多少次都是同一个结论）；
        // 只有仍可用的链接才重放。过期、已用的链接请从下方重新扫码或粘贴。
        if (err != null && g.lastJoinLink != null) {
            val nodeTaken = code == dev.yoli.pam.JOIN_NODE_TAKEN
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                if (nodeTaken) Pill(tr(R.string.fo_join_new_node), { if (!g.retryJoinWithNewNode()) open = true }, compact = true, enabled = enabled, kind = PillKind.Primary)
                Pill(tr(R.string.fo_join_retry), { if (!g.retryJoin()) open = true }, compact = true, enabled = enabled,
                    kind = if (nodeTaken) PillKind.Ghost else PillKind.Primary)
            }
        }
        Pill(tr(R.string.join_scan), { open = true }, kind = kind, enabled = enabled)
    }
    if (open) JoinDialog { open = false; onActed() }
}

/** [body]：说明文字；默认讲电脑设备页的二维码，「接上我的服务器」页传服务器终端里那个二维码的说明 */
@Composable
fun JoinDialog(body: String = tr(R.string.join_body), onCompute: ((String) -> Unit)? = null, onClose: () -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val hasCamera = remember { ctx.packageManager.hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY) }
    fun has() = androidx.core.content.ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
    var granted by remember { mutableStateOf(has()) }
    var asked by remember { mutableStateOf(false) }
    var manual by remember { mutableStateOf(false) }          // 用户点了「粘贴链接」或相机失败：退到粘贴 / 手填页
    var camError by remember { mutableStateOf<String?>(null) }
    var status by remember { mutableStateOf<String?>(null) }
    var albumBusy by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val permission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        granted = ok; asked = true
        AppLog.i("Scan", "相机授权结果：${if (ok) "已允许" else "被拒（给相册 / 粘贴退路）"}")
    }
    /** 认到算力口令且上头有接手方（首屏的「发给电脑」卡）：交出去并关掉扫码页。返回 true = 已经交出去 */
    fun handOffCompute(raw: String?): Boolean {
        val cb = onCompute ?: return false
        val code = ShareCode.fromLink(raw) ?: ShareCode.bare(raw) ?: return false
        AppLog.i("Scan", "认到算力口令，交给「发给电脑」卡")
        cb(code); onClose(); return true
    }
    /** 剪贴板里那段字按四种结果分开说（取景页、等待授权页共用）：算力链接回电脑打开 / 加入链接直接连 / 不是本版本认的 / 剪贴板空 */
    fun pasteClip() {
        val clip = (ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).primaryClip?.getItemAt(0)?.coerceToText(ctx)?.toString()
        AppLog.i("Scan", "点了「粘贴链接」")
        if (handOffCompute(clip)) return
        when (pasteKindOf(clip)) {
            PasteKindOf.Compute -> { status = tr(R.string.join_compute_on_computer); manual = true }
            PasteKindOf.Join -> { val found = JoinLink.find(clip); if (found != null && g.join(found)) onClose() else { status = clipNote(ClipKind.Join); manual = true } }
            PasteKindOf.NotOurs -> { status = clipNote(ClipKind.NotOurScheme); manual = true }
            PasteKindOf.Empty -> { status = clipNote(ClipKind.None); manual = true }
        }
    }
    // 相册选二维码（不在一级菜单，只在扫码页里）：PickVisualMedia + ImageOnly。
    // Android 11+ 走系统照片选择器，只把用户选中的那一张交给 App（零存储权限）；旧系统由这个契约自己回退到 ACTION_OPEN_DOCUMENT，同样不要读存储权限。
    // 选完在后台协程里解码，认不出就留在扫码页写一句轻提示（不强退）；认出来和相机扫到走同一条 ScanPolicy.classify → Graph.join。
    val album = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult   // 用户自己取消了，什么都不做
        albumBusy = true; status = tr(R.string.join_decoding)
        scope.launch {
            // 「图读不出来」与「图里没码」分开说（P2-6）：前者换张 JPG / PNG，后者换一张更清楚的二维码图
            val res = runCatching { decodeQrUri(ctx, uri) }.getOrElse { QrAlbum.Unreadable }
            val text = res.textOrNull   // 只有认得出来时才有字；「读不出来」与「没码」靠 res 自己区分
            albumBusy = false
            when (val hit = ScanPolicy.classify(text)) {
                is ScanPolicy.Hit.Join -> { if (g.join(hit.link)) onClose() else status = tr(R.string.join_bad_link) }
                ScanPolicy.Hit.Compute -> if (!handOffCompute(text)) status = tr(R.string.join_compute_on_computer)
                ScanPolicy.Hit.Foreign -> status = if (res == QrAlbum.Unreadable) tr(R.string.join_album_no_image) else tr(R.string.join_album_no_qr)
            }
        }
    }
    fun pickAlbum() {
        runCatching { album.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)) }
            .onFailure { status = tr(R.string.join_album_failed) }   // 没有照片选择器的怪系统：说一句，别静默
    }
    val entry = ScanPolicy.entry(hasCamera, granted, asked)
    LaunchedEffect(entry) {
        // 关键步骤留一行日志（只有状态名，不含任何内容）：点了「扫码加入」却没反应时能查到底停在哪一步
        AppLog.i("Scan", "扫码页状态：$entry（有相机=$hasCamera 已授权=$granted 问过=$asked 手贴=$manual 相机失败=${camError != null}）")
        if (entry == ScanPolicy.Entry.AskPermission) runCatching { permission.launch(Manifest.permission.CAMERA) }.onFailure { asked = true; AppLog.w("Scan", "系统授权框没弹出来") }
    }
    when {
        // 系统授权框在上面，等它回来：这一页不能是空的（原来就是空 `{}`，屏幕上什么都没有，看着像点了没反应）
        entry == ScanPolicy.Entry.AskPermission -> AskPermissionSheet(body, status, albumBusy, onPaste = ::pasteClip, onAlbum = ::pickAlbum, onClose = onClose)
        entry == ScanPolicy.Entry.Scan && !manual && camError == null ->
            ScanSheet(body, onClose, onAlbum = ::pickAlbum, albumBusy = albumBusy, note = status,
                onPaste = ::pasteClip, onCompute = onCompute,
                onCameraFailed = { camError = tr(R.string.join_cam_failed) })   // 具体原因 QrCamera 已写进 AppLog；给用户看的是本语言的一句话
        else -> JoinFallback(body, onClose, entry, joinFallbackNote(status, camError), canRescan = entry == ScanPolicy.Entry.Scan,
            onAlbum = ::pickAlbum, albumBusy = albumBusy,
            onRescan = { camError = null; status = null; manual = false },
            onSettings = { runCatching { ctx.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + ctx.packageName)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } })
    }
    // 从系统设置回来（可能刚打开了相机权限）：重新检查
    val owner = androidx.lifecycle.compose.LocalLifecycleOwner.current
    androidx.compose.runtime.DisposableEffect(owner) {
        val ob = androidx.lifecycle.LifecycleEventObserver { _, e -> if (e == androidx.lifecycle.Lifecycle.Event.ON_RESUME) { val now = has(); if (now && !granted) { granted = true; manual = false; camError = null } } }
        owner.lifecycle.addObserver(ob); onDispose { owner.lifecycle.removeObserver(ob) }
    }
}

/** 等系统授权框回来时的这一页（BUG-20）：原来这里是空 `{}`——点「扫码加入」后屏幕上什么都不出现，看着像按钮没反应。
 *  现在说清「正在等系统的相机授权」，并给两条不用相机的退路：[从相册选二维码]、[粘贴链接]，再给[取消]。 */
@Composable
private fun AskPermissionSheet(body: String, note: String?, albumBusy: Boolean,
                               onPaste: () -> Unit, onAlbum: () -> Unit, onClose: () -> Unit) {
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(tr(R.string.join_title), style = MuseType.cardTitle) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(body, style = MuseType.body, color = Muse.textSecondary)
                // 系统授权框在对话框上面，App 这边必须自己说一句在等什么，否则用户只看到一层变暗
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    CircularProgressIndicator(Modifier.size(14.dp), strokeWidth = 1.5.dp, color = Muse.accent)
                    Text(bilingual("正在等系统的相机授权…没弹出来就用下面两条", "Waiting for the system camera permission… use the options below if no dialog shows"),
                        style = MuseType.body, color = Muse.text)
                }
                note?.let { Text(it, style = MuseType.caption.copy(color = Muse.textSecondary)) }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Pill(tr(R.string.join_album_pick), onAlbum, enabled = !albumBusy, compact = true)
                    Pill(tr(R.string.join_paste), onPaste, enabled = !albumBusy, compact = true, kind = PillKind.Primary)
                }
            }
        },
        confirmButton = { TextButton(onClick = onClose) { Text(tr(R.string.cancel)) } },
    )
}

/** 全屏实时取景：连续认二维码，认到「我们的加入链接」就自动加入并关闭。
 *  底部四键 [相册][手电筒（有闪光灯时）][粘贴链接][取消]：相册不在任何一级菜单，只在扫码页里出现。 */
@Composable
private fun ScanSheet(body: String, onClose: () -> Unit, onAlbum: () -> Unit, albumBusy: Boolean, note: String?,
                      onPaste: () -> Unit, onCameraFailed: (String) -> Unit, onCompute: ((String) -> Unit)? = null) {
    val g = LocalGraph.current
    val view = LocalView.current
    var tv by remember { mutableStateOf<TextureView?>(null) }
    var torchOk by remember { mutableStateOf(false) }
    var torchOn by remember { mutableStateOf(false) }
    val startedAt = remember { android.os.SystemClock.elapsedRealtime() }
    val foreignAt = remember { java.util.concurrent.atomic.AtomicLong(0L) }
    val computeAt = remember { java.util.concurrent.atomic.AtomicLong(0L) }
    val cam = remember { mutableStateOf<QrCamera?>(null) }
    // 500 ms 的计时不再放在这里（原来由它驱动的 tick 会让整个取景页——相机预览容器、扫描框、四个按钮——每 500 ms 重组一遍）；
    // 计时挪进下面独立的 ScanHintLine，只有那一行字重组（P2-10）。
    androidx.compose.runtime.DisposableEffect(Unit) { onDispose { cam.value?.close() } }
    // 相机只在取景页看得见时开着：切到后台 / 锁屏（ON_STOP）就关，回来（ON_START）用还在的预览面重开，接着认。
    // 不能只靠 onSurfaceTextureDestroyed：Activity 停下时取景视图没有离开窗口，预览面不销毁，这个回调不会来，相机会一直开到被系统收走。
    val owner = androidx.lifecycle.compose.LocalLifecycleOwner.current
    androidx.compose.runtime.DisposableEffect(owner) {
        val ob = androidx.lifecycle.LifecycleEventObserver { _, e ->
            when (e) {
                androidx.lifecycle.Lifecycle.Event.ON_STOP -> cam.value?.close()
                androidx.lifecycle.Lifecycle.Event.ON_START -> tv?.surfaceTexture?.let { st -> cam.value?.open(st) }   // 预览面还没好时由 onSurfaceTextureAvailable 打开；open 重复调用无害
                else -> {}
            }
        }
        owner.lifecycle.addObserver(ob); onDispose { owner.lifecycle.removeObserver(ob) }
    }
    Dialog(onDismissRequest = onClose, properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false)) {
        Box(Modifier.fillMaxSize().background(Color.Black)) {
            AndroidView(modifier = Modifier.fillMaxSize().pointerInput(Unit) { detectTapGestures { o -> cam.value?.focusAt(o.x / size.width, o.y / size.height) } }, factory = { c ->
                TextureView(c).also { t ->
                    tv = t
                    val qc = QrCamera(c, t, onText = { text ->
                        when (val hit = ScanPolicy.classify(text)) {
                            // 只有 g.join() 返回真（链接被接受）才永久停在这张码上：链接载荷坏了被拒时必须接着扫下一张，
                            // 否则 done 一置真，用户举着另一张码也永远没反应（BUG-20 的「扫了没反应」）
                            is ScanPolicy.Hit.Join -> {
                                val ok = g.join(hit.link)
                                if (ok) t.post { t.performHapticFeedback(HapticFeedbackConstants.LONG_PRESS); onClose() }
                                else AppLog.w("Scan", "认到加入链接但没被接受（载荷坏了），继续扫")
                                ok
                            }
                            // 算力口令：上头有接手方（首屏的「发给电脑」卡）就交出去并关掉；没有就只提示回电脑上打开（提示条会自己消失，接着还能扫）
                            ScanPolicy.Hit.Compute -> {
                                val cb = onCompute
                                val code = if (cb == null) null else ShareCode.fromLink(text) ?: ShareCode.bare(text)
                                if (cb != null && code != null) { t.post { cb(code); onClose() }; true }
                                else { computeAt.set(android.os.SystemClock.elapsedRealtime()); false }
                            }
                            ScanPolicy.Hit.Foreign -> { foreignAt.set(android.os.SystemClock.elapsedRealtime()); false }
                        }
                    }, onFailed = onCameraFailed, onTorchAvailable = { torchOk = it })
                    cam.value = qc
                    t.surfaceTextureListener = object : TextureView.SurfaceTextureListener {
                        override fun onSurfaceTextureAvailable(st: SurfaceTexture, w: Int, h: Int) { qc.open(st) }
                        override fun onSurfaceTextureSizeChanged(st: SurfaceTexture, w: Int, h: Int) { qc.onViewResized() }
                        override fun onSurfaceTextureDestroyed(st: SurfaceTexture): Boolean { qc.close(); return true }
                        override fun onSurfaceTextureUpdated(st: SurfaceTexture) {}
                    }
                    // 预览面在监听器挂上之前就已经就绪（对话框从别的状态切回来、Activity 回来得快）：不会再收到
                    // onSurfaceTextureAvailable，相机就永远不启动、停在黑帧上。当场 open 一次（open 幂等，重复调用无害）
                    if (t.isAvailable) t.surfaceTexture?.let { st -> qc.open(st) }
                }
            })
            // 扫描框：中央取景区（和解码区同样大小），框外压暗，四角画角标
            Canvas(Modifier.fillMaxSize()) {
                val side = minOf(size.width, size.height) * QrFrame.FINDER_RATIO
                val tl = Offset((size.width - side) / 2, (size.height - side) / 2)
                val dim = Color(0x99000000)
                drawRect(dim, Offset.Zero, Size(size.width, tl.y)); drawRect(dim, Offset(0f, tl.y + side), Size(size.width, size.height - tl.y - side))
                drawRect(dim, Offset(0f, tl.y), Size(tl.x, side)); drawRect(dim, Offset(tl.x + side, tl.y), Size(size.width - tl.x - side, side))
                val len = side * 0.08f; val sw = 5.dp.toPx(); val c = Color.White
                for ((cx, cy, dx, dy) in listOf(listOf(tl.x, tl.y, 1f, 1f), listOf(tl.x + side, tl.y, -1f, 1f), listOf(tl.x, tl.y + side, 1f, -1f), listOf(tl.x + side, tl.y + side, -1f, -1f))) {
                    drawLine(c, Offset(cx, cy), Offset(cx + dx * len, cy), sw); drawLine(c, Offset(cx, cy), Offset(cx, cy + dy * len), sw)
                }
            }
            Column(Modifier.align(Alignment.TopCenter).padding(top = 56.dp, start = 24.dp, end = 24.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(tr(R.string.join_title), style = MuseType.cardTitle.copy(color = Color.White))
                Text(body, style = MuseType.caption.copy(color = Color(0xCCFFFFFF)))
            }
            Column(Modifier.align(Alignment.BottomCenter).padding(bottom = 40.dp, start = 24.dp, end = 24.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(14.dp)) {
                // 提示行自己计时、自己重组：相册结果 / 算力链接 6 秒提示 / 扫到别的码 / 久扫不到（P2-10）
                ScanHintLine(startedAt, foreignAt, computeAt, note, albumBusy)
                // 四键：[相册] 永远在（不需要相机权限），[手电筒] 只在真有闪光灯时出现，其余照旧。
                // 窄屏（360dp）上四个键可能挤不下：允许横向滚动，取消键永远点得到
                Row(
                    modifier = Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Pill(tr(R.string.join_album), onAlbum, enabled = !albumBusy, compact = true)
                    if (torchOk) Pill(tr(if (torchOn) R.string.join_torch_off else R.string.join_torch_on), { torchOn = !torchOn; cam.value?.setTorch(torchOn) }, compact = true)
                    Pill(tr(R.string.join_paste), onPaste, enabled = !albumBusy, compact = true)
                    Pill(tr(R.string.cancel), onClose, compact = true)
                }
            }
        }
    }
}

/** 取景页最下面那一行提示（相册结果 / 算力链接 / 扫到别的码 / 久扫不到）。
 *  500 ms 的计时只在这个子树里：`produceState` 的 value 变了只会让这一行（和一个 Text）重组，
 *  不再像以前那样 500 ms 把整页取景视图（AndroidView、扫描框 Canvas、四个按钮）全部重组一遍（P2-10）。
 *  [note] / [albumBusy] 变了就重启计时循环，先按新的状态说一句。 */
@Composable
private fun ScanHintLine(startedAt: Long, foreignAt: java.util.concurrent.atomic.AtomicLong,
                         computeAt: java.util.concurrent.atomic.AtomicLong, note: String?, albumBusy: Boolean) {
    val state by androidx.compose.runtime.produceState(
        ScanHintState(ScanPolicy.Hint.None, false), startedAt, note, albumBusy,
    ) {
        while (true) {
            val now = android.os.SystemClock.elapsedRealtime()
            val f = foreignAt.get()
            val c = computeAt.get()
            value = ScanHintState(ScanPolicy.hint(now - startedAt, if (f == 0L) null else f, now),
                c != 0L && now - c < 6_000L)   // 算力链接的提示 6 秒后自己消失
            kotlinx.coroutines.delay(500)
        }
    }
    // 相册选图的结果（认不出 / 不是加入码 / 正在解码）优先于「还没认到」的轮播提示：它是对用户刚做那件事的回答
    val line = when {
        albumBusy -> tr(R.string.join_decoding)
        note != null -> note
        state.computeSeen -> tr(R.string.join_scan_compute)
        else -> when (state.hint) {
            ScanPolicy.Hint.Foreign -> tr(R.string.join_scan_foreign)
            ScanPolicy.Hint.Paste -> tr(R.string.join_scan_slow)
            ScanPolicy.Hint.None -> tr(R.string.join_scan_auto)
        }
    }
    // 提示会自己变（扫到别的码 / 久扫不到）：读屏要念出来
    Text(line, Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        style = MuseType.body.copy(color = if (note != null || state.computeSeen || state.hint != ScanPolicy.Hint.None) Color(0xFFFFD27A) else Color(0xCCFFFFFF)))
}

/** [ScanHintLine] 自己的状态：提示轮播到哪一档 + 算力链接那句还在不在 6 秒窗口里 */
private data class ScanHintState(val hint: ScanPolicy.Hint, val computeSeen: Boolean)

/** 退路页那一行提示取哪一句（P1）：**状态提示优先，相机失败那句只做兜底**。
 *  以前把相机那句排在前（camError 取先、status 取后）——相机一失败，相册读不出 / 图里没码 / 粘贴的不是我们的链接 /
 *  粘贴板是空的这些结果全被「打不开相机」遮住，用户刚做的事没有反馈（相机那句还一直挂着，看起来像刚发生）。
 *  相机的意外只解释「为什么没有实时取景」，真正需要看见的是这一步操作的结论。 */
internal fun joinFallbackNote(status: String?, camError: String?): String? = status ?: camError

/** 退路页：没授权相机 / 相机打不开 / 用户要粘贴——[从相册选二维码]、[粘贴链接]、[去开启相机权限]，
 *  授权了的话还有「重新扫码」「拍照识别」；被拒的有「去设置打开」。 */
@Composable
private fun JoinFallback(body: String, onClose: () -> Unit, entry: ScanPolicy.Entry, note: String?, canRescan: Boolean,
                         onAlbum: () -> Unit, albumBusy: Boolean, onRescan: () -> Unit, onSettings: () -> Unit) {
    val g = LocalGraph.current
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var link by remember { mutableStateOf("") }
    var status by remember { mutableStateOf(note) }
    var busy by remember { mutableStateOf(false) }
    // 上层（相册解码的结果）变了要跟着换：remember 只在第一次记初值，不会自己更新
    LaunchedEffect(note) { if (note != null) status = note }
    // 照片放 cacheDir/files/（FileProvider 已暴露这一处，见 res/xml/ota_paths.xml），认完就删
    val photo = remember { File(File(ctx.cacheDir, "files").apply { mkdirs() }, "join-qr.jpg") }
    val uri: Uri = remember { FileProvider.getUriForFile(ctx, ctx.packageName + ".fileprovider", photo) }
    androidx.compose.runtime.DisposableEffect(Unit) { onDispose { discardQrPhoto(photo) } } // 关掉对话框（含取消）时也删
    fun submit(text: String?) {
        // 算力链接（电脑上生成、给下一个人的那份）：手机不兑换、不暂存，只提示回电脑打开
        if (ShareCode.fromLink(text) != null) { status = tr(R.string.join_compute_on_computer); return }
        if (g.join(text)) { status = tr(R.string.join_connecting); onClose() } else status = tr(R.string.join_bad_link)
    }
    val camera = rememberLauncherForActivityResult(ActivityResultContracts.TakePicture()) { ok ->
        if (!ok) { discardQrPhoto(photo); return@rememberLauncherForActivityResult } // 取消拍照：相机可能已写了半张，含加入令牌的图不留
        busy = true; status = tr(R.string.join_decoding)
        scope.launch {
            val text = runCatching { decodeQrFile(photo) }.getOrNull()
            discardQrPhoto(photo)
            busy = false
            if (text == null) status = tr(R.string.join_no_qr) else submit(text)
        }
    }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(tr(R.string.join_title), style = MuseType.cardTitle) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                if (entry == ScanPolicy.Entry.Denied) Text(tr(R.string.join_cam_denied), style = MuseType.body, color = Muse.textSecondary)
                else Text(body, style = MuseType.body, color = Muse.textSecondary)
                // 第一行：从相册选 + 粘贴链接（都不用相机权限）
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    // 从相册选：不需要相机权限，也不需要存储权限（系统照片选择器 / OPEN_DOCUMENT 只交出一张）
                    Pill(tr(R.string.join_album_pick), onAlbum, enabled = !busy && !albumBusy, compact = true)
                    Pill(tr(R.string.join_paste), {
                        val clip = (ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).primaryClip?.getItemAt(0)?.coerceToText(ctx)?.toString()
                        // 同取景页的粘贴按钮：算力链接回电脑打开、加入链接直接连、其余按「不是我们的 / 剪贴板空」说一句
                        when (pasteKindOf(clip)) {
                            PasteKindOf.Compute -> status = tr(R.string.join_compute_on_computer)
                            PasteKindOf.Join -> { link = clip.orEmpty(); submit(clip) }
                            PasteKindOf.NotOurs -> status = clipNote(ClipKind.NotOurScheme)
                            PasteKindOf.Empty -> status = clipNote(ClipKind.None)
                        }
                    }, enabled = !busy, compact = true, kind = PillKind.Primary)
                }
                // 第二行：去开启相机权限 / 重新扫码 / 拍照识别（都是相机那条路）
                if (entry == ScanPolicy.Entry.Denied || canRescan) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (entry == ScanPolicy.Entry.Denied) Pill(tr(R.string.join_open_settings), onSettings, compact = true)
                    if (canRescan) Pill(tr(R.string.join_rescan), onRescan, enabled = !busy, compact = true)
                    // 声明了相机权限、又没授权时系统相机会直接抛 SecurityException，所以「拍照识别」只在已授权（相机打不开的退路）时给
                    if (canRescan) Pill(tr(R.string.join_take_photo), { runCatching { camera.launch(uri) }.onFailure { status = tr(R.string.join_no_qr) } }, enabled = !busy, compact = true, kind = PillKind.Ghost)
                }
                OutlinedTextField(link, { link = it }, modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy,
                    placeholder = { Text(tr(R.string.join_link_hint), color = Muse.textTertiary) })
                status?.let { Text(it, style = MuseType.caption.copy(color = if (it == tr(R.string.join_decoding) || it == tr(R.string.join_connecting)) Muse.textTertiary else Muse.destructive)) }
            }
        },
        confirmButton = { TextButton(enabled = !busy && link.isNotBlank(), onClick = { submit(link) }) { Text(tr(R.string.join_go)) } },
        dismissButton = { TextButton(onClick = onClose) { Text(tr(R.string.cancel)) } },
    )
}
