// 主动上报的持久队列（FAMILIAR 主动性设计 §2 第 1 类「推过来的输入」；照 nanoMuse DeliveryOutbox：发出去、Core 认了才删）。
// 通知、短信、相册、日程、通话、位置等采集器调 DataSources.publish → 先落这里（SQLite，进程被杀、断线、Core 重启都不丢），连上 Core 后 OutboxSender 按源、按序号补传。
// 每条有序号（自增 id，同源递增）；整个队列有一个 queue id（建库时生成，清数据 / 重装后换新）。Core 按 queue + 序号去重，回 acked_seq，这里删掉序号不大于它的。
// 上限：每源最多 PER_SOURCE_MAX 条（超了丢最旧的），超过 MAX_AGE_MS 的过期丢掉——断线一周以上的旧通知不再补。
package dev.yoli.pam.node

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import java.util.UUID

data class OutboxRow(val seq: Long, val item: JsonObject)

interface OutboxStore {
    val queueId: String
    fun add(source: String, items: List<JsonObject>, now: Long)
    /** 这个源最早的 limit 条（序号升序） */
    fun peek(source: String, limit: Int): List<OutboxRow>
    fun ackUpTo(source: String, seq: Long)
    fun drop(source: String)
    fun prune(now: Long)
    fun sources(): List<String>
    fun count(source: String): Int
}

object OutboxLimits {
    const val PER_SOURCE_MAX = 2000
    const val MAX_AGE_MS = 7 * 24 * 3600_000L
    /** 和 Core device_data.MAX_ITEMS 一致 */
    const val BATCH = 200
}

/** 把队列补传给 Core。send 回 Core 认到的最大序号；网络失败（不在线、超时）回 null，整轮停下等下一次触发，已发的不删；
 *  Core 说这个源关着（source_off）回 OFF：这个源整源丢掉，接着发别的源；
 *  Core 回了别的错（落库出错 store_failed 等）回 SKIP：这个源这轮先不发、不删，接着发别的源——一个源一直被拒不能堵住后面所有源（S18-F3）。 */
class OutboxSender(
    private val store: OutboxStore,
    private val send: suspend (source: String, queue: String, items: List<JsonObject>, seqs: List<Long>) -> Long?,
) {
    companion object { const val OFF = -1L; const val SKIP = -2L }

    /** 返回这次补传上去的条数；active(source)=false 的源整源丢掉（开关关了不再报） */
    suspend fun drain(active: (String) -> Boolean, now: Long = System.currentTimeMillis()): Int {
        store.prune(now)
        var sent = 0
        for (source in store.sources()) {
            if (!active(source)) { store.drop(source); continue }
            while (true) {
                val rows = store.peek(source, OutboxLimits.BATCH)
                if (rows.isEmpty()) break
                val acked = send(source, store.queueId, rows.map { it.item }, rows.map { it.seq }) ?: return sent
                if (acked == OFF) { store.drop(source); break }
                if (acked == SKIP) break
                store.ackUpTo(source, acked)
                sent += rows.count { it.seq <= acked }
                if (acked < rows.last().seq) return sent // Core 没认完：别死循环，下次再来
            }
        }
        return sent
    }
}

/** 测试与没有 Context 时用 */
class MemoryOutbox(override val queueId: String = UUID.randomUUID().toString()) : OutboxStore {
    private data class Row(val seq: Long, val source: String, val item: JsonObject, val at: Long)
    private val rows = mutableListOf<Row>()
    private var next = 1L

    @Synchronized override fun add(source: String, items: List<JsonObject>, now: Long) {
        items.forEach { rows += Row(next++, source, it, now) }
        val mine = rows.filter { it.source == source }
        if (mine.size > OutboxLimits.PER_SOURCE_MAX) rows.removeAll(mine.take(mine.size - OutboxLimits.PER_SOURCE_MAX).toSet())
    }
    @Synchronized override fun peek(source: String, limit: Int) = rows.filter { it.source == source }.take(limit).map { OutboxRow(it.seq, it.item) }
    @Synchronized override fun ackUpTo(source: String, seq: Long) { rows.removeAll { it.source == source && it.seq <= seq } }
    @Synchronized override fun drop(source: String) { rows.removeAll { it.source == source } }
    @Synchronized override fun prune(now: Long) { rows.removeAll { now - it.at > OutboxLimits.MAX_AGE_MS } }
    @Synchronized override fun sources() = rows.map { it.source }.distinct()
    @Synchronized override fun count(source: String) = rows.count { it.source == source }
}

class SqliteOutbox(ctx: Context) : SQLiteOpenHelper(ctx.applicationContext, "pam_outbox.db", null, 1), OutboxStore {
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE rows(seq INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, item TEXT NOT NULL, at INTEGER NOT NULL)")
        db.execSQL("CREATE INDEX ix_rows_source ON rows(source, seq)")
        db.execSQL("CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        db.execSQL("INSERT INTO meta(k, v) VALUES('queue', ?)", arrayOf(UUID.randomUUID().toString()))
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {}

    override val queueId: String by lazy {
        readableDatabase.rawQuery("SELECT v FROM meta WHERE k='queue'", null).use { c -> if (c.moveToFirst()) c.getString(0) else "" }
    }

    @Synchronized override fun add(source: String, items: List<JsonObject>, now: Long) {
        if (items.isEmpty()) return
        val db = writableDatabase
        db.beginTransaction()
        try {
            for (it in items) db.insert("rows", null, ContentValues().apply { put("source", source); put("item", it.toString()); put("at", now) })
            // 超上限丢最旧的
            db.execSQL("DELETE FROM rows WHERE source=? AND seq NOT IN (SELECT seq FROM rows WHERE source=? ORDER BY seq DESC LIMIT ${OutboxLimits.PER_SOURCE_MAX})",
                arrayOf(source, source))
            db.setTransactionSuccessful()
        } finally { db.endTransaction() }
    }

    @Synchronized override fun peek(source: String, limit: Int): List<OutboxRow> =
        readableDatabase.rawQuery("SELECT seq, item FROM rows WHERE source=? ORDER BY seq LIMIT $limit", arrayOf(source)).use { c ->
            buildList {
                while (c.moveToNext()) {
                    val item = runCatching { Json.parseToJsonElement(c.getString(1)).jsonObject }.getOrNull()
                    if (item != null) add(OutboxRow(c.getLong(0), item))
                }
            }
        }

    // 序号是整数，直接写进语句（绑定参数一律是字符串，原因同 DataBackfill.smsWindow）
    @Synchronized override fun ackUpTo(source: String, seq: Long) { writableDatabase.delete("rows", "source=? AND seq<=$seq", arrayOf(source)) }
    @Synchronized override fun drop(source: String) { writableDatabase.delete("rows", "source=?", arrayOf(source)) }
    @Synchronized override fun prune(now: Long) { writableDatabase.delete("rows", "at<${now - OutboxLimits.MAX_AGE_MS}", null) }
    @Synchronized override fun sources(): List<String> =
        readableDatabase.rawQuery("SELECT source FROM rows GROUP BY source ORDER BY MIN(seq)", null).use { c -> buildList { while (c.moveToNext()) add(c.getString(0)) } }
    @Synchronized override fun count(source: String): Int =
        readableDatabase.rawQuery("SELECT COUNT(*) FROM rows WHERE source=?", arrayOf(source)).use { c -> if (c.moveToFirst()) c.getInt(0) else 0 }
}
