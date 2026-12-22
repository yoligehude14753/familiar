// 录音分段 + 原件指纹 + 「送成没送成」判定的纯规则（node/MediaTextReader.kt 用），单测在 test/node/MediaTextPartsTest.kt：
// 一条录音按 ≤300 s 切成 n 段逐段送（一段 PCM ≤ 9,632,000 B，Core 的 cap）；段的 name 是 <file_id>-p<k>of<n>，同一原件各段同一个 file_id = origin id；
// 原件变了（字节数 / 修改时间 / 时长变）→ 新 origin id，旧段不会混进新原件；HTTP 状态码 → mark / 不 mark / 整轮停 也只在这里判。
package dev.yoli.pam.node

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

object MediaTextParts {
    /** 一段最多多少毫秒：300 s。Core 的 media_text.max_seconds 默认 300，端上不再自己攒长段 */
    const val PART_MS = 300_000L
    /** 一段 PCM 的字节上限：16 kHz × 2 B × 300 s = 9,600,000，+1 s 宽限 = 9,632,000（对齐 core/src/pam/entry/ingest_http.py 的 cap） */
    const val PART_BYTES = 9_632_000
    /** name 的长度上限：^[A-Za-z0-9_-]{1,80}$（core/src/pam/ingest/media_text.py:33） */
    const val NAME_MAX = 80
    /** 整份 sha256 只在这以内算：再大就是几十 MB 的读，端上算不起，退回廉价指纹 */
    const val SHA_MAX_BYTES = 8L * 1024 * 1024
    /** 段与段之间歇多久：Core 收一段要落盘、排队，不连打 */
    const val PART_GAP_MS = 400L
    /** 一轮最多送几段：长录音切出几十段也不会把这一轮（和 Core）占满，剩下的下一轮按断点接着送 */
    const val PARTS_PER_ROUND = 12
    /** 同一段同轮最多试几次（只对网络错、5xx 这类 Retry） */
    const val ATTEMPTS = 3
    /** Core 的 409 错误码：这个源 / 转文字开关关了（不是「已存在」），要停一轮、不能 mark */
    const val READ_DISABLED = "read_disabled"

    /** 一段：no 从 1 数到 total，[startMs, endMs) 是原件里的位置 */
    data class Part(val no: Int, val total: Int, val startMs: Long, val endMs: Long) {
        /** 这一段解码后最多多少字节 */
        val bytes: Int get() = msToBytes(endMs - startMs)
    }

    /** 毫秒的声音按 16 kHz 单声道 16 位算要多少字节（Long 里乘，不在 Int 溢出） */
    fun msToBytes(ms: Long): Int = (ms.coerceAtLeast(0L) * MediaTextRules.RATE * 2 / 1000).toInt()

    /** 切段计划：整段录音切成 ceil(duration / maxMs) 段，首尾相接、不重叠，最后一段收到 durationMs；时长不知道（≤0）就没有段。
     *  maxMs 夹在 [1 s, 300 s]：超了就保证不了每段 ≤9,632,000 B，小了没意义 */
    fun plan(durationMs: Long, maxMs: Long = PART_MS): List<Part> {
        if (durationMs <= 0L) return emptyList()
        val w = (if (maxMs <= 0L) PART_MS else maxMs).coerceIn(1_000L, PART_MS)
        val total = ((durationMs + w - 1) / w).toInt()
        return (0 until total).map { k ->
            val start = k * w
            Part(k + 1, total, start, minOf(start + w, durationMs))
        }
    }

    /** 段的名字：<file_id>-p<k>of<n>（file_id 用 origin id，原件变了名字就变，Core 不会把新段并进旧原件） */
    fun name(fileId: String, p: Part): String = "${fileId}-p${p.no}of${p.total}"

    /** name 合不合 Core 的正则（本地先拦一道，省一次 400 的往返） */
    fun nameOk(name: String): Boolean = name.length <= NAME_MAX && name.isNotEmpty() &&
        name.all { it in 'A'..'Z' || it in 'a'..'z' || it in '0'..'9' || it == '_' || it == '-' }

