// 通讯录主动上报（数据源 contacts，muse-android 逆向 §1.4）：监听系统通讯录变化，去抖 2 s 后报新增 / 修改 / 删除的联系人。
// 用法：DataSourceWatchers 按开关调 start / stop；水位存 DataSources.cursor：contacts.updated（CONTACT_LAST_UPDATED_TIMESTAMP）、contacts.deleted（DeletedContacts 删除时间）。
// 首次 start 只记水位不上报；新增/修改的条目形状同 contacts.search 单条，另加 change=upsert；删除的条目是 {contact_id, change=delete, deleted_at}。
package dev.yoli.pam.node

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.database.ContentObserver
import android.os.Handler
import android.os.HandlerThread
import android.provider.ContactsContract.Contacts
import android.provider.ContactsContract.DeletedContacts
import android.util.Log
import androidx.core.content.ContextCompat
import dev.yoli.pam.proto.jsonOf
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

object ContactsWatcher : DataWatcher {
    override val source = DataSources.Source.Contacts

    private const val DEBOUNCE_MS = 2_000L
    /** 一次最多报多少条（批量导入时不一次塞爆队列，剩下的下次变化或下次 start 再报） */
    private const val BATCH_MAX = 100
    private const val CUR_UPDATED = "contacts.updated"
    private const val CUR_DELETED = "contacts.deleted"

    private var thread: HandlerThread? = null
    private var handler: Handler? = null
    private var observer: ContentObserver? = null
    private var app: Context? = null
    private val scan = Runnable { app?.let { runCatching { scanNow(it) }.onFailure { e -> Log.w("PamContactsWatcher", "scan", e) } } }

    @Synchronized override fun start(ctx: Context) {
        if (observer != null) return
        val c = ctx.applicationContext
        if (ContextCompat.checkSelfPermission(c, Manifest.permission.READ_CONTACTS) != PackageManager.PERMISSION_GRANTED) return
        val t = HandlerThread("pam-contacts-watch").also { it.start() }
        val h = Handler(t.looper)
        val o = object : ContentObserver(h) {
            override fun onChange(selfChange: Boolean) {
                h.removeCallbacks(scan)
                h.postDelayed(scan, DEBOUNCE_MS)
            }
        }
        app = c; thread = t; handler = h; observer = o
        // 首次：只记水位；之后（重启 App、重开开关）：补报离线期间的变化
        h.post {
            runCatching {
                if (DataSources.cursor(c, CUR_UPDATED) == 0L) baseline(c) else scanNow(c)
            }.onFailure { Log.w("PamContactsWatcher", "init", it) }
        }
        c.contentResolver.registerContentObserver(Contacts.CONTENT_URI, true, o)
    }

    @Synchronized override fun stop(ctx: Context) {
        observer?.let { ctx.applicationContext.contentResolver.unregisterContentObserver(it) }
        handler?.removeCallbacks(scan)
        thread?.quitSafely()
        observer = null; handler = null; thread = null; app = null
    }

    /** 每页的硬上限：同一毫秒的一大批（批量导入）也不能无限读 */
    private const val HARD_MAX = 1_000

    /** 按时间戳升序一行行读时，这一行要不要收进本页。水位是「最后一行的时间戳」、下次只读严格更大的，所以页尾不能把同一时间戳的行切开
     *  （批量导入的几百个联系人时间戳相同，切在中间，剩下的永远不会被报）：满 [BATCH_MAX] 后，只要时间戳还和上一行相同就继续收，到 [HARD_MAX] 为止 */
    internal fun admit(count: Int, lastTs: Long?, ts: Long): Boolean = when {
        count < BATCH_MAX -> true
        count >= HARD_MAX -> false
        else -> lastTs != null && ts == lastTs
    }

    /** 某列最大值（通讯录 Provider 不认 MAX() 投影，按倒序取第一行） */
    private fun maxCol(ctx: Context, uri: android.net.Uri, col: String): Long =
        ctx.contentResolver.query(uri, arrayOf(col), null, null, "$col DESC")?.use { c -> if (c.moveToFirst()) c.getLong(0) else 0L } ?: 0L

    private fun baseline(ctx: Context) {
        val now = System.currentTimeMillis()
        DataSources.setCursor(ctx, CUR_UPDATED, maxCol(ctx, Contacts.CONTENT_URI, Contacts.CONTACT_LAST_UPDATED_TIMESTAMP).coerceAtLeast(1L))
        DataSources.setCursor(ctx, CUR_DELETED, maxCol(ctx, DeletedContacts.CONTENT_URI, DeletedContacts.CONTACT_DELETED_TIMESTAMP).coerceAtLeast(now))
    }

    private fun scanNow(ctx: Context) {
        // 权限后来被收回：不报，等下次 start
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_CONTACTS) != PackageManager.PERMISSION_GRANTED) return
        val items = mutableListOf<JsonObject>()

        val since = DataSources.cursor(ctx, CUR_UPDATED)
        val changed = mutableListOf<Pair<Long, Long>>() // id, 更新时间
        ctx.contentResolver.query(
            Contacts.CONTENT_URI, arrayOf(Contacts._ID, Contacts.CONTACT_LAST_UPDATED_TIMESTAMP),
            "${Contacts.CONTACT_LAST_UPDATED_TIMESTAMP}>?", arrayOf(since.toString()), "${Contacts.CONTACT_LAST_UPDATED_TIMESTAMP} ASC",
        )?.use { c ->
            while (c.moveToNext()) {
                val ts = c.getLong(1)
                if (!admit(changed.size, changed.lastOrNull()?.second, ts)) break
                changed += c.getLong(0) to ts
            }
        }
        if (changed.isNotEmpty()) {
            ContactsData.load(ctx, changed.map { it.first }).forEach { items += JsonObject(it + ("change" to JsonPrimitive("upsert"))) }
            DataSources.setCursor(ctx, CUR_UPDATED, changed.last().second)
            if (changed.size >= BATCH_MAX) handler?.postDelayed(scan, DEBOUNCE_MS) // 可能还有没报完的，接着报（下一轮空了就停）
        }

        val delSince = DataSources.cursor(ctx, CUR_DELETED)
        var delMax = delSince
        ctx.contentResolver.query(
            DeletedContacts.CONTENT_URI, arrayOf(DeletedContacts.CONTACT_ID, DeletedContacts.CONTACT_DELETED_TIMESTAMP),
            "${DeletedContacts.CONTACT_DELETED_TIMESTAMP}>?", arrayOf(delSince.toString()), "${DeletedContacts.CONTACT_DELETED_TIMESTAMP} ASC",
        )?.use { c ->
            var n = 0
            var last: Long? = null
            while (c.moveToNext()) {
                val ts = c.getLong(1)
                if (!admit(n, last, ts)) { handler?.postDelayed(scan, DEBOUNCE_MS); break } // 还有没报完的，接着报
                n++; last = ts
                delMax = ts
                items += jsonOf("contact_id" to c.getLong(0).toString(), "change" to "delete", "deleted_at" to NodeExecutor.iso(delMax))
            }
        }
        if (delMax > delSince) DataSources.setCursor(ctx, CUR_DELETED, delMax)

        DataSources.publish(source.id, items)
    }
}
