// 短信命令（照 Muse sms.SmsCommandSpecs，muse-android 逆向 §1.3）：message.search / attachment.get 读 Telephony.Sms + Mms；
// message.draft 只拟稿（前台打开短信应用、后台发通知），message.send 用 SmsManager 真发，只在本 App 是默认助手时上报，三档 sms_send 组把关。
// 同文件的 SmsRows / NumberNames / NumberBook 给 SmsWatcher、CallLogCommands 复用（单条短信的形状、号码反查联系人名）。
package dev.yoli.pam.node

import android.Manifest
import android.app.Activity
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.database.Cursor
import android.net.Uri
import android.os.Build
import android.provider.ContactsContract
import android.provider.Telephony
import android.telephony.SmsManager
import android.util.Base64
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.long
import dev.yoli.pam.tr
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.ConcurrentHashMap

private const val DAY_MS = 86_400_000L
/** 有关键词默认近 3 个月、只浏览默认近 1 个月、窗口最长 1 年（Muse 同口径） */
private const val WINDOW_QUERY_MS = 90 * DAY_MS
private const val WINDOW_BROWSE_MS = 30 * DAY_MS
private const val WINDOW_MAX_MS = 365 * DAY_MS
/** 一次最多扫多少行：短信按 SQL 过滤后再按联系人过滤，彩信要逐条读 part，扫多了超时 */
private const val SMS_SCAN_MAX = 20_000
private const val MMS_SCAN_MAX = 1_000
private const val IMAGE_MAX_BYTES = 2 * 1024 * 1024
private const val DRAFT_ATTACH_MAX_BYTES = 2 * 1024 * 1024
private val MMS_PART_URI: Uri = Uri.parse("content://mms/part")

/** message.draft 草稿送没送到手机上，照实说（T-173：通知发不出去不说「已发通知」）。纯函数。 */
object DraftDelivery {
    fun note(opened: Boolean, wanted: Boolean, notified: Boolean): String = when {
        opened -> "已在手机上打开短信草稿，未发送；用户需要自己点发送"
        notified -> "已发通知，用户点开即是草稿，未发送；用户需要自己点发送"
        wanted -> "Familiar 在后台，手机上 Familiar 的系统通知被关了（权限或「设备操作」通知类别），草稿通知发不出去，没送到手机上；" +
            "请用户打开 Familiar 后再试，或在系统设置里打开 Familiar 的通知"
        else -> "Familiar 在后台，用户设置里关了这类系统通知，草稿没送到手机上；请用户打开 Familiar 后再试"
    }
}

class MessageCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "message.search",
            "搜索手机里的短信和彩信（收件箱、已发送），按时间倒序返回。\n" +
                "参数：query 正文关键词；contact 联系人名字或号码（名字会查通讯录换成号码再匹配，号码按尾号匹配，+86 前缀无所谓）；" +
                "start_date / end_date 是 ISO 日期或时间（如 2026-10-01 或 2026-10-01T08:00:00+08:00）；limit 默认 50、最大 200；offset 翻页用。\n" +
                "时间窗口：不给日期时，有 query 默认近 3 个月，只浏览默认近 1 个月；窗口最长 1 年，超过会从 end_date 往前截成 1 年并在 note 里说明。\n" +
                "结果：messages 每条有 message_id（sms:123 或 mms:456）、thread_id（同一会话相同）、address（对方号码）、contact_name（通讯录里的名字，查不到为 null）、" +
                "direction（in 收到 / out 发出）、body、timestamp_local（本地时区时间，向用户报时间时用这个，不要自己换算时区）、has_attachments、attachment_ids（彩信附件，用 message.attachment.get 取内容）。" +
                "truncated=true 时用 next_offset 继续翻页。验证码、密码的值在交给模型前已抹掉：验证码由用户本人在页面上输，不要转述或拿去填。",
            optional = mapOf(
                "query" to Arg("string", "正文关键词"),
                "contact" to Arg("string", "联系人名字或号码"),
                "start_date" to Arg("string", "开始，ISO 日期或时间"),
                "end_date" to Arg("string", "结束，ISO 日期或时间；只给日期时含当天"),
                "limit" to int("最多条数，默认 50，最大 200"),
                "offset" to int("跳过前多少条，翻页用，默认 0"),
            ),
            permissions = listOf("sms"),
            hitl = NodePolicy.Group.Sms,
        ),
        CommandSpec(
            "message.attachment.get",
            "取彩信附件内容。attachment_ids 来自 message.search 结果里的 attachment_ids，一次最多 10 个（数组，或 JSON 数组字符串，或逗号分隔）。\n" +
                "结果：attachments 每条有 attachment_id、message_id、mime、name、size（字节）；文本附件带 text；图片在 2 MB 以内带 base64，超过只给元数据并标 too_large=true；" +
                "其他类型（音视频、vCard 等）只给元数据。找不到的 id 标 found=false。",
            required = mapOf("attachment_ids" to Arg("array", "彩信附件 id 列表，最多 10 个")),
            permissions = listOf("sms"),
            hitl = NodePolicy.Group.Sms,
        ),
        CommandSpec(
            "message.draft",
            "拟一条短信草稿：App 在前台时直接打开系统短信应用并填好收件人和正文，在后台时发一条通知，用户点开就是这份草稿。本命令不会发送，用户要自己在短信应用里点发送。\n" +
                "参数：body 正文（必填）；recipients 号码列表（数组或逗号分隔）；contact_ids 通讯录联系人 id（来自 contacts.search），取其手机号；" +
                "resolve_name=true 时 recipients 里不是号码的条目按名字查通讯录，也可以直接传名字字符串；" +
                "attachments 可选，数组，每项 {mime_type, data_base64, filename}，总大小 2 MB 以内，有附件时用分享方式打开短信应用。\n" +
                "名字对应多个联系人时返回 ambiguous 和候选，问清用户是哪一位后再用 contact_ids 重试。结果里 opened=true 表示已在手机上打开，false 表示已发通知。",
            required = mapOf("body" to Arg("string", "短信正文")),
            optional = mapOf(
                "recipients" to Arg("array", "收件人号码（或 resolve_name 时的名字）"),
                "contact_ids" to Arg("array", "通讯录联系人 id"),
                "resolve_name" to Arg("boolean", "true：recipients 里的名字按通讯录解析；也可以直接给一个名字字符串"),
                "attachments" to Arg("array", "附件 [{mime_type, data_base64, filename}]"),
            ),
        ),
        CommandSpec(
            "message.send",
            "直接用本机 SIM 卡发送纯文本短信（真发，会产生费用，对方立即收到）。只在本 App 是手机默认助手时可用；每次发送前手机会按设置询问用户。\n" +
                "参数和 message.draft 相同：body 必填；recipients / contact_ids / resolve_name 至少给出一个收件人。不支持附件（彩信请用 message.draft 让用户自己发）。\n" +
                "长短信会自动拆分发送。结果 results 里每个收件人有 send_state：sent 运营商已接受、failed 发送失败（带 error）、unknown 没等到回执（可能已发出）。\n" +
                "不要自动重发：failed 或 unknown 时把情况告诉用户，由用户决定是否再发，避免对方收到重复短信。",
            required = mapOf("body" to Arg("string", "短信正文")),
            optional = mapOf(
                "recipients" to Arg("array", "收件人号码（或 resolve_name 时的名字）"),
                "contact_ids" to Arg("array", "通讯录联系人 id"),
                "resolve_name" to Arg("boolean", "true：recipients 里的名字按通讯录解析；也可以直接给一个名字字符串"),
                "attachments" to Arg("array", "不支持，传了会报 unsupported"),
            ),
            permissions = listOf("sms_send"),
            hitl = NodePolicy.Group.SmsSend,
            defaultAssistantOnly = true,
            durable = true,
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "message.search" -> search(p, x)
        "message.attachment.get" -> attachments(p, x)
        "message.draft" -> draft(p, x)
        "message.send" -> send(p, x)
        else -> invalid("不支持的命令：$command")
    }

    // ---- message.search ----

    private suspend fun search(p: JsonObject, x: NodeCtx): JsonObject {
        x.need(listOf(Manifest.permission.READ_SMS), tr(R.string.nd_message_perm_sms), "sms")
        val query = p.str("query")?.trim()?.takeIf { it.isNotEmpty() }
        val contact = p.str("contact")?.trim()?.takeIf { it.isNotEmpty() }
        val limit = (p.long("limit") ?: 50).toInt().coerceIn(1, 200)
        val offset = (p.long("offset") ?: 0).toInt().coerceIn(0, 10_000)
        val now = System.currentTimeMillis()
        val end = NodeExecutor.parseTime(p.str("end_date"), endOfDay = true) ?: now
        var start = NodeExecutor.parseTime(p.str("start_date")) ?: (end - if (query != null) WINDOW_QUERY_MS else WINDOW_BROWSE_MS)
        if (start > end) invalid("start_date 晚于 end_date")
        val notes = mutableListOf<String>()
        if (end - start > WINDOW_MAX_MS) {
            start = end - WINDOW_MAX_MS
            notes += "时间窗口超过 1 年，已截成 ${NodeExecutor.iso(start)} 到 ${NodeExecutor.iso(end)}；更早的请换 end_date 分段查"
        }

        // contact：号码直接用；名字查通讯录换成号码（要通讯录权限）
        val numbers: List<String>? = contact?.let { c ->
            if (NumberBook.looksLikeNumber(c)) listOf(c)
            else {
                x.need(listOf(Manifest.permission.READ_CONTACTS), tr(R.string.perm_contacts), "contacts")
                withContext(Dispatchers.IO) { NumberBook.byName(x.ctx, c).flatMap { it.numbers } }
            }
        }
        if (numbers != null && numbers.isEmpty()) {
            return jsonOf("count" to 0, "messages" to JsonArray(emptyList()), "truncated" to false,
                "note" to "通讯录里没找到「$contact」的号码；可以直接用号码搜")
        }

        val want = offset + limit + 1
        return withContext(Dispatchers.IO) {
            val names = NumberNames(x.ctx)
            val sms = scanSms(x.ctx, query, numbers, start, end, want, names)
            val mms = scanMms(x.ctx, query, numbers, start, end, want, names)
            if (sms.second) notes += "短信扫描到上限 $SMS_SCAN_MAX 条，结果可能不全，请缩小时间窗口"
            if (mms.second) notes += "彩信扫描到上限 $MMS_SCAN_MAX 条，结果可能不全，请缩小时间窗口"
            val merged = (sms.first + mms.first).sortedByDescending { it.first }.map { it.second }
            val page = merged.drop(offset).take(limit)
            val truncated = merged.size > offset + limit
            val partial = runCatching { SmsAccess.partialReason(x.ctx) }.getOrNull()
            SmsAccess.searchNote(partial)?.let { notes.add(0, it) }
            jsonOf(
                "partial" to partial?.let { true },
                "partial_reason" to partial,
                "count" to page.size,
                "messages" to JsonArray(page),
                "truncated" to truncated,
                "next_offset" to if (truncated) offset + limit else null,
                "window" to jsonOf("start" to NodeExecutor.iso(start), "end" to NodeExecutor.iso(end)),
                "note" to notes.takeIf { it.isNotEmpty() }?.joinToString("；"),
            )
        }
    }

    /** 返回 (时间, 条目) 列表和是否扫到上限 */
    private fun scanSms(ctx: Context, query: String?, numbers: List<String>?, start: Long, end: Long, want: Int, names: NumberNames): Pair<List<Pair<Long, JsonObject>>, Boolean> {
        // 时间范围直接写数字，不绑定（原因见 DataBackfill.smsWindow）；关键词是文本，照旧绑定
        val sel = StringBuilder("${Telephony.Sms.DATE} >= $start AND ${Telephony.Sms.DATE} <= $end AND ${Telephony.Sms.TYPE} != ${Telephony.Sms.MESSAGE_TYPE_DRAFT}")
        val args = mutableListOf<String>()
        if (query != null) { sel.append(" AND ${Telephony.Sms.BODY} LIKE ? ESCAPE '\\'"); args += "%" + likeEscape(query) + "%" }
        val out = mutableListOf<Pair<Long, JsonObject>>()
        var scanned = 0
        ctx.contentResolver.query(Telephony.Sms.CONTENT_URI, SmsRows.COLS, sel.toString(), args.toTypedArray().takeIf { it.isNotEmpty() }, "${Telephony.Sms.DATE} DESC")?.use { c ->
            while (c.moveToNext()) {
                if (++scanned > SMS_SCAN_MAX) return out to true
                val addr = c.getString(2) ?: ""
                if (numbers != null && numbers.none { NumberBook.same(it, addr) }) continue
                out += c.getLong(4) to SmsRows.item(c, names)
                if (out.size >= want) break
            }
        }
        return out to false
    }

    private fun scanMms(ctx: Context, query: String?, numbers: List<String>?, start: Long, end: Long, want: Int, names: NumberNames): Pair<List<Pair<Long, JsonObject>>, Boolean> {
        // 彩信 date 列是秒
        val sel = "${Telephony.Mms.DATE} >= ${start / 1000} AND ${Telephony.Mms.DATE} <= ${end / 1000 + 1} AND ${Telephony.Mms.MESSAGE_BOX} IN (${Telephony.Mms.MESSAGE_BOX_INBOX}, ${Telephony.Mms.MESSAGE_BOX_SENT}, ${Telephony.Mms.MESSAGE_BOX_OUTBOX})"
        val cols = arrayOf(Telephony.Mms._ID, Telephony.Mms.THREAD_ID, Telephony.Mms.DATE, Telephony.Mms.MESSAGE_BOX)
        val out = mutableListOf<Pair<Long, JsonObject>>()
        var scanned = 0
        ctx.contentResolver.query(Telephony.Mms.CONTENT_URI, cols, sel, null, "${Telephony.Mms.DATE} DESC")?.use { c ->
            while (c.moveToNext()) {
                if (++scanned > MMS_SCAN_MAX) return out to true
                val id = c.getLong(0)
                val ms = c.getLong(2) * 1000
                if (ms < start || ms > end) continue
                val incoming = c.getInt(3) == Telephony.Mms.MESSAGE_BOX_INBOX
                val addrs = mmsAddresses(ctx, id, incoming)
                if (numbers != null && addrs.none { a -> numbers.any { NumberBook.same(it, a) } }) continue
                val (body, attach) = mmsParts(ctx, id)
                if (query != null && !body.contains(query, ignoreCase = true)) continue
                val address = addrs.joinToString(", ")
                out += ms to jsonOf(
                    "message_id" to "mms:$id",
                    "thread_id" to c.getLong(1).toString(),
                    "address" to address,
                    "contact_name" to addrs.mapNotNull { names.of(it) }.distinct().joinToString(", ").ifEmpty { null },
                    "direction" to if (incoming) "in" else "out",
                    "body" to body,
                    "timestamp_local" to NodeExecutor.iso(ms),
                    "has_attachments" to attach.isNotEmpty(),
                    "attachment_ids" to attach,
                )
                if (out.size >= want) break
            }
        }
        return out to false
    }

    /** 收到的取发件人（type 137 FROM），发出的取收件人（151 TO）；insert-address-token 是占位，跳过 */
    private fun mmsAddresses(ctx: Context, id: Long, incoming: Boolean): List<String> {
        val want = if (incoming) 137 else 151
        val out = mutableListOf<String>()
        ctx.contentResolver.query(Uri.parse("content://mms/$id/addr"), arrayOf("address", "type"), null, null, null)?.use { c ->
            while (c.moveToNext()) {
                val a = c.getString(0) ?: continue
                if (c.getInt(1) == want && a != "insert-address-token" && a !in out) out += a
            }
        }
        return out
    }

    /** 正文（text/plain 拼起来）和附件 part id（除去 smil 和正文） */
    private fun mmsParts(ctx: Context, id: Long): Pair<String, List<String>> {
        val text = StringBuilder()
        val attach = mutableListOf<String>()
        ctx.contentResolver.query(MMS_PART_URI, arrayOf("_id", "ct", "text"), "mid = ?", arrayOf(id.toString()), null)?.use { c ->
            while (c.moveToNext()) {
                val ct = c.getString(1) ?: ""
                when {
                    ct == "application/smil" -> {}
                    ct == "text/plain" && text.isEmpty() -> text.append(c.getString(2) ?: "")
                    else -> attach += c.getLong(0).toString()
                }
            }
        }
        return text.toString() to attach
    }

    // ---- message.attachment.get ----

    private suspend fun attachments(p: JsonObject, x: NodeCtx): JsonObject {
        val ids = listParam(p, "attachment_ids")
        if (ids.isEmpty()) invalid("缺少 attachment_ids")
        if (ids.size > 10) invalid("attachment_ids 一次最多 10 个，收到 ${ids.size} 个")
        ids.firstOrNull { it.toLongOrNull() == null }?.let { invalid("attachment_id 应是数字（彩信 part id）：$it") }
        x.need(listOf(Manifest.permission.READ_SMS), tr(R.string.nd_message_perm_sms), "sms")
        return withContext(Dispatchers.IO) {
            val list = ids.map { part(x.ctx, it) }
            jsonOf("count" to list.size, "attachments" to JsonArray(list))
        }
    }

    private fun part(ctx: Context, id: String): JsonObject {
        val row = ctx.contentResolver.query(MMS_PART_URI, arrayOf("_id", "mid", "ct", "name", "fn", "cl", "text"), "_id = ?", arrayOf(id), null)?.use { c ->
            if (!c.moveToFirst()) null
            else listOf(c.getString(1), c.getString(2), c.getString(3) ?: c.getString(4) ?: c.getString(5), c.getString(6))
        } ?: return jsonOf("attachment_id" to id, "found" to false)
        val (mid, mime, name, inlineText) = row
        val base = arrayOf<Pair<String, Any?>>("attachment_id" to id, "found" to true, "message_id" to "mms:$mid", "mime" to (mime ?: ""), "name" to name)
        val ct = mime ?: ""
        // 文本：part 表里的 text 列；没有就读流
        if (ct.startsWith("text/")) {
            val t = inlineText ?: readBytes(ctx, id, IMAGE_MAX_BYTES).first?.toString(Charsets.UTF_8) ?: ""
            return jsonOf(*base, "size" to t.toByteArray().size, "text" to t)
        }
        if (ct.startsWith("image/")) {
            val (bytes, size) = readBytes(ctx, id, IMAGE_MAX_BYTES)
            return if (bytes != null) jsonOf(*base, "size" to size, "base64" to Base64.encodeToString(bytes, Base64.NO_WRAP))
            else jsonOf(*base, "size" to size, "too_large" to true, "note" to "图片超过 2 MB，只给元数据")
        }
        return jsonOf(*base, "size" to readBytes(ctx, id, 0).second, "note" to "这种类型只给元数据")
    }

    /** 读 part 内容：不超过 keep 字节时返回内容，否则只数大小（数到 50 MB 为止）；读不到返回 (null, -1) */
    private fun readBytes(ctx: Context, id: String, keep: Int): Pair<ByteArray?, Long> = runCatching {
        ctx.contentResolver.openInputStream(Uri.parse("content://mms/part/$id"))?.use { ins ->
            val buf = ByteArray(64 * 1024)
            val bos = ByteArrayOutputStream()
            var total = 0L
            while (total < 50L * 1024 * 1024) {
                val n = ins.read(buf)
                if (n < 0) break
                if (total + n <= keep) bos.write(buf, 0, n)
                total += n
            }
            (if (total <= keep) bos.toByteArray() else null) to total
        } ?: (null to -1L)
    }.getOrDefault(null to -1L)

    // ---- message.draft / message.send ----

    private suspend fun draft(p: JsonObject, x: NodeCtx): JsonObject {
        val body = p.str("body") ?: invalid("缺少 body")
        val to = recipients(p, x)
        val files = draftAttachments(x.ctx, p)
        val numbers = to.map { it.first }
        val intent = (if (files.isEmpty()) {
            Intent(Intent.ACTION_SENDTO, Uri.parse("smsto:" + numbers.joinToString(";"))).putExtra("sms_body", body)
        } else {
            // 带附件：分享给默认短信应用（address / sms_body 是各家短信应用通用的 extra）
            val uris = ArrayList(files.map { FileProvider.getUriForFile(x.ctx, "${x.ctx.packageName}.fileprovider", it.first) })
            val mimes = files.map { it.second }.distinct()
            (if (uris.size == 1) Intent(Intent.ACTION_SEND).putExtra(Intent.EXTRA_STREAM, uris[0])
            else Intent(Intent.ACTION_SEND_MULTIPLE).putParcelableArrayListExtra(Intent.EXTRA_STREAM, uris)).apply {
                type = if (mimes.size == 1) mimes[0] else "*/*"
                putExtra("address", numbers.joinToString(";"))
                putExtra("sms_body", body)
                putExtra(Intent.EXTRA_TEXT, body)
                Telephony.Sms.getDefaultSmsPackage(x.ctx)?.let { setPackage(it) }
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
        }).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        // 前台直接打开短信应用；后台发通知，点开即是草稿（不发送）
        val opened = withContext(Dispatchers.Main) {
            if (x.isForeground()) runCatching { x.ctx.startActivity(intent) }.isSuccess else false
        }
        // 后台的草稿通知算「等你处理的事」：用户在「推到系统通知的事」里关了这类就不发（docs/design/push.md）；
        // 系统通知权限或设备操作渠道被关时发不出去，照实说没送到（T-173）
        val wanted = !opened && dev.yoli.pam.service.NotifyPrefs.pushes(x.ctx, "blocked")
        val notified = wanted && x.notifier.smsDraft(numbers.joinToString(", "), body, intent)
        return jsonOf(
            "drafted" to (opened || notified), "sent" to false, "opened" to opened, "notified" to notified,
            "recipients" to JsonArray(to.map { jsonOf("number" to it.first, "name" to it.second) }),
            "attachment_count" to files.size,
            "note" to DraftDelivery.note(opened, wanted, notified),
        )
    }

    private suspend fun send(p: JsonObject, x: NodeCtx): JsonObject {
        val body = p.str("body")?.takeIf { it.isNotEmpty() } ?: invalid("缺少 body")
        if (listParam(p, "attachments").isNotEmpty() || objsParam(p, "attachments").isNotEmpty())
            fail("unsupported", "message.send 只支持纯文本短信；要发图片等彩信请用 message.draft 让用户在短信应用里自己发送")
        val to = recipients(p, x)
        if (to.isEmpty()) invalid("没有收件人：recipients、contact_ids、resolve_name 至少给一个")
        x.need(listOf(Manifest.permission.SEND_SMS), tr(R.string.nd_message_perm_sms_send), "sms_send")
        val ctx = x.ctx
        val sm = smsManager(ctx) ?: fail("unavailable", "这台手机没有可用的短信服务（没插 SIM 卡或不支持短信）")
        val parts = sm.divideMessage(body)
        val action = "${ctx.packageName}.SMS_SENT.${System.nanoTime()}"
        val base = (System.nanoTime() and 0x3FFFFFFF).toInt()
        // 每个分段一个回执：idx = 收件人序号 * 1000 + 分段序号
        val codes = ConcurrentHashMap<Int, Int>()
        // 先把全部回执号放进去再发，回执广播（主线程）和这里不会同时改集合结构
        val expected: MutableSet<Int> = ConcurrentHashMap.newKeySet<Int>().apply { to.indices.forEach { r -> parts.indices.forEach { add(r * 1000 + it) } } }
        val errors = ConcurrentHashMap<Int, String>()
        val done = CompletableDeferred<Unit>()
        val rx = object : BroadcastReceiver() {
            override fun onReceive(c: Context, i: Intent) {
                codes[i.getIntExtra("idx", -1)] = resultCode
                if (codes.keys.containsAll(expected)) done.complete(Unit)
            }
        }
        ContextCompat.registerReceiver(ctx, rx, IntentFilter(action), ContextCompat.RECEIVER_NOT_EXPORTED)
        try {
            to.forEachIndexed { r, (number, _) ->
                val intents = ArrayList<PendingIntent>()
                for (k in parts.indices) {
                    val idx = r * 1000 + k
                    intents += PendingIntent.getBroadcast(ctx, base + idx, Intent(action).setPackage(ctx.packageName).putExtra("idx", idx),
                        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_ONE_SHOT)
                }
                runCatching { sm.sendMultipartTextMessage(number, null, parts, intents, null) }
                    .onFailure { e -> errors[r] = e.message ?: e.javaClass.simpleName; parts.indices.forEach { expected.remove(r * 1000 + it) } }
            }
            if (codes.keys.containsAll(expected)) done.complete(Unit)
            withTimeoutOrNull((x.remainingMs() - 2_000).coerceAtLeast(1_000)) { done.await() }
        } finally {
            runCatching { ctx.unregisterReceiver(rx) }
        }
        val results = to.mapIndexed { r, (number, name) ->
            val got = parts.indices.map { codes[r * 1000 + it] }
            val (state, err) = when {
                errors[r] != null -> "failed" to errors[r]
                got.any { it != null && it != Activity.RESULT_OK } -> "failed" to smsError(got.first { it != null && it != Activity.RESULT_OK }!!)
                got.all { it == Activity.RESULT_OK } -> "sent" to null
                else -> "unknown" to "没等到运营商回执，可能已发出"
            }
            jsonOf("number" to number, "name" to name, "send_state" to state, "error" to err)
        }
        val sent = results.count { it.str("send_state") == "sent" }
        return jsonOf(
            "count" to results.size, "sent_count" to sent, "parts" to parts.size,
            "results" to JsonArray(results),
            "note" to if (sent == results.size) "已发送" else "有收件人没确认发出；不要自动重发，把情况告诉用户由用户决定",
        )
    }

    @Suppress("DEPRECATION")
    private fun smsManager(ctx: Context): SmsManager? =
        if (Build.VERSION.SDK_INT >= 31) ctx.getSystemService(SmsManager::class.java) else SmsManager.getDefault()

    private fun smsError(code: Int): String = when (code) {
        SmsManager.RESULT_ERROR_GENERIC_FAILURE -> "generic_failure"
        SmsManager.RESULT_ERROR_RADIO_OFF -> "radio_off（飞行模式或无信号）"
        SmsManager.RESULT_ERROR_NULL_PDU -> "null_pdu"
        SmsManager.RESULT_ERROR_NO_SERVICE -> "no_service（无服务）"
        else -> "error_$code"
    }

    /** 收件人 (号码, 名字)：recipients 里的号码直接用；名字在 resolve_name 时查通讯录；contact_ids 取联系人号码 */
    private suspend fun recipients(p: JsonObject, x: NodeCtx): List<Pair<String, String?>> {
        val raw = listParam(p, "recipients")
        val rn = p["resolve_name"] as? JsonPrimitive
        val resolveFlag = rn?.booleanOrNull == true
        val extraName = rn?.takeIf { it.isString && it.booleanOrNull == null }?.contentOrNull?.trim()?.takeIf { it.isNotEmpty() }
        val names = raw.filterNot { NumberBook.looksLikeNumber(it) }
        if (names.isNotEmpty() && !resolveFlag) invalid("recipients 里「${names.joinToString("、")}」不是号码；要按名字查通讯录请传 resolve_name=true")
        val toResolve = names + listOfNotNull(extraName)
        val ids = listParam(p, "contact_ids")
        val out = LinkedHashMap<String, String?>()
        raw.filter { NumberBook.looksLikeNumber(it) }.forEach { out.putIfAbsent(it, null) }
        if (toResolve.isNotEmpty() || ids.isNotEmpty()) {
            x.need(listOf(Manifest.permission.READ_CONTACTS), tr(R.string.perm_contacts), "contacts")
            withContext(Dispatchers.IO) {
                for (n in toResolve) {
                    val hits = NumberBook.byName(x.ctx, n).filter { it.numbers.isNotEmpty() }
                    val exact = hits.filter { it.name.equals(n, ignoreCase = true) }
                    val pick = when {
                        exact.size == 1 -> exact[0]
                        hits.size == 1 -> hits[0]
                        hits.isEmpty() -> fail("not_found", "通讯录里没找到「$n」的号码；请让用户提供号码")
                        else -> fail("ambiguous", "「$n」对应多个联系人：" +
                            hits.take(10).joinToString("；") { "${it.name}（contact_id ${it.id}，${it.numbers.joinToString("/")}）" } +
                            "。问清用户是哪一位后用 contact_ids 重试")
                    }
                    out.putIfAbsent(pick.best, pick.name)
                }
                for (id in ids) {
                    val c = NumberBook.byId(x.ctx, id) ?: fail("not_found", "通讯录里没有 contact_id $id，或这个联系人没有号码")
                    out.putIfAbsent(c.best, c.name)
                }
            }
        }
        return out.entries.map { it.key to it.value }
    }

    /** 草稿附件写进 cache/files/sms/（FileProvider 已暴露 cache/files/），总大小 ≤ 2 MB */
    private fun draftAttachments(ctx: Context, p: JsonObject): List<Pair<File, String>> {
        val items = objsParam(p, "attachments")
        if (items.isEmpty()) {
            if (listParam(p, "attachments").isNotEmpty()) invalid("attachments 每项应是 {mime_type, data_base64, filename}")
            return emptyList()
        }
        val dir = File(ctx.cacheDir, "files/sms").apply { mkdirs() }
        SmsDraftFiles.sweep(dir, System.currentTimeMillis()) // 以前拟稿留下的附件（可能是照片 / 文档）不在缓存里一直放着
        var total = 0
        return items.mapIndexed { i, a ->
            val mime = a.str("mime_type") ?: a.str("mime") ?: invalid("attachments[$i] 缺少 mime_type")
            val data = a.str("data_base64") ?: a.str("base64") ?: invalid("attachments[$i] 缺少 data_base64")
            val bytes = runCatching { Base64.decode(data, Base64.DEFAULT) }.getOrElse { invalid("attachments[$i] 的 data_base64 不是合法 base64") }
            total += bytes.size
            if (total > DRAFT_ATTACH_MAX_BYTES) invalid("附件总大小超过 2 MB，彩信发不出去；请压缩或减少附件")
            val name = (a.str("filename") ?: "attachment_$i").replace(Regex("[^A-Za-z0-9._-]"), "_").take(80)
            val f = File(dir, "${System.currentTimeMillis()}_$name").apply { writeBytes(bytes) }
            f to mime
        }
    }
}

