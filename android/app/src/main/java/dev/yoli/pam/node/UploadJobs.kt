// photos.upload 的上传任务账（T-174）：每传完一张就存盘（filesDir/photo_uploads/<upload_id>.json），App 被杀后 photos.upload_status 还查得到进度，
// 没传完的从下一张接着传；photos.upload_cancel / 这一轮被停时记 stopped，没传的不再传。纯 Kotlin + java.io，PhotosCommands 用。
package dev.yoli.pam.node

import dev.yoli.pam.proto.arr
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import java.io.File
import java.util.Collections

class UploadJob(val id: String, val ids: List<Long>, val created: Long, val original: Boolean) {
    @Volatile var done = 0
    @Volatile var finished = false
    @Volatile var stopped = false
    /** 这个进程里有协程在传它（存盘读回来的是 false：App 重启过，要接着传） */
    @Volatile var running = false
    @Volatile var resumed = 0
    val files: MutableList<JsonObject> = Collections.synchronizedList(mutableListOf())
    val errors: MutableList<JsonObject> = Collections.synchronizedList(mutableListOf())

    val total get() = ids.size

    /** 还没传、也没失败的（接着传从这些开始） */
    fun remaining(): List<Long> {
        val seen = (synchronized(files) { files.toList() } + synchronized(errors) { errors.toList() }).mapNotNull { it.str("photo_id")?.toLongOrNull() }.toSet()
        return ids.filter { it !in seen }
    }

    fun status(): String {
        val f = synchronized(files) { files.size }
        val e = synchronized(errors) { errors.size }
        return when {
            stopped && f + e < total -> "stopped"
            !finished -> "running"
            e == 0 -> "done"
            f == 0 -> "failed"
            else -> "partial"
        }
    }

    fun toJson(): JsonObject = jsonOf(
        "id" to id, "ids" to ids.map { it.toString() }, "created" to created, "original" to original,
        "done" to done, "finished" to finished, "stopped" to stopped, "resumed" to resumed,
        "files" to synchronized(files) { files.toList() }, "errors" to synchronized(errors) { errors.toList() },
    )

    companion object {
        fun fromJson(o: JsonObject): UploadJob? {
            val id = o.str("id") ?: return null
            val ids = o.arr("ids").mapNotNull { (it as? JsonPrimitive)?.contentOrNull?.toLongOrNull() }
            return UploadJob(id, ids, o.long("created") ?: 0, o.bool("original") == true).also { j ->
                j.done = (o.long("done") ?: 0).toInt()
                j.finished = o.bool("finished") == true
                j.stopped = o.bool("stopped") == true
                j.resumed = (o.long("resumed") ?: 0).toInt()
                j.files += o.objs("files")
                j.errors += o.objs("errors")
            }
        }
    }
}

/** 存盘的上传账：一个任务一个文件，先写临时文件再改名，写到一半被杀不留半截。 */
class UploadLedger(private val dir: File) {
    fun save(j: UploadJob) {
        runCatching {
            dir.mkdirs()
            val tmp = File(dir, "${j.id}.json.tmp")
            tmp.writeText(j.toJson().toString())
            tmp.renameTo(File(dir, "${j.id}.json"))
        }
    }

    fun load(id: String): UploadJob? {
        if (!SAFE.matches(id)) return null
        val f = File(dir, "$id.json")
        if (!f.isFile) return null
        return runCatching { UploadJob.fromJson(Json.parseToJsonElement(f.readText()) as JsonObject) }.getOrNull()
    }

    /** 结束超过 keepMs 的删掉 */
    fun prune(now: Long, keepMs: Long) {
        dir.listFiles { f -> f.name.endsWith(".json") }?.forEach { f ->
            val j = runCatching { UploadJob.fromJson(Json.parseToJsonElement(f.readText()) as JsonObject) }.getOrNull()
            if (j == null || ((j.finished || j.stopped) && now - j.created > keepMs)) f.delete()
        }
    }

    companion object {
        private val SAFE = Regex("^[A-Za-z0-9_]+$")
    }
}
