// 通讯录命令（照 Muse contacts.*，muse-android 逆向 §1.3）：contacts.search 读，contacts.create / update / delete 写。
// 用法：NodeExecutor.modules 里登记 ContactsCommands()；读走三档组 Contacts，写走 ContactsWrite；写用 ContentProviderOperation，每个联系人一批（单个失败不影响别的）。
// ContactsData 是查询/成型的公共部分，ContactsWatcher 上报变化时用同一个形状。
package dev.yoli.pam.node

import android.Manifest
import android.content.ContentProviderOperation
import android.content.ContentUris
import android.content.Context
import android.net.Uri
import android.provider.ContactsContract
import android.provider.ContactsContract.CommonDataKinds.BaseTypes
import android.provider.ContactsContract.CommonDataKinds.Email
import android.provider.ContactsContract.CommonDataKinds.Note
import android.provider.ContactsContract.CommonDataKinds.Organization
import android.provider.ContactsContract.CommonDataKinds.Phone
import android.provider.ContactsContract.CommonDataKinds.StructuredName
import android.provider.ContactsContract.Contacts
import android.provider.ContactsContract.Data
import android.provider.ContactsContract.RawContacts
import dev.yoli.pam.R
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

/** 通讯录、日历写命令共用的批量参数解析（xxx_json 参数），单项错误用 PimArgs.ItemError */
internal object PimArgs {
    /** 一次写命令最多处理多少项 */
    const val MAX_ITEMS = 50

    /** 单项出错（不影响同一批的其他项），message 写给模型看 */
    class ItemError(msg: String) : Exception(msg)

    /** xxx_json 参数：可以是 JSON 字符串，也可以直接是数组 / 单个对象 */
    fun items(p: JsonObject, key: String, required: Boolean = true): List<JsonObject> {
        val v = p[key]
        if (v == null || v is JsonNull) { if (required) invalid("缺少 $key") else return emptyList() }
        val e = if (v is JsonPrimitive && v.isString) {
            if (v.content.isBlank()) { if (required) invalid("$key 为空") else return emptyList() }
            runCatching { Json.parseToJsonElement(v.content) }.getOrElse { invalid("$key 不是合法 JSON：${it.message}") }
        } else v
        val list = when (e) {
            is JsonArray -> e.mapIndexed { i, el -> el as? JsonObject ?: invalid("$key 第 ${i + 1} 项不是对象") }
            is JsonObject -> listOf(e)
            else -> invalid("$key 应是对象数组")
        }
        if (required && list.isEmpty()) invalid("$key 是空数组")
        if (list.size > MAX_ITEMS) invalid("$key 一次最多 $MAX_ITEMS 项，当前 ${list.size} 项，请分批")
        return list
    }

    /** 基本值的文本；对象 / 数组 / null 返回 null */
    fun prim(e: JsonElement?): String? = (e as? JsonPrimitive)?.takeIf { it !is JsonNull }?.contentOrNull
}

/** 联系人 id：数字或数字字符串 */
private fun JsonObject.contactId(): Long =
    str("contact_id")?.trim()?.toLongOrNull() ?: throw PimArgs.ItemError("缺少或无效的 contact_id（用 contacts.search 返回的 contact_id）")

internal object ContactsData {
    /** 对外的类型名 ↔ 系统类型；不在表里的按自定义标签（TYPE_CUSTOM + LABEL）存 */
    val PHONE_TYPES = linkedMapOf(
        "mobile" to Phone.TYPE_MOBILE, "home" to Phone.TYPE_HOME, "work" to Phone.TYPE_WORK, "main" to Phone.TYPE_MAIN,
        "work_mobile" to Phone.TYPE_WORK_MOBILE, "fax_work" to Phone.TYPE_FAX_WORK, "fax_home" to Phone.TYPE_FAX_HOME,
        "pager" to Phone.TYPE_PAGER, "other" to Phone.TYPE_OTHER,
    )
    val EMAIL_TYPES = linkedMapOf("home" to Email.TYPE_HOME, "work" to Email.TYPE_WORK, "mobile" to Email.TYPE_MOBILE, "other" to Email.TYPE_OTHER)

    private fun typeName(map: Map<String, Int>, type: Int, label: String?): String =
        if (type == BaseTypes.TYPE_CUSTOM) label?.takeIf { it.isNotBlank() } ?: "custom"
        else map.entries.firstOrNull { it.value == type }?.key ?: "other"