/** message.draft 带附件时写进 cache/files/sms/ 的临时文件：短信应用读完就没用了，但没人删。每次拟稿前把超过 [KEEP_MS] 的清掉（给短信应用留足读取时间）。 */
internal object SmsDraftFiles {
    const val KEEP_MS = 24 * 3_600_000L

    /** 返回删了几个；目录不存在、删不掉都不抛 */
    fun sweep(dir: File, now: Long, keepMs: Long = KEEP_MS): Int =
        dir.listFiles { f -> f.isFile }.orEmpty().count { f -> now - f.lastModified() > keepMs && runCatching { f.delete() }.getOrDefault(false) }
}

// ---- 参数小工具：数组参数也接受 JSON 数组字符串 / 逗号分隔字符串 ----

private fun paramElements(p: JsonObject, key: String): List<JsonElement> = when (val v = p[key]) {
    is JsonArray -> v
    is JsonObject -> listOf(v)
    is JsonPrimitive -> {
        val s = v.contentOrNull?.trim().orEmpty()
        when {
            s.isEmpty() -> emptyList()
            s.startsWith("[") || s.startsWith("{") -> runCatching { Json.parseToJsonElement(s) }.getOrNull()
                .let { e -> if (e is JsonArray) e else if (e is JsonObject) listOf(e) else invalid("$key 不是合法 JSON") }
            else -> s.split(',', ';', '，', '；').map { JsonPrimitive(it.trim()) }.filter { it.content.isNotEmpty() }
        }
    }
    else -> emptyList()
}

