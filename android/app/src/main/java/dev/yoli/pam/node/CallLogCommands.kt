// 通话记录命令（照 Muse call_log.search，muse-android 逆向 §1.3）：读 CallLog.Calls，按时间倒序，可按号码 / 名字 / 类型 / 日期筛。
// phone.dial：Core 先出审批卡（nodes.OUTWARD、写明号码）再下发。Familiar 在前台时有 CALL_PHONE 直接拨出、没有就打开系统拨号页；
// 在后台时系统不许打开通话界面，发「点这里拨号」通知兜底，如实回报 dialed=false。
// 用法：NodeExecutor.modules 里的 CallLogCommands()；三档 call_log 读组把关，要 READ_CALL_LOG。
// 单条记录的形状由 CallRows.item 给，CallLogWatcher 上报用同一形状。
package dev.yoli.pam.node

import android.Manifest
import android.content.Intent
import android.database.Cursor
import android.net.Uri
import android.provider.CallLog
import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject

private const val DEFAULT_WINDOW_MS = 30 * 86_400_000L
private const val SCAN_MAX = 20_000

class CallLogCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "phone.dial",
            "用这部手机拨打一个电话号码。\n" +
                "phone_number：要拨打的号码，如 \"13812345678\" 或 \"+8613812345678\"。" +
                "Familiar 在前台且有「打电话」系统权限时直接拨出；没有权限时打开系统拨号界面让用户确认；Familiar 在后台时系统不许拨出，改发「点这里拨号」通知。\n" +
                "返回：dialed=true 才是已拨出；dialed=false 时看 via（dial_screen 已打开拨号界面 / notification 已发通知 / failed 没拨成）和 note，照实告诉用户。",
            required = mapOf("phone_number" to str("要拨打的号码")),
            permissions = listOf("phone_call"),
            hitl = NodePolicy.Group.PhoneCall,
            durable = true,
        ),
        CommandSpec(
            "call_log.search",
            "搜索手机通话记录，按时间倒序返回。\n" +
                "参数：query 号码片段或名字（名字匹配通话记录里缓存的联系人名，号码按尾号匹配）；start_date / end_date 是 ISO 日期或时间，不给时默认近 30 天；" +
                "type 只看某一类：incoming 呼入、outgoing 呼出、missed 未接、rejected 拒接、blocked 拦截、voicemail 语音信箱；limit 默认 50、最大 200；offset 翻页用。\n" +
                "结果：calls 每条有 number、name（通讯录名字，可能为 null）、type、duration_s（通话秒数，未接为 0）、timestamp_local（本地时区时间，向用户报时间时用这个）。" +
                "truncated=true 时用 next_offset 继续翻页。",
            optional = mapOf(
                "query" to Arg("string", "号码片段或联系人名字"),
                "start_date" to Arg("string", "开始，ISO 日期或时间"),
                "end_date" to Arg("string", "结束，ISO 日期或时间；只给日期时含当天"),
                "limit" to int("最多条数，默认 50，最大 200"),
                "offset" to int("跳过前多少条，翻页用，默认 0"),
                "type" to Arg("string", "incoming / outgoing / missed / rejected / blocked / voicemail"),
            ),
            permissions = listOf("call_log"),
            hitl = NodePolicy.Group.CallLog,
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "phone.dial" -> dial(p, x)
        "call_log.search" -> search(p, x)
        else -> invalid("不支持的命令：$command")
    }

    private suspend fun dial(p: JsonObject, x: NodeCtx): JsonObject {
        val cleaned = normalizePhoneNumber(p.str("phone_number"))
        val uri = Uri.fromParts("tel", cleaned, null)
        val direct = x.granted(Manifest.permission.CALL_PHONE)
        val intent = Intent(if (direct) Intent.ACTION_CALL else Intent.ACTION_DIAL, uri).apply { addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) }
        val started = x.isForeground() && withContext(Dispatchers.Main) { runCatching { x.ctx.startActivity(intent) }.isSuccess }
        val notified = !started && x.notifier.nodeIntent(tr(R.string.nd_dial_tap_title), tr(R.string.nd_dial_tap_body, cleaned),
            Intent(Intent.ACTION_DIAL, uri).apply { addFlags(Intent.FLAG_ACTIVITY_NEW_TASK) })
        return dialResult(cleaned, direct, started, notified)
    }

    companion object {
        /** 拨号结果只按实际发生的说：只有前台、有权限、通话界面真打开了才算 dialed=true */
        internal fun dialResult(number: String, direct: Boolean, started: Boolean, notified: Boolean): JsonObject = when {
            started && direct -> jsonOf("dialed" to true, "via" to "call", "number" to number, "note" to "已拨出，手机上是通话界面")
            started -> jsonOf("dialed" to false, "via" to "dial_screen", "number" to number,
                "note" to "已打开拨号界面、号码已填好，还没拨出，等用户按拨出键；Familiar 没有「电话」权限，所以不能直接拨")
            notified -> jsonOf("dialed" to false, "via" to "notification", "number" to number,
                "note" to "Familiar 在后台，系统不许直接打开通话界面，没有拨出；已发「点这里拨号」通知，用户点开后按拨出键才会打")
            else -> jsonOf("dialed" to false, "via" to "failed", "number" to number,
                "note" to "没有拨出：Familiar 在后台（系统不许打开通话界面），通知也被关了发不出；请用户打开 Familiar 后再试，或自己拨这个号码")
        }

        internal fun normalizePhoneNumber(raw: String?): String {
            val text = raw?.trim() ?: invalid("缺少 phone_number")
            if (!text.matches(Regex("[+0-9() .-]+"))) invalid("phone_number 格式不对")
            val number = text.filterNot { it in "() .-" }
            if (!number.matches(Regex("\\+?[0-9]+"))) invalid("phone_number 格式不对")
            return number
        }
    }

    private suspend fun search(p: JsonObject, x: NodeCtx): JsonObject {
        val type = p.str("type")?.trim()?.lowercase()?.takeIf { it.isNotEmpty() }
        val typeCode = type?.let { t -> CallRows.TYPES.entries.firstOrNull { it.value == t }?.key ?: invalid("type 只能是 ${CallRows.TYPES.values.distinct().joinToString(" / ")}") }
        x.need(listOf(Manifest.permission.READ_CALL_LOG), tr(R.string.nd_message_perm_call_log), "call_log")
        val query = p.str("query")?.trim()?.takeIf { it.isNotEmpty() }
        val limit = (p.long("limit") ?: 50).toInt().coerceIn(1, 200)
        val offset = (p.long("offset") ?: 0).toInt().coerceIn(0, 10_000)
        val end = NodeExecutor.parseTime(p.str("end_date"), endOfDay = true) ?: System.currentTimeMillis()
        val start = NodeExecutor.parseTime(p.str("start_date")) ?: (end - DEFAULT_WINDOW_MS)
        if (start > end) invalid("start_date 晚于 end_date")
        val numberQuery = query?.takeIf { NumberBook.looksLikeNumber(it) }
        return withContext(Dispatchers.IO) {
            val sel = StringBuilder("${CallLog.Calls.DATE} >= ? AND ${CallLog.Calls.DATE} <= ?")
            val args = mutableListOf(start.toString(), end.toString())
            if (typeCode != null) { sel.append(" AND ${CallLog.Calls.TYPE} = ?"); args += typeCode.toString() }
            if (query != null && numberQuery == null) { sel.append(" AND ${CallLog.Calls.CACHED_NAME} LIKE ?"); args += "%$query%" }
            val want = offset + limit + 1
            val out = mutableListOf<JsonObject>()
            var capped = false
            x.ctx.contentResolver.query(CallLog.Calls.CONTENT_URI, CallRows.COLS, sel.toString(), args.toTypedArray(), "${CallLog.Calls.DATE} DESC")?.use { c ->
                var scanned = 0
                while (c.moveToNext()) {
                    if (++scanned > SCAN_MAX) { capped = true; break }
                    if (numberQuery != null && !matchNumber(numberQuery, c.getString(1) ?: "")) continue
                    out += CallRows.item(c)
                    if (out.size >= want) break
                }
            }
            val page = out.drop(offset).take(limit)
            val truncated = out.size > offset + limit
            jsonOf(
                "count" to page.size,
                "calls" to JsonArray(page),
                "truncated" to truncated,
                "next_offset" to if (truncated) offset + limit else null,
                "window" to jsonOf("start" to NodeExecutor.iso(start), "end" to NodeExecutor.iso(end)),
                "note" to if (capped) "扫描到上限 $SCAN_MAX 条，结果可能不全，请缩小时间窗口" else null,
            )
        }
    }

    /** 号码片段：完整号码按尾号比，短片段（少于 5 位数字）按包含 */
    private fun matchNumber(q: String, number: String): Boolean {
        val d = q.filter { it.isDigit() }
        return if (d.length >= 5) NumberBook.same(q, number) else number.filter { it.isDigit() }.contains(d)
    }
}