    /** 按姓名、电话、邮箱匹配，按姓名命中优先，最多 cap 个 id */
    fun searchIds(ctx: Context, query: String, cap: Int): List<Long> {
        val ids = LinkedHashSet<Long>()
        val q = Uri.encode(query)
        fun collect(uri: Uri, col: String) = runCatching {
            ctx.contentResolver.query(uri, arrayOf(col), null, null, null)?.use { c ->
                while (c.moveToNext() && ids.size < cap) ids += c.getLong(0)
            }
        }
        collect(Uri.withAppendedPath(Contacts.CONTENT_FILTER_URI, q), Contacts._ID)
        if (ids.size < cap) collect(Uri.withAppendedPath(Phone.CONTENT_FILTER_URI, q), Phone.CONTACT_ID)
        if (ids.size < cap) collect(Uri.withAppendedPath(Email.CONTENT_FILTER_URI, q), Email.CONTACT_ID)
        return ids.toList()
    }

    /** 按 id 取完整条目，顺序同 ids；已不存在的跳过 */
    fun load(ctx: Context, ids: List<Long>): List<JsonObject> {
        if (ids.isEmpty()) return emptyList()
        val inIds = ids.joinToString(",")
        class Row(val name: String, val starred: Boolean, val updated: Long) {
            val phones = mutableListOf<JsonObject>(); val seenPhones = mutableSetOf<String>()
            val emails = mutableListOf<JsonObject>(); val seenEmails = mutableSetOf<String>()
            var company = ""; var title = ""; var note = ""
        }
        val rows = HashMap<Long, Row>()
        ctx.contentResolver.query(
            Contacts.CONTENT_URI,
            arrayOf(Contacts._ID, Contacts.DISPLAY_NAME_PRIMARY, Contacts.STARRED, Contacts.CONTACT_LAST_UPDATED_TIMESTAMP),
            "${Contacts._ID} IN ($inIds)", null, null,
        )?.use { c ->
            while (c.moveToNext()) rows[c.getLong(0)] = Row(c.getString(1) ?: "", c.getInt(2) == 1, c.getLong(3))
        }
        if (rows.isEmpty()) return emptyList()
        val mimes = arrayOf(Phone.CONTENT_ITEM_TYPE, Email.CONTENT_ITEM_TYPE, Organization.CONTENT_ITEM_TYPE, Note.CONTENT_ITEM_TYPE)
        ctx.contentResolver.query(
            Data.CONTENT_URI,
            arrayOf(Data.CONTACT_ID, Data.MIMETYPE, Data.DATA1, Data.DATA2, Data.DATA3, Data.DATA4),
            "${Data.CONTACT_ID} IN ($inIds) AND ${Data.MIMETYPE} IN (?,?,?,?)", mimes, "${Data.IS_SUPER_PRIMARY} DESC, ${Data.IS_PRIMARY} DESC",
        )?.use { c ->
            while (c.moveToNext()) {
                val r = rows[c.getLong(0)] ?: continue
                val v = c.getString(2)?.trim().orEmpty()
                if (v.isEmpty()) continue
                when (c.getString(1)) {
                    Phone.CONTENT_ITEM_TYPE -> {
                        // 同一号码在多个账户里各存一份时只报一次（按数字和 + 比较）
                        val key = v.filter { it.isDigit() || it == '+' }.ifEmpty { v }
                        if (r.seenPhones.add(key)) r.phones += jsonOf("number" to v, "type" to typeName(PHONE_TYPES, c.getInt(3), c.getString(4)))
                    }
                    Email.CONTENT_ITEM_TYPE ->
                        if (r.seenEmails.add(v.lowercase())) r.emails += jsonOf("address" to v, "type" to typeName(EMAIL_TYPES, c.getInt(3), c.getString(4)))
                    Organization.CONTENT_ITEM_TYPE -> if (r.company.isEmpty()) { r.company = v; r.title = c.getString(5)?.trim().orEmpty() }
                    Note.CONTENT_ITEM_TYPE -> if (r.note.isEmpty()) r.note = v
                }
            }
        }
        return ids.mapNotNull { id ->
            val r = rows[id] ?: return@mapNotNull null
            jsonOf(
                "contact_id" to id.toString(),
                "name" to r.name,
                "phones" to JsonArray(r.phones),
                "emails" to JsonArray(r.emails),
                "organization" to r.company,
                "job_title" to r.title,
                "note" to r.note,
                "starred" to r.starred,
                "last_updated" to (if (r.updated > 0) NodeExecutor.iso(r.updated) else null),
            )
        }
    }
}

class ContactsCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "contacts.search",
            "搜索手机通讯录。query 填姓名（全名或部分，中文、拼音首字母按系统支持）、电话号码片段或邮箱片段。" +
                "返回 contacts 数组，每项：contact_id（后续 update / delete 用）、name、phones[{number, type}]、emails[{address, type}]、" +
                "organization（公司）、job_title、note、starred、last_updated（本地时区 ISO 时间）。" +
                "type 取值 mobile / home / work / main / work_mobile / fax_work / fax_home / pager / other，或用户自定义的标签原文。" +
                "姓名命中的排在前面；count 是本页条数，truncated=true 时用 next_offset 翻页。" +
                "同一个人可能有多个号码，给用户发消息或打电话前如果有多个手机号要先问清用哪个；搜不到时换更短的关键词或只搜姓再试，不要编造号码。",
            required = mapOf("query" to str("姓名、电话或邮箱的全部或部分")),
            optional = mapOf("limit" to int("每页最多条数，默认 20，上限 100"), "offset" to int("从第几条开始，默认 0，翻页用上次的 next_offset")),
            permissions = listOf("contacts"),
            hitl = NodePolicy.Group.Contacts,
        ),
        CommandSpec(
            "contacts.create",
            "在手机通讯录新建联系人（存在本机，不挂任何同步账户）。contacts_json 是数组（JSON 字符串或直接传数组都行），一次最多 ${PimArgs.MAX_ITEMS} 个，每项：" +
                "name（必填，显示名，如「张三」）、phones（可选，数组，每项 {number, type} 或直接写号码字符串，type 默认 mobile）、" +
                "emails（可选，数组，每项 {address, type} 或直接写地址，type 默认 other）、organization（可选，公司名；也可写 {company, title}）、" +
                "job_title（可选，职位）、note（可选，备注）。" +
                "返回 results 数组，顺序同输入，每项 ok=true 时带完整联系人（含新的 contact_id），ok=false 时带 error。" +
                "新建前最好先用 contacts.search 查一下是否已有同名联系人，已有就改用 contacts.update，避免重复。",
            required = mapOf("contacts_json" to arr("要新建的联系人数组，JSON 字符串或数组")),
            permissions = listOf("contacts"),
            hitl = NodePolicy.Group.ContactsWrite,
            durable = true,
        ),
        CommandSpec(
            "contacts.update",
            "修改已有联系人。updates_json 是数组（JSON 字符串或直接传数组都行），每项：contact_id（必填，来自 contacts.search）加上要改的字段：" +
                "name、phones、emails、organization、job_title、note，格式同 contacts.create。" +
                "给了哪个字段就整体替换那个字段（例如传 phones 就用新列表替换全部号码，想加一个号码要把原有号码一起传）；没给的字段不动；" +
                "传空字符串或空数组表示清空该字段。返回 results，每项 ok=true 时带改后的完整联系人，ok=false 时带 error。",
            required = mapOf("updates_json" to arr("修改列表，每项 {contact_id, 要改的字段…}")),
            permissions = listOf("contacts"),
            hitl = NodePolicy.Group.ContactsWrite,
            durable = true,
        ),
        CommandSpec(
            "contacts.delete",
            "删除联系人（连同它在各账户里的所有记录，同步账户会同步删除，不可撤销）。targets_json 是数组，每项 {contact_id}（来自 contacts.search）。" +
                "删除前要先向用户确认是哪一个人（同名的多个要说清号码）。返回 results，每项 contact_id、name、ok（false 表示没找到或删不掉，带 error）。",
            required = mapOf("targets_json" to arr("要删除的联系人，每项 {contact_id}")),
            permissions = listOf("contacts"),
            hitl = NodePolicy.Group.ContactsWrite,
            durable = true,
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "contacts.search" -> search(p, x)
        "contacts.create" -> write(p, x, "contacts_json") { create(x.ctx, it) }
        "contacts.update" -> write(p, x, "updates_json") { update(x.ctx, it) }
        "contacts.delete" -> delete(p, x)
        else -> invalid("不支持的命令：$command")
    }

    private suspend fun search(p: JsonObject, x: NodeCtx): JsonObject {
        val query = p.str("query")?.trim()?.takeIf { it.isNotEmpty() } ?: invalid("缺少 query")
        val limit = (p.long("limit") ?: 20).toInt().coerceIn(1, 100)
        val offset = (p.long("offset") ?: 0).toInt().coerceAtLeast(0)
        x.need(listOf(Manifest.permission.READ_CONTACTS), tr(R.string.perm_contacts), "contacts")
        return withContext(Dispatchers.IO) {
            val ids = ContactsData.searchIds(x.ctx, query, offset + limit + 1)
            val page = ids.drop(offset).take(limit)
            val list = ContactsData.load(x.ctx, page)
            val more = ids.size > offset + limit
            jsonOf(
                "query" to query, "count" to list.size, "contacts" to JsonArray(list),
                "truncated" to more, "next_offset" to (if (more) offset + limit else null),
            )
        }
    }

    /** 写命令公共部分：要读写权限、逐项执行、单项失败只记在该项 */
    private suspend fun write(p: JsonObject, x: NodeCtx, key: String, one: (JsonObject) -> JsonObject): JsonObject {
        val items = PimArgs.items(p, key)
        x.need(listOf(Manifest.permission.READ_CONTACTS, Manifest.permission.WRITE_CONTACTS), tr(R.string.perm_contacts), "contacts")
        return withContext(Dispatchers.IO) {
            val results = items.mapIndexed { i, o ->
                try {
                    jsonOf("index" to i, "ok" to true, "contact" to one(o))
                } catch (e: PimArgs.ItemError) {
                    jsonOf("index" to i, "ok" to false, "error" to e.message)
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: Exception) {
                    jsonOf("index" to i, "ok" to false, "error" to "系统通讯录拒绝了这次写入：${e.message ?: e.javaClass.simpleName}")
                }
            }
            val ok = results.count { it["ok"] == JsonPrimitive(true) }
            jsonOf("count" to results.size, "succeeded" to ok, "failed" to results.size - ok, "results" to JsonArray(results))
        }
    }

    // ---- 字段解析（create / update 共用） ----

    private data class Typed(val value: String, val type: Int, val label: String?)

    /** phones / emails：数组（字符串或 {number|address, type}）或单个字符串；null = 没给这个字段 */
    private fun typedList(e: JsonElement?, valueKey: String, types: Map<String, Int>, defType: Int): List<Typed>? {
        if (e == null) return null
        val elems = when (e) {
            is JsonNull -> return emptyList()
            is JsonArray -> e.toList()
            is JsonPrimitive -> if (e.content.isBlank()) return emptyList() else listOf(e)
            else -> listOf(e)
        }
        return elems.mapNotNull { el ->
            val (v, t) = when (el) {
                is JsonObject -> el.str(valueKey) to el.str("type")
                else -> PimArgs.prim(el) to null
            }
            val value = v?.trim()?.takeIf { it.isNotEmpty() } ?: return@mapNotNull null
            val tn = t?.trim()?.lowercase()
            when {
                tn.isNullOrEmpty() -> Typed(value, defType, null)
                types.containsKey(tn) -> Typed(value, types.getValue(tn), null)
                else -> Typed(value, BaseTypes.TYPE_CUSTOM, t!!.trim())
            }
        }
    }

    /** organization：字符串（公司）或 {company, title}；job_title 单独给时覆盖 title。null = 两者都没给 */
    private fun orgOf(o: JsonObject): Pair<String, String>? {
        val e = o["organization"]
        val jt = o.str("job_title")
        if (e == null && jt == null) return null
        val (company, title) = when (e) {
            is JsonObject -> (e.str("company") ?: e.str("name") ?: "") to (e.str("title") ?: "")
            null, is JsonNull -> "" to ""
            else -> (PimArgs.prim(e) ?: "") to ""
        }
        return company.trim() to (jt ?: title).trim()
    }

    private fun dataInsert(mime: String, rawRef: Int?, rawId: Long?): ContentProviderOperation.Builder =
        ContentProviderOperation.newInsert(Data.CONTENT_URI).let { b ->
            if (rawRef != null) b.withValueBackReference(Data.RAW_CONTACT_ID, rawRef) else b.withValue(Data.RAW_CONTACT_ID, rawId)
        }.withValue(Data.MIMETYPE, mime)

    /** 把各字段转成插入操作（rawRef = 同一批里 RawContacts 插入的下标；rawId = 已有的 raw contact） */
    private fun fieldOps(
        name: String?, phones: List<Typed>?, emails: List<Typed>?, org: Pair<String, String>?, note: String?,
        rawRef: Int?, rawId: Long?,
    ): List<ContentProviderOperation> = buildList {
        if (!name.isNullOrBlank()) add(dataInsert(StructuredName.CONTENT_ITEM_TYPE, rawRef, rawId).withValue(StructuredName.DISPLAY_NAME, name.trim()).build())
        phones?.forEach { add(dataInsert(Phone.CONTENT_ITEM_TYPE, rawRef, rawId).withValue(Phone.NUMBER, it.value).withValue(Phone.TYPE, it.type).withValue(Phone.LABEL, it.label).build()) }
        emails?.forEach { add(dataInsert(Email.CONTENT_ITEM_TYPE, rawRef, rawId).withValue(Email.ADDRESS, it.value).withValue(Email.TYPE, it.type).withValue(Email.LABEL, it.label).build()) }
        if (org != null && (org.first.isNotEmpty() || org.second.isNotEmpty()))
            add(dataInsert(Organization.CONTENT_ITEM_TYPE, rawRef, rawId).withValue(Organization.COMPANY, org.first.ifEmpty { null })
                .withValue(Organization.TITLE, org.second.ifEmpty { null }).withValue(Organization.TYPE, Organization.TYPE_WORK).build())
        if (!note.isNullOrBlank()) add(dataInsert(Note.CONTENT_ITEM_TYPE, rawRef, rawId).withValue(Note.NOTE, note.trim()).build())
    }

    private fun create(ctx: Context, o: JsonObject): JsonObject {
        val name = o.str("name")?.trim()?.takeIf { it.isNotEmpty() } ?: throw PimArgs.ItemError("缺少 name")
        val ops = arrayListOf(
            ContentProviderOperation.newInsert(RawContacts.CONTENT_URI)
                .withValue(RawContacts.ACCOUNT_TYPE, null).withValue(RawContacts.ACCOUNT_NAME, null).build(),
        )
        ops += fieldOps(
            name,
            typedList(o["phones"] ?: o["phone"], "number", ContactsData.PHONE_TYPES, Phone.TYPE_MOBILE),
            typedList(o["emails"] ?: o["email"], "address", ContactsData.EMAIL_TYPES, Email.TYPE_OTHER),
            orgOf(o), o.str("note"), rawRef = 0, rawId = null,
        )
        val res = ctx.contentResolver.applyBatch(ContactsContract.AUTHORITY, ops)
        val rawId = res.firstOrNull()?.uri?.let { ContentUris.parseId(it) } ?: throw PimArgs.ItemError("系统通讯录没有返回新联系人")
        val contactId = ctx.contentResolver.query(
            ContentUris.withAppendedId(RawContacts.CONTENT_URI, rawId), arrayOf(RawContacts.CONTACT_ID), null, null, null,
        )?.use { c -> if (c.moveToFirst()) c.getLong(0) else null } ?: throw PimArgs.ItemError("联系人已写入但没查到 contact_id，稍后用 contacts.search 按姓名查")
        return ContactsData.load(ctx, listOf(contactId)).firstOrNull() ?: throw PimArgs.ItemError("联系人已写入但读回失败，稍后用 contacts.search 按姓名查")
    }

    /** 这个联系人下所有未删除的 raw contact（可能来自多个账户）；第一个用来写新数据 */
    private fun rawIds(ctx: Context, contactId: Long): List<Long> =
        ctx.contentResolver.query(
            RawContacts.CONTENT_URI, arrayOf(RawContacts._ID),
            "${RawContacts.CONTACT_ID}=? AND ${RawContacts.DELETED}=0", arrayOf(contactId.toString()), "${RawContacts._ID} ASC",
        )?.use { c -> buildList { while (c.moveToNext()) add(c.getLong(0)) } }.orEmpty()

    private fun update(ctx: Context, o: JsonObject): JsonObject {
        val id = o.contactId()
        val raws = rawIds(ctx, id).ifEmpty { throw PimArgs.ItemError("找不到 contact_id=$id 的联系人，可能已被删除") }
        val nameGiven = o.containsKey("name")
        val name = o.str("name")?.trim()
        if (nameGiven && name.isNullOrEmpty()) throw PimArgs.ItemError("name 不能清空")
        val phones = typedList(o["phones"] ?: o["phone"], "number", ContactsData.PHONE_TYPES, Phone.TYPE_MOBILE)
        val emails = typedList(o["emails"] ?: o["email"], "address", ContactsData.EMAIL_TYPES, Email.TYPE_OTHER)
        val org = orgOf(o)
        val noteGiven = o.containsKey("note")
        val note = o.str("note")
        if (!nameGiven && phones == null && emails == null && org == null && !noteGiven)
            throw PimArgs.ItemError("没有要改的字段（可改 name、phones、emails、organization、job_title、note）")

        // 给了的字段：先删掉所有账户里的旧值，再写进第一个 raw contact，做到整体替换
        val inRaw = raws.joinToString(",")
        fun clear(mime: String) = ContentProviderOperation.newDelete(Data.CONTENT_URI)
            .withSelection("${Data.RAW_CONTACT_ID} IN ($inRaw) AND ${Data.MIMETYPE}=?", arrayOf(mime)).build()
        val ops = arrayListOf<ContentProviderOperation>()
        if (nameGiven) ops += clear(StructuredName.CONTENT_ITEM_TYPE)
        if (phones != null) ops += clear(Phone.CONTENT_ITEM_TYPE)
        if (emails != null) ops += clear(Email.CONTENT_ITEM_TYPE)
        if (org != null) ops += clear(Organization.CONTENT_ITEM_TYPE)
        if (noteGiven) ops += clear(Note.CONTENT_ITEM_TYPE)
        ops += fieldOps(if (nameGiven) name else null, phones, emails, org, if (noteGiven) note else null, rawRef = null, rawId = raws.first())
        ctx.contentResolver.applyBatch(ContactsContract.AUTHORITY, ops)
        return ContactsData.load(ctx, listOf(id)).firstOrNull() ?: throw PimArgs.ItemError("已修改但读回失败，稍后用 contacts.search 查看")
    }

    private suspend fun delete(p: JsonObject, x: NodeCtx): JsonObject {
        val items = PimArgs.items(p, "targets_json")
        x.need(listOf(Manifest.permission.READ_CONTACTS, Manifest.permission.WRITE_CONTACTS), tr(R.string.perm_contacts), "contacts")
        return withContext(Dispatchers.IO) {
            val ctx = x.ctx
            val ids = items.map { runCatching { it.contactId() }.getOrNull() }
            val known = ContactsData.load(ctx, ids.filterNotNull().distinct()).associateBy { it.str("contact_id")!!.toLong() }
            val targets = ids.filterNotNull().distinct().filter { it in known }
            val counts = HashMap<Long, Int>()
            var batchError: String? = null
            if (targets.isNotEmpty()) {
                val ops = ArrayList(targets.map { ContentProviderOperation.newDelete(ContentUris.withAppendedId(Contacts.CONTENT_URI, it)).build() })
                runCatching { ctx.contentResolver.applyBatch(ContactsContract.AUTHORITY, ops) }
                    .onSuccess { res -> targets.forEachIndexed { i, id -> counts[id] = res.getOrNull(i)?.count ?: 0 } }
                    .onFailure { batchError = "系统通讯录拒绝了删除：${it.message ?: it.javaClass.simpleName}" }
            }
            val results = items.mapIndexed { i, o ->
                val id = ids[i]
                val name = id?.let { known[it]?.str("name") }
                when {
                    id == null -> jsonOf("index" to i, "contact_id" to o.str("contact_id"), "ok" to false, "error" to "缺少或无效的 contact_id")
                    name == null -> jsonOf("index" to i, "contact_id" to id.toString(), "ok" to false, "error" to "找不到这个联系人，可能已被删除")
                    batchError != null -> jsonOf("index" to i, "contact_id" to id.toString(), "name" to name, "ok" to false, "error" to batchError)
                    (counts[id] ?: 0) > 0 -> jsonOf("index" to i, "contact_id" to id.toString(), "name" to name, "ok" to true)
                    else -> jsonOf("index" to i, "contact_id" to id.toString(), "name" to name, "ok" to false, "error" to "系统没有删掉这条（可能是只读账户里的联系人）")
                }
            }
            val ok = results.count { it["ok"] == JsonPrimitive(true) }
            jsonOf("count" to results.size, "succeeded" to ok, "failed" to results.size - ok, "results" to JsonArray(results))
        }
    }
}