private fun listParam(p: JsonObject, key: String): List<String> =
    paramElements(p, key).mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.trim()?.takeIf { s -> s.isNotEmpty() } }

private fun objsParam(p: JsonObject, key: String): List<JsonObject> = paramElements(p, key).mapNotNull { it as? JsonObject }

private fun likeEscape(s: String) = s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

/** 单条短信的形状：message.search 和 SmsWatcher 共用。查询列固定为 COLS 的顺序 */
internal object SmsRows {
    val COLS = arrayOf(Telephony.Sms._ID, Telephony.Sms.THREAD_ID, Telephony.Sms.ADDRESS, Telephony.Sms.BODY, Telephony.Sms.DATE, Telephony.Sms.TYPE)

    fun item(c: Cursor, names: NumberNames): JsonObject {
        val addr = c.getString(2) ?: ""
        return jsonOf(
            "message_id" to "sms:${c.getLong(0)}",
            "thread_id" to c.getLong(1).toString(),
            "address" to addr,
            "contact_name" to names.of(addr),
            "direction" to if (c.getInt(5) == Telephony.Sms.MESSAGE_TYPE_INBOX) "in" else "out",
            "body" to (c.getString(3) ?: ""),
            "timestamp_local" to NodeExecutor.iso(c.getLong(4)),
            "has_attachments" to false,
            "attachment_ids" to emptyList<String>(),
        )
    }
}

