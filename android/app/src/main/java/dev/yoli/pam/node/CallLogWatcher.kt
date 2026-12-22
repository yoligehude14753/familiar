// 通话记录主动上报（数据源 call_log，照 Muse ContentObserverHost）：ContentObserver 监听 CallLog.Calls.CONTENT_URI，按 _id 水位报新通话。
// 用法：DataSourceWatchers 按开关调 start / stop；第一次 start 只把水位记到当前最新一条（更早的存量归 DataBackfill 回填近 90 天）；之后的 start 从水位接着报，进程被杀期间收到的不丢。
// 上报条目和 call_log.search 单条同形（CallRows.item）。系统在通话结束后才写入一行，所以报的都是已结束的通话。
package dev.yoli.pam.node

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.database.ContentObserver
import android.net.Uri
import android.os.Handler
import android.os.HandlerThread
import android.provider.CallLog
import android.util.Log
import androidx.core.content.ContextCompat
import kotlinx.serialization.json.JsonObject

object CallLogWatcher : DataWatcher {
    override val source = DataSources.Source.CallLog

    private const val KEY = "call_log"
    private const val DEBOUNCE_MS = 1_500L
    /** 一次最多报多少条，剩下的下次变化时接着报 */
    private const val BATCH_MAX = 50

    private var thread: HandlerThread? = null
    private var handler: Handler? = null
    private var observer: ContentObserver? = null
    private var app: Context? = null
    private val scan = Runnable { scan() }

    @Synchronized override fun start(ctx: Context) {
        if (observer != null) return
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_CALL_LOG) != PackageManager.PERMISSION_GRANTED) return
        val c = ctx.applicationContext
        val t = HandlerThread("PamCallLogWatcher").apply { start() }
        val h = Handler(t.looper)
        val o = object : ContentObserver(h) {
            override fun onChange(selfChange: Boolean, uri: Uri?) {
                h.removeCallbacks(scan)
                h.postDelayed(scan, DEBOUNCE_MS)
            }
        }
        // 第一次：水位记到当前最新（存量归 DataBackfill）；之后：补报水位之后的
        val first = DataSources.cursor(c, "$KEY.base") == 0L
        if (first) { DataSources.setCursor(c, KEY, maxId(c)); DataSources.setCursor(c, "$KEY.base", 1L) }
        c.contentResolver.registerContentObserver(CallLog.Calls.CONTENT_URI, true, o)
        app = c; thread = t; handler = h; observer = o
        if (!first) h.post(scan)
    }

    @Synchronized override fun stop(ctx: Context) {
        observer?.let { runCatching { ctx.applicationContext.contentResolver.unregisterContentObserver(it) } }
        handler?.removeCallbacks(scan)
        thread?.quitSafely()
        observer = null; handler = null; thread = null; app = null
    }

    private fun maxId(ctx: Context): Long = runCatching {
        ctx.contentResolver.query(CallLog.Calls.CONTENT_URI, arrayOf(CallLog.Calls._ID), null, null, "${CallLog.Calls._ID} DESC")?.use { c ->
            if (c.moveToFirst()) c.getLong(0) else 0L
        } ?: 0L
    }.getOrDefault(0L)

    /** 在 HandlerThread 上跑：取水位之后的新记录，报完把水位推到最后一条 */
    private fun scan() {
        val ctx = app ?: return
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_CALL_LOG) != PackageManager.PERMISSION_GRANTED) return
        runCatching {
            val from = DataSources.cursor(ctx, KEY)
            var mark = from
            val items = mutableListOf<JsonObject>()
            ctx.contentResolver.query(CallLog.Calls.CONTENT_URI, CallRows.COLS, "${CallLog.Calls._ID} > ?", arrayOf(from.toString()), "${CallLog.Calls._ID} ASC")?.use { c ->
                while (c.moveToNext() && items.size < BATCH_MAX) {
                    mark = c.getLong(0)
                    items += CallRows.item(c)
                }
            }
            if (!DataSources.publish(source.id, items)) return@runCatching // 没进队列：游标不动，下次重读
            if (mark != from) DataSources.setCursor(ctx, KEY, mark)
            // 一批没报完：接着报剩下的
            if (items.size >= BATCH_MAX) handler?.post(scan)
        }.onFailure { Log.w("PamDataSources", "call_log scan", it) }
    }
}
