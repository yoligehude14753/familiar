// 手机录音取回（D14）：Core 模型工具 phone.audio 的下发端 —— media.list 列出可取的录音，media.fetch 按需取回原件并投给转写。
// 字节不另开通道：每一段都 POST /v1/ingest/media（source=android.recordings），名字与 meta 照 media_origins / media_parts 契约
// （name = <origin>-p<k>of<n>，meta.origin{id,content_ver,dur_ms} + meta.part{no,total,start_ms,end_ms}），和节律那条路同一个入口、同一把闸。
// 用法：NodeExecutor.modules 里的 MediaCommands()；media.list 只读清单（不传字节），media.fetch 才真读文件、解码、投递。
// 未在真机验证（本夜只做到骨架 + 单测）：多段 decodePart 的 seek、409 / 413 的端上分流、MIUI 上 MediaStore 是否真收录录音，见 review/consult/fix-d13-d14.md。
package dev.yoli.pam.node

import android.content.Context
import dev.yoli.pam.App
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import java.util.UUID

class MediaCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "media.list",
            "列出手机上可取的录音（系统录音 App 录的那些；铃声、闹钟、通知音不算，include_music=true 时音乐也列出来）。" +
                "参数：since_ms / until_ms（录制时间的毫秒区间，可选）、max（最多几条，默认 20、最多 100）、include_music（默认 false）。" +
                "结果：items[{media_id, name, origin, duration_ms, size, at（录制时间毫秒）, mime, is_recording}]、total。只读元数据，不读音频、不传字节。" +
                "没给「音乐和音频」权限时回 permission_denied，请用户到 设置 › 应用 › Familiar › 权限 里打开。",
            optional = mapOf(
                "since_ms" to int("只要这段时间之后录的（epoch 毫秒）"),
                "until_ms" to int("只要这段时间之前录的（epoch 毫秒）"),
                "max" to int("最多几条，默认 20，最多 100"),
                "include_music" to bool("true 时连音乐一起列（默认 false）"),
            ),
        ),
        CommandSpec(
            "media.fetch",
            "把选中的录音取回给 Core：按 max_seconds 切成段，逐段 POST /v1/ingest/media（name=<origin>-p<k>of<n>，同原件分段契约），" +
                "字节不出手机的除 Core 之外的地方。参数：media_ids（media.list 回来的 id，一次最多 10 个，必填）、max_seconds（默认 300，1–1800）、" +
                "from_part（从第几段接着投，默认 1；剩下没投完的看结果里的 remaining_parts）。" +
                "结果：fetch_id、status、files[{media_id, name, size, duration_ms, parts[{name, no, total, start_ms, end_ms}], next_part}]、" +
                "skipped[{media_id, part?, reason}]、remaining_parts。失败：not_found（这段录音没了）、too_large（单段超上限）、" +
                "read_disabled（Core 那边关着）、permission_denied（手机没给读音频权限）。",
            required = mapOf("media_ids" to arr("media.list 回来的 media_id，最多 10 个")),
            optional = mapOf(
                "max_seconds" to int("每段取开头多少秒，默认 300，最多 1800"),
                "from_part" to int("从第几段接着投，默认 1"),
            ),
            permissions = listOf("audio"),
            timeoutOverrideMs = 300_000, // 一条 640 秒的录音按 300 秒切是 3 段（每段解码 + 上传），给到 5 分钟；再多走 from_part 分批
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "media.list" -> list(x.ctx, p)
        "media.fetch" -> fetch(x.ctx, p)
        else -> invalid("不支持的命令：$command")
    }

    // ---------------- media.list ----------------
    private fun list(ctx: Context, p: JsonObject): JsonObject {
        audioOrFail(ctx)
        val since = p.long("since_ms") ?: 0L
        val until = p.long("until_ms") ?: 0L
        val max = (p.long("max") ?: DEFAULT_LIST.toLong()).coerceIn(1L, MAX_LIST.toLong()).toInt()
        val includeMusic = p.bool("include_music") == true
        val all = MediaTextReader.recordings(ctx, scopeOf(includeMusic))
            .filter { (since <= 0 || it.at >= since) && (until <= 0 || it.at <= until) }
            .sortedByDescending { it.at }
        val items = all.take(max).map {
            jsonOf(
                "media_id" to it.id.toString(),
                "name" to it.name,
                "origin" to MediaTextRules.originOf(it.id, it.bytes, it.modified),
                "duration_ms" to it.durationMs,
                "size" to it.bytes,
                "at" to it.at,
                "mime" to it.mime,
                "is_recording" to it.recording, // 真话：include_music=true 带进来的音乐是 false，别让模型把它当录音转写
            )
        }
        return jsonOf("items" to items, "total" to all.size)
    }

    // ---------------- media.fetch ----------------
    private suspend fun fetch(ctx: Context, p: JsonObject): JsonObject {
        audioOrFail(ctx)
        val ids = p.arr("media_ids").mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.trim() }.filter { it.isNotEmpty() }
        if (ids.isEmpty()) invalid("缺少 media_ids（media.list 回来的 media_id）")
        if (ids.size > MAX_IDS) invalid("一次最多取 $MAX_IDS 条录音")
        val maxSeconds = MediaTextRules.secondsOf((p.long("max_seconds") ?: MediaTextRules.DEFAULT_SECONDS.toLong()).toInt())
        val from = (p.long("from_part") ?: 1L).toInt().coerceAtLeast(1)
        // D23：fetch 与 media.list 用**同一个** MediaTextReader.recordings + 同一个 scope —— list 能列出来的（含 list 默认 include_music=true
        // 带进来的「被 MIUI 标成音乐」的录音），fetch 就必须能查到；过去这里不带 scope（= SYNC），同一批 id 一律 not_found。
        val known = MediaTextReader.recordings(ctx, FETCH_SCOPE).associateBy { it.id.toString() }
        val session = App.graph.store.session() ?: throw RpcException("unavailable", "", "这台手机还没登录 Familiar，取不回录音")
        val bases = AuthApi.bulkBases(session.coreUrl).map { it.url }
        val files = mutableListOf<JsonObject>()
        val skipped = mutableListOf<JsonObject>()
        var remaining = 0
        for (id in ids) {
            val m = known[id]
            if (m == null) { // 录音被删了 / 不在本机清单里：说清是哪一条，别的照投
                skipped += jsonOf("media_id" to id, "reason" to "not_found")
                continue
            }
            val origin = MediaTextRules.originOf(m.id, m.bytes, m.modified)
            val parts = MediaTextRules.partsOf(origin, m.durationMs, m.bytes, maxSeconds, from)
            remaining += ((parts.lastOrNull()?.total ?: 0) - (parts.lastOrNull()?.no ?: 0)).coerceAtLeast(0)
            val posted = mutableListOf<JsonObject>()
            for (part in parts) {
                val pcm = try {
                    MediaTextReader.decodePart(ctx, m, part.startMs, maxSeconds)
                } catch (e: Throwable) {
                    throw e as? RpcException ?: RpcException("unavailable", "", "解不开这段录音：${e.message ?: e::class.simpleName}")
                }
                if (pcm == null || pcm.isEmpty()) {
                    skipped += jsonOf("media_id" to id, "part" to part.no, "reason" to "unreadable")
                    continue
                }
                val meta = jsonOf(
                    "kind" to "audio", "name" to m.name, "observed_at" to m.at, "duration_ms" to m.durationMs,
                    "fresh" to false, // 取回的是存量：发生时间记文件自己的，不触发主动
                    // 内容版本必须和后台那条路（MediaTextReader.round 的 verOf）算的是同一个值：以前这里写死 "1"，
                    // 同一份录音「后台同步」和「主动取回」就各自成一个原件（CORE-088 / CORE-092），转写白做两遍
                    "origin" to jsonOf("id" to origin, "content_ver" to contentVer(m), "dur_ms" to m.durationMs),
                    "part" to jsonOf("no" to part.no, "total" to part.total, "start_ms" to part.startMs, "end_ms" to part.endMs),
                    "added_at" to m.added.takeIf { it > 0 }, "modified_at" to m.modified.takeIf { it > 0 },
                    "mime" to m.mime, "size" to m.bytes.takeIf { it > 0 },
                )
                // upload 回 (HTTP 状态码, 错误体里的 code)：节律那条路要用 code 分 409 的两种意思，这里只要状态码
                when (val code = MediaTextReader.upload(App.graph, bases, session.accessToken, MediaTextRules.RECORDINGS, part.name, meta.toString(), pcm).first) {
                    200 -> posted += jsonOf("name" to part.name, "no" to part.no, "total" to part.total, "start_ms" to part.startMs, "end_ms" to part.endMs)
                    413 -> throw RpcException("too_large", "", "这一段超过 Core 的上限（${part.name}）：把 max_seconds 调小再取")
                    409 -> throw RpcException("read_disabled", "", "Core 那边关着录音转文字或这个源的读取，先打开再取")
                    404 -> throw RpcException("not_found", "", "Core 那边没有登记 android.recordings 这个源")
                    else -> throw RpcException("unavailable", "", "第 ${part.no} 段没投上去（HTTP $code），Core 那边没收到")
                }
            }
            files += jsonOf(
                "media_id" to id, "name" to m.name, "size" to m.bytes, "duration_ms" to m.durationMs,
                "parts" to posted, "next_part" to (posted.lastOrNull()?.get("no")?.let { (it as? JsonPrimitive)?.contentOrNull?.toInt() } ?: from),
            )
        }
        return jsonOf(
            "fetch_id" to UUID.randomUUID().toString(),
            "status" to if (remaining > 0) "partial" else "posted",
            "files" to files,
            "skipped" to skipped,
            "remaining_parts" to remaining,
        )
    }

    /** 读音频的权限：Android 13+ 是 READ_MEDIA_AUDIO，之前是 READ_EXTERNAL_STORAGE（同 MediaTextReader.canAudio） */
    private fun audioOrFail(ctx: Context) {
        if (MediaTextReader.canAudio(ctx)) return
        throw RpcException("permission_denied", "", dev.yoli.pam.tr(dev.yoli.pam.R.string.perm_denied_fmt, dev.yoli.pam.tr(dev.yoli.pam.R.string.perm_audio)))
    }

    companion object {
        const val DEFAULT_LIST = 20
        const val MAX_LIST = 100
        const val MAX_IDS = 10

        /** media.fetch 认的范围：与 media.list 的默认口径（include_music=true）一致 —— 「list 列得出来的，fetch 就取得回」。
         *  节律那条路（MediaTextReader.round）不经过这里，仍然只认录音。 */
        val FETCH_SCOPE = MediaTextRules.Scope.ON_DEMAND

        /** media.list 的 include_music → 作用域（同一个判定函数，只换 scope） */
        fun scopeOf(includeMusic: Boolean) = if (includeMusic) MediaTextRules.Scope.ON_DEMAND else MediaTextRules.Scope.SYNC

        /** 原件的内容版本（meta.origin.content_ver）：与后台同步那条路同一个算法（MediaTextReader.verOf 也是
         *  cheapVer(bytes, modified, durationMs)），两条路对同一份文件必须算出同一个 origin——否则 Core 侧
         *  media_origins 里同一场录音会出现两份，覆盖永远算不满。 */
        fun contentVer(m: MediaTextRules.Media): String = MediaTextParts.cheapVer(m.bytes, m.modified, m.durationMs)
    }
}