/** 号码反查通讯录名字：没有 READ_CONTACTS 时一律 null；同一次调用内缓存 */
internal class NumberNames(private val ctx: Context) {
    private val ok = ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_CONTACTS) == PackageManager.PERMISSION_GRANTED
    private val cache = HashMap<String, String?>()

    fun of(number: String): String? {
        if (!ok || number.isBlank()) return null
        return cache.getOrPut(number) {
            runCatching {
                ctx.contentResolver.query(Uri.withAppendedPath(ContactsContract.PhoneLookup.CONTENT_FILTER_URI, Uri.encode(number)),
                    arrayOf(ContactsContract.PhoneLookup.DISPLAY_NAME), null, null, null)?.use { c -> if (c.moveToFirst()) c.getString(0) else null }
            }.getOrNull()
        }
    }
}

/** 通讯录按名字 / id 查号码（调用方已拿到 READ_CONTACTS） */
internal object NumberBook {
    class Person(val id: String, val name: String, val numbers: List<String>, val best: String)

    fun looksLikeNumber(s: String): Boolean = s.count { it.isDigit() } >= 3 && s.all { it.isDigit() || it in "+-() " }

    /** 同一号码：去掉非数字后，较短的一方是另一方的尾号（兼容 +86 / 0086 前缀），短于 5 位要求完全相等 */
    fun same(a: String, b: String): Boolean {
        val x = a.filter { it.isDigit() }
        val y = b.filter { it.isDigit() }
        if (x.isEmpty() || y.isEmpty()) return false
        if (x.length < 5 || y.length < 5) return x == y
        return x.endsWith(y) || y.endsWith(x)
    }