    /** MediaStore 的 id → 稳定短名：同一个 id 在同一源里不变（a=录音、v=视频） */
    fun key(source: String, id: Long): String = when (source) {
        MediaTextRules.RECORDINGS -> "a$id"
        MediaTextRules.VIDEOS -> "v$id"
        else -> "m$id"
    }

    /** 廉价指纹：字节数 + 最后修改时间（毫秒）+ 时长（毫秒）。不算 I/O，每轮对全部条目算一遍也不贵 */
    fun cheapVer(bytes: Long, modifiedMs: Long, durationMs: Long): String =
        "s${bytes.coerceAtLeast(0L)}m${modifiedMs.coerceAtLeast(0L)}d${durationMs.coerceAtLeast(0L)}"

    /** 整份 sha256 算不算得起（小文件才读一遍） */
    fun shaAffordable(bytes: Long): Boolean = bytes in 1..SHA_MAX_BYTES

    /** 原件指纹（meta.origin.content_ver）：廉价指纹打头，有 sha256 就接在后面 */
    fun contentVer(cheap: String, sha256: String?): String =
        if (sha256.isNullOrBlank()) cheap else "$cheap.h${sha256.lowercase().take(32)}"

    /** 原件 id：短名 + 指纹的 8 位摘要。同一原件每次算出来一样（段名、断点都靠它）；指纹变了就是新原件 */
    fun originId(key: String, contentVer: String): String = "${safe(key, 40)}-${hex8(contentVer)}"

    /** 只留 name 允许的字符，截到 max 位、去掉首尾的 - 和 _；什么都不剩给 "m" */
    fun safe(raw: String, max: Int = NAME_MAX - 12): String {
        val t = raw.filter { it in 'A'..'Z' || it in 'a'..'z' || it in '0'..'9' || it == '_' || it == '-' }.trim('-', '_').take(max)
        return t.ifEmpty { "m" }
    }

    /** 64 位 FNV-1a 取 8 位十六进制：不引额外依赖，同一串永远同一个值 */
    fun hex8(s: String): String {
        var h = -3750763034362895579L // FNV offset basis 0xcbf29ce484222325
        for (c in s) {
            h = h xor c.code.toLong()
            h *= 0x100000001b3L // FNV prime
        }
        return java.lang.Long.toHexString(h).padStart(16, '0').take(8)
    }

    /** 一段送完的结果：Done / Exists 才 mark；Retry 同轮再试、不 mark；Reject 这条当轮放弃、不 mark；Stop 整轮停、不 mark */
    enum class Verdict { Done, Exists, Retry, Reject, Stop }

    /** HTTP 状态码 → 怎么处置。409 有两种意思：Core 现在把它当「读取 / 开关关了」（必须停、不 mark），
     *  将来按 content_hash 去重会回「已存在」（可以 mark）——只认错误体里明确不是 read_disabled 的那种；
     *  错误体读不出来也当 Stop：宁可下一轮按稳定 name 重投（Core 去重），也不静默丢段 */
    fun verdict(code: Int, errCode: String?): Verdict = when {
        code == 200 -> Verdict.Done
        code == 409 -> if (errCode == null || errCode == READ_DISABLED) Verdict.Stop else Verdict.Exists
        // 后台总暂停（503）/ 盘满（507）/ 连接断了（499）/ 身份、入口不对（401/403/404）：这一轮别打了，下一轮重读状态
        code == 401 || code == 403 || code == 404 || code == 499 || code == 503 || code == 507 -> Verdict.Stop
        code == 0 || code == 408 || code == 425 || code == 429 || code in 500..599 -> Verdict.Retry
        else -> Verdict.Reject // 400（name / kind 不合规）、413（太长）、415：不 mark，也不在同轮白试
    }

    /** Core 的错误体 {"error":{"code":"read_disabled"}} → "read_disabled"；不是 JSON 就给 null */
    fun errCodeOf(body: String?): String? {
        val text = body?.trim().orEmpty()
        if (!text.startsWith("{")) return null
        return runCatching { Json.parseToJsonElement(text).jsonObject["error"]?.jsonObject?.get("code")?.jsonPrimitive?.content }.getOrNull()
    }
}