/** 单条通话记录的形状：call_log.search 和 CallLogWatcher 共用。查询列固定为 COLS 的顺序 */
internal object CallRows {
    val COLS = arrayOf(CallLog.Calls._ID, CallLog.Calls.NUMBER, CallLog.Calls.CACHED_NAME, CallLog.Calls.TYPE, CallLog.Calls.DURATION, CallLog.Calls.DATE)

    val TYPES = mapOf(
        CallLog.Calls.INCOMING_TYPE to "incoming",
        CallLog.Calls.OUTGOING_TYPE to "outgoing",
        CallLog.Calls.MISSED_TYPE to "missed",
        CallLog.Calls.REJECTED_TYPE to "rejected",
        CallLog.Calls.BLOCKED_TYPE to "blocked",
        CallLog.Calls.VOICEMAIL_TYPE to "voicemail",
    )

    fun item(c: Cursor): JsonObject = jsonOf(
        "call_id" to "call:${c.getLong(0)}",
        "number" to (c.getString(1) ?: ""),
        "name" to c.getString(2)?.takeIf { it.isNotBlank() },
        "type" to (TYPES[c.getInt(3)] ?: "other"),
        "duration_s" to c.getLong(4),
        "timestamp_local" to NodeExecutor.iso(c.getLong(5)),
    )
}