    private val COLS = arrayOf(
        ContactsContract.CommonDataKinds.Phone.CONTACT_ID, ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
        ContactsContract.CommonDataKinds.Phone.NUMBER, ContactsContract.CommonDataKinds.Phone.TYPE,
        ContactsContract.CommonDataKinds.Phone.IS_SUPER_PRIMARY,
    )

    fun byName(ctx: Context, name: String): List<Person> =
        collect(ctx.contentResolver.query(Uri.withAppendedPath(ContactsContract.CommonDataKinds.Phone.CONTENT_FILTER_URI, Uri.encode(name)), COLS, null, null, null))

    fun byId(ctx: Context, id: String): Person? =
        collect(ctx.contentResolver.query(ContactsContract.CommonDataKinds.Phone.CONTENT_URI, COLS,
            "${ContactsContract.CommonDataKinds.Phone.CONTACT_ID} = ?", arrayOf(id), null)).firstOrNull()

    /** 按联系人聚合；首选号码：设为默认的 > 手机 > 第一个 */
    private fun collect(cursor: Cursor?): List<Person> {
        data class Row(val number: String, val type: Int, val primary: Boolean)
        val by = LinkedHashMap<String, Pair<String, MutableList<Row>>>()
        cursor?.use { c ->
            while (c.moveToNext()) {
                val num = c.getString(2)?.takeIf { it.isNotBlank() } ?: continue
                val e = by.getOrPut(c.getLong(0).toString()) { (c.getString(1) ?: "") to mutableListOf() }
                if (e.second.none { same(it.number, num) }) e.second += Row(num, c.getInt(3), c.getInt(4) != 0)
            }
        }
        return by.map { (id, v) ->
            val rows = v.second
            val best = rows.firstOrNull { it.primary } ?: rows.firstOrNull { it.type == ContactsContract.CommonDataKinds.Phone.TYPE_MOBILE } ?: rows.first()
            Person(id, v.first, rows.map { it.number }, best.number)
        }
    }
}
