// 短信主动上报（数据源 sms，照 Muse ContentObserverHost）：ContentObserver 监听 content://sms，按 _id 水位报新收到 / 新发出的短信。
// 用法：DataSourceWatchers 按开关调 start / stop；第一次 start 只把水位记到当前最新一条（更早的存量归 DataBackfill 回填近 90 天）；之后的 start 从水位接着报，进程被杀期间收到的不丢。
// 上报条目和 message.search 单条同形（SmsRows.item）；正在发送中的那条等发完再报，免得报成发出又看不到结果。
package dev.yoli.pam.node

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.database.ContentObserver
import android.net.Uri
import android.os.Handler
import android.os.HandlerThread
import android.provider.Telephony
import android.util.Log
import androidx.core.content.ContextCompat
import kotlinx.serialization.json.JsonObject

object SmsWatcher : DataWatcher {
    override val source = DataSources.Source.Sms

    private const val KEY = "sms"
    /** 变化扎堆时（长短信分段、批量删除）合并成一次查询 */
    private const val DEBOUNCE_MS = 1_500L
    /** 一次最多报多少条，剩下的下次变化时接着报 */
    private const val BATCH_MAX = 50
    /** 发送中（outbox / queued）的短信超过这么久仍没结果就不再等它 */
    private const val PENDING_MAX_MS = 10 * 60_000L

    private var thread: HandlerThread? = null
    private var handler: Handler? = null
    private var observer: ContentObserver? = null
    private var app: Context? = null
    private val scan = Runnable { scan() }

    @Synchronized override fun start(ctx: Context) {
        if (observer != null) return
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_SMS) != PackageManager.PERMISSION_GRANTED) return
        val c = ctx.applicationContext
        val t = HandlerThread("PamSmsWatcher").apply { start() }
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
        c.contentResolver.registerContentObserver(Uri.parse("content://sms"), true, o)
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
        ctx.contentResolver.query(Telephony.Sms.CONTENT_URI, arrayOf(Telephony.Sms._ID), null, null, "${Telephony.Sms._ID} DESC")?.use { c ->
            if (c.moveToFirst()) c.getLong(0) else 0L
        } ?: 0L
    }.getOrDefault(0L)

    /** 在 HandlerThread 上跑：取水位之后的新短信，发送中的那条停住水位等下次 */
    private fun scan() {
        val ctx = app ?: return
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_SMS) != PackageManager.PERMISSION_GRANTED) return
        runCatching {
            val from = DataSources.cursor(ctx, KEY)
            var mark = from
            val items = mutableListOf<JsonObject>()
            val names = NumberNames(ctx)
            val now = System.currentTimeMillis()
            ctx.contentResolver.query(Telephony.Sms.CONTENT_URI, SmsRows.COLS, DataBackfill.smsAfter(from), null, "${Telephony.Sms._ID} ASC")?.use { c ->
                while (c.moveToNext() && items.size < BATCH_MAX) {
                    val type = c.getInt(5)
                    val pending = type == Telephony.Sms.MESSAGE_TYPE_OUTBOX || type == Telephony.Sms.MESSAGE_TYPE_QUEUED
                    if (pending && now - c.getLong(4) < PENDING_MAX_MS) break
                    mark = c.getLong(0)
                    if (type == Telephony.Sms.MESSAGE_TYPE_INBOX || type == Telephony.Sms.MESSAGE_TYPE_SENT) items += SmsRows.item(c, names)
                }
            }
            if (!DataSources.publish(source.id, items)) return@runCatching // 没进队列：游标不动，下次重读
            if (mark != from) DataSources.setCursor(ctx, KEY, mark)
            // 一批没报完：接着报剩下的
            if (items.size >= BATCH_MAX) handler?.post(scan)
        }.onFailure { Log.w("PamDataSources", "sms scan", it) }
    }
}
