// Bot / 群头像上传（collab §3.2、§3.6）：从相册选一张图，缩到长边 512 的 JPEG，走附件同一个 POST /v1/files，avatar 存返回的 url（/v1/files/<id>）。
// 显示：avatar 是 /v1/files/ 或 /v1/artifacts/ 地址就按图片加载（FileTransfer.getBytes 带登录头），否则按 emoji / 字画（BotsLogic.avatarText）。
// 用法：AvatarPicker(avatar, name) { url -> avatar = url }；BotAvatar(avatar, name, size)
package dev.yoli.pam.ui

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.net.Uri
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.dp
import dev.yoli.pam.Graph
import dev.yoli.pam.R
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.net.Uploads
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream

object AvatarUpload {
    private const val EDGE = 512
    private val cache = HashMap<String, ImageBitmap>()

    /** 选中的图 → 缩成 512 JPEG → 续传会话（/v1/uploads）；返回 url，失败抛异常 */
    suspend fun upload(g: Graph, uri: Uri): String = withContext(Dispatchers.IO) {
        val bmp = ImageDecoder.decodeBitmap(ImageDecoder.createSource(g.app.contentResolver, uri)) { dec, info, _ ->
            val k = EDGE.toFloat() / maxOf(info.size.width, info.size.height)
            if (k < 1f) dec.setTargetSize((info.size.width * k).toInt().coerceAtLeast(1), (info.size.height * k).toInt().coerceAtLeast(1))
            dec.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
        }
        val out = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.JPEG, 90, out); bmp.recycle()
        val s = g.store.session() ?: error("no session")
        val bytes = out.toByteArray()
        // 一律走续传会话（整传 POST /v1/files 已删）；缩好的 512 JPEG 在内存里，小于阈值走原来的路
        val att = Uploads.resumable(g, Uri.EMPTY, "avatar.jpg", bytes.size.toLong(), "image/jpeg", "image", s.accessToken, AuthApi.bulkBases(s.coreUrl, bytes.size.toLong()), null, bytes = bytes)
            ?: error("upload cancelled")
        att.url.ifBlank { "/v1/files/${att.fileId}" }
    }

    suspend fun load(g: Graph, url: String): ImageBitmap? {
        cache[url]?.let { return it }
        return runCatching {
            val bytes = FileTransfer.getBytes(g, if (url.startsWith("/v1/files/") && "inline" !in url) "$url?inline=1" else url)
            withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap() }
        }.getOrNull()?.also { cache[url] = it }
    }
}

/** Bot / 群头像：图片地址按图画，否则圆底一个 emoji / 字；size dp */
@Composable
fun BotAvatar(avatar: String, name: String, size: Int = 32, isMain: Boolean = false) {
    if (BotsLogic.useMiliAvatar(isMain, avatar)) {
        MuseAvatar(size)
        return
    }
    val g = LocalGraph.current
    val url = avatar.trim().takeIf { BotsLogic.isImageAvatar(it) }
    var img by remember(url) { mutableStateOf<ImageBitmap?>(null) }
    if (url != null) LaunchedEffect(url) { img = AvatarUpload.load(g, url) }
    Box(Modifier.size(size.dp).clip(CircleShape).background(Muse.fill), contentAlignment = Alignment.Center) {
        val i = img
        if (i != null) Image(i, null, Modifier.size(size.dp), contentScale = ContentScale.Crop)
        else Text(BotsLogic.avatarText(avatar, name), style = if (size >= 40) MuseType.cardTitle else MuseType.body, maxLines = 1)
    }
}

/** 头像一行：预览 +「上传图片」+（是图片时）「移除图片」；onChange 给新 avatar 值（url 或空串） */
@Composable
fun AvatarPicker(avatar: String, name: String, big: Boolean = false, isMain: Boolean = false, onChange: (String) -> Unit) {
    val g = LocalGraph.current
    val snack = LocalSnack.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    // 相册入口优先（不经 DocumentsUI），没响应就用文档选择器；两条都不通弹「系统文件选择器没响应」（ui/PickResilience.kt）
    val pick = rememberPicker(
        imageOnly = true, multiple = false, mime = arrayOf("image/*"),
        onPicked = { uris ->
            val uri = uris.firstOrNull()
            if (uri != null) {
                busy = true
                scope.launch {
                    runCatching { AvatarUpload.upload(g, uri) }.onSuccess(onChange).onFailure { snack.show(tr(R.string.av_upload_failed)) }
                    busy = false
                }
            }
        },
        onNotice = { n -> n.show(snack) },
    )
    if (big) { // 群信息顶部（Figma I1）：大头像 +「更换头像」链接；有图片时多一个「去掉头像」
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            BotAvatar(avatar, name, 64, isMain)
            androidx.compose.material3.TextButton({ pick.launch() }, enabled = !busy) {
                Text(if (busy) tr(R.string.av_uploading) else tr(R.string.av_change), style = MuseType.body, color = Muse.accent)
            }
            if (avatar.isNotBlank()) androidx.compose.material3.TextButton({ onChange("") }, enabled = !busy) { Text(tr(R.string.av_clear), style = MuseType.body, color = Muse.textSecondary) }
        }
        return
    }
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        BotAvatar(avatar, name, 44, isMain)
        Spacer(Modifier.size(2.dp))
        Pill(if (busy) tr(R.string.av_uploading) else tr(R.string.av_upload), { pick.launch() },
            kind = PillKind.Ghost, compact = true, enabled = !busy)
        if (BotsLogic.isImageAvatar(avatar)) Pill(tr(R.string.av_remove), { onChange("") }, kind = PillKind.Ghost, compact = true, enabled = !busy)
    }
}
