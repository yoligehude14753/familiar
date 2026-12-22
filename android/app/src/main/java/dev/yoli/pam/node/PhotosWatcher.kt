// 相册主动上报（数据源 photos，A15）：ContentObserver 监听 MediaStore 外部卷，按 _ID 水位报新拍 / 新存进来的照片和视频（「相册新增」）。
// 用法：DataSourceWatchers 按开关调 start / stop；第一次 start 把水位记到当前最新（近 7 天的存量归 DataBackfill）；之后从水位接着报，进程被杀期间新增的不丢。
// 上报条目见 MediaRows.item（视频带时长、进相册时间 added_at；有「照片位置」权限时带拍摄地点）；Familiar 自己存进去的（photos.save 的 Movies/Familiar 等，MediaRows.ownSaved）不报。还在写入的文件（IS_PENDING=1，相机正录着的视频）查询看不到；
// 已知限制：录视频期间又拍了照片，水位会越过那条视频的 _ID，这条视频就漏报（photos.search 仍查得到）。
package dev.yoli.pam.node

import android.content.Context
import android.database.ContentObserver
import android.net.Uri
import android.os.Handler
import android.os.HandlerThread
import android.provider.MediaStore
import android.util.Log
import kotlinx.serialization.json.JsonObject

object PhotosWatcher : DataWatcher {
    override val source = DataSources.Source.Photos

    private const val KEY = "photos"
    /** 连拍、批量导入时会连发很多次变化，合并成一次 */
    private const val DEBOUNCE_MS = 3_000L
    private const val BATCH_MAX = 50

    private var thread: HandlerThread? = null
    private var handler: Handler? = null
    private var observer: ContentObserver? = null
    private var app: Context? = null
    private val scan = Runnable { scan() }

    @Synchronized override fun start(ctx: Context) {
        if (observer != null) return
        if (!MediaRows.granted(ctx)) return
        val c = ctx.applicationContext
        val t = HandlerThread("PamPhotosWatcher").apply { start() }
        val h = Handler(t.looper)
        val o = object : ContentObserver(h) {
            override fun onChange(selfChange: Boolean, uri: Uri?) {
                h.removeCallbacks(scan)
                h.postDelayed(scan, DEBOUNCE_MS)
            }
        }
        val first = DataSources.cursor(c, "$KEY.base") == 0L
        if (first) { DataSources.setCursor(c, KEY, MediaRows.maxId(c.contentResolver)); DataSources.setCursor(c, "$KEY.base", 1L) }
        c.contentResolver.registerContentObserver(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, true, o)
        c.contentResolver.registerContentObserver(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, true, o)
        app = c; thread = t; handler = h; observer = o
        if (!first) h.post(scan)
    }

    @Synchronized override fun stop(ctx: Context) {
        observer?.let { runCatching { ctx.applicationContext.contentResolver.unregisterContentObserver(it) } }
        handler?.removeCallbacks(scan)
        thread?.quitSafely()
        observer = null; handler = null; thread = null; app = null
    }

    private fun scan() {
        val ctx = app ?: return
        if (!MediaRows.granted(ctx)) return
        runCatching {
            val from = DataSources.cursor(ctx, KEY)
            var mark = from
            val items = mutableListOf<JsonObject>()
            val mediaLoc = androidx.core.content.ContextCompat.checkSelfPermission(ctx, android.Manifest.permission.ACCESS_MEDIA_LOCATION) ==
                android.content.pm.PackageManager.PERMISSION_GRANTED
            ctx.contentResolver.query(
                MediaRows.FILES, MediaRows.ROW_COLS, "${MediaRows.mediaClause(null)} AND ${MediaStore.MediaColumns._ID} > ?",
                arrayOf(from.toString()), "${MediaStore.MediaColumns._ID} ASC",
            )?.use { c ->
                while (c.moveToNext() && items.size < BATCH_MAX) {
                    mark = c.getLong(0)
                    if (!MediaRows.ownSaved(c.getString(7))) items += MediaRows.item(ctx, c, mediaLoc)
                }
            }
            if (mark != from) DataSources.setCursor(ctx, KEY, mark)
            DataSources.publish(source.id, items)
            if (items.size >= BATCH_MAX) handler?.post(scan)
        }.onFailure { Log.w("PamDataSources", "photos scan", it) }
    }
}
