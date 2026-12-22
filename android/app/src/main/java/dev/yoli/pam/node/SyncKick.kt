// 「立即同步」（Core 设置 › 数据源，事件 ingest.sync_requested，source = android.<源>）在端上落到哪套 reader、这一下到底踢到没有：
// 一半是纯映射 + 节流判定（readerOf / due / GAP_MS，不带 Android 依赖，MediaTextReader.kick 的 60 s 判据也在这里）；
// 一半是可观测（plan / run / last / line，D13：过去点同步对录音源是空转，什么都不发生也看不出来）。
// 为什么单独一个文件、不放进 DataSources.Source 枚举：那个枚举是权限页「主动上报」的本机开关 + 跟着模块表摘挂的采集器 + register_capabilities 的 data_sources 段。
// 录音和视频这三样都不是：它们的读取开关在 Core（sources.list，MediaTextReader 每轮自己读），本机不另存，端上也没有对应 watcher。
// 塞进枚举会多报一条 data_sources 能力、权限页多一个点了没用的死开关，还会和 Core 的开关打架。
// 回填同理：media 的存量由 Core 的 backfill 开关 + MediaTextRules.pick 自己排，DataBackfill.page() 没有它们的读法，所以也不进 backfill 那一套。
// 用法：App.kt 收到 ingest.sync_requested → scope.launch { SyncKick.run(app, source) }；数据源页读 last（SyncKick.line）显示「录音源未启用」这类话，不再假装同步了。
// 测试：android/app/src/test/java/dev/yoli/pam/node/SyncKickTest.kt
package dev.yoli.pam.node

import android.app.Application
import dev.yoli.pam.App
import dev.yoli.pam.diag.AppLog
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.objs
import dev.yoli.pam.proto.str
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.JsonObject

object SyncKick {
    private const val TAG = "PamSyncKick"

    /** 读法：录音和视频共用一条队（MediaTextReader 一轮里按 Core 的读取开关分源） */
    const val MEDIA_TEXT = "media_text"

    /** Core 的源 id（去掉 android. 前缀）→ 读法。只有 reader 类的源在这里；回填类的源归 DataBackfill，
     *  图片（android.screenshots / android.pictures）归 ImageReader，各自在原地判 */
    private val READERS = mapOf(
        "recordings" to MEDIA_TEXT,
        "videos" to MEDIA_TEXT,
    )

    /** 60 s 内重复的「立即同步」只跑一轮：Core 可能连点，重连补推的旧事件也会再来一次 */
    const val GAP_MS = 60_000L

    /** 这一下踢到的那一轮任务（ImageReader.kick 一轮里先读图、再跑录音视频） */
    const val IMAGES = "images"
    const val MEDIA = "media"

    /** 踢不动的原因（对上层显示用 SyncKick.reason(reason) 换成一句人话） */
    const val NOT_REGISTERED = "not_registered"   // Core 的 sources.list 里没有这个源：手机没登记过，或 Core 版本旧
    const val READ_DISABLED = "read_disabled"     // 这个来源的读取关着（设置 › 数据源，或这台设备那一行）
    const val MEDIA_TEXT_OFF = "media_text_off"   // 「录音和视频转成文字」关着
    const val UNSUPPORTED = "unsupported"         // 这类源不走 kick：回填类的照旧走 DataBackfill.resync
    const val NOT_SPECIFIED = "not_specified"     // 事件里没带 source
    const val OFFLINE = "offline"                 // 没连上 Core / 没登录

    data class Skipped(val source: String, val reason: String)

    /** 这一下"立即同步"的结论（照 D13 要的形状）：sources 非空 = 真踢了一轮；skipped 逐条说清为什么没踢 */
    data class Plan(val source: String, val sources: List<String>, val skipped: List<Skipped>) {
        val ok: Boolean get() = sources.isNotEmpty()

        /** 给上层（数据源页、日志）的一句话：踢了就说踢了什么，没踢就说清是哪一项没开 */
        fun line(): String = when {
            sources.isNotEmpty() -> "已开始同步：" + sources.joinToString("、") { if (it == SyncKick.MEDIA) "录音和视频" else "图片" }
            skipped.isEmpty() -> "没有要同步的"
            else -> skipped.joinToString("；") { "${label(it.source)}这次没同步（${SyncKick.reason(it.reason)}）" }
        }

        private fun label(source: String) = when (source) {
            MediaTextRules.RECORDINGS -> "录音"
            MediaTextRules.VIDEOS -> "视频"
            ImageRules.SHOTS -> "截图"
            ImageRules.PICS -> "照片"
            "" -> "这个来源"
            else -> source.removePrefix("android.")
        }
    }

    /** 最近一次「立即同步」的结论（数据源页读它显示；没有 = 这次启动还没点过） */
    private val _last = MutableStateFlow<Plan?>(null)
    val last: StateFlow<Plan?> = _last

    fun reason(reason: String): String = when (reason) {
        NOT_REGISTERED -> "Core 那边还没登记这个来源"
        READ_DISABLED -> "这个来源的读取关着"
        MEDIA_TEXT_OFF -> "「录音和视频转成文字」关着"
        UNSUPPORTED -> "这类来源不用点同步，它自己会补"
        NOT_SPECIFIED -> "Core 没说同步哪个来源"
        OFFLINE -> "现在没连上 Core"
        else -> reason
    }

    /** Core 给的 source（"android.recordings"）→ 端上的源 id（"recordings"）；空 / 全是前缀都算没有。
     *  先 trim 再摘前缀：Core 拼 id 时偶尔带空白，摘不掉就是另一个 id、查不到 reader */
    internal fun idOf(source: String?): String? = source?.trim()?.removePrefix("android.")?.trim()?.takeIf(String::isNotEmpty)

    /** 这个源点了立即同步要跑哪套 reader；null = 端上没有对应 reader（回填类、图片、Core 自己那边的源） */
    fun readerOf(source: String?): String? = idOf(source)?.let { READERS[it] }

    /** 到点没有：从没跑过（last <= 0）、时钟倒着走（now < last）、或离上次不早于 gap */
    fun due(now: Long, last: Long, gap: Long = GAP_MS): Boolean = last <= 0L || now < last || now - last >= gap

    /**
     * 这一下该踢哪些源、踢不动的为什么。纯函数：registered 是 Core sources.list 里的源名，readOn 按源名判读取开关（同 ImageRules.readOn），
     * mediaTextOn 是 sources.list.media_text.on。
     * 图片源（android.screenshots / android.pictures）行为与改动前一致；录音 / 视频源（MediaTextRules.SOURCES）是 D13 新接上的那一条。
     */
    fun plan(source: String?, registered: Set<String>, readOn: (String) -> Boolean, mediaTextOn: Boolean): Plan {
        val s = source?.trim().orEmpty()
        if (s.isEmpty()) return Plan(s, emptyList(), listOf(Skipped(s, NOT_SPECIFIED)))
        val isMedia = s in MediaTextRules.SOURCES
        if (!isMedia && s !in ImageRules.SOURCES) return Plan(s, emptyList(), listOf(Skipped(s, UNSUPPORTED)))
        if (isMedia && !mediaTextOn) return Plan(s, emptyList(), listOf(Skipped(s, MEDIA_TEXT_OFF)))
        if (s !in registered) return Plan(s, emptyList(), listOf(Skipped(s, NOT_REGISTERED)))
        if (!readOn(s)) return Plan(s, emptyList(), listOf(Skipped(s, READ_DISABLED)))
        return Plan(s, listOf(if (isMedia) MEDIA else IMAGES), emptyList())
    }

    /**
     * 真踢：回填类的源照旧从头再报一遍（DataBackfill.resync），再按 plan 踢一轮（force：不等两轮之间的间隔；
     * Wi-Fi / 充电或熄屏这些条件照旧由 ImageRules.waitFor 判，不绕）。
     * 录音 / 视频源走 MediaTextReader.kick（自己那条队：60 s 内只跑一轮、正在跑就跳过，判据是上面的 due），
     * 图片源走 ImageReader.kick（锁里先读图、接着跑一轮录音视频，与 D13 之前一致）。
     * 读不到 Core 的 sources.list（没连上、旧 Core）时不猜：回 offline / not_registered，让上层如实显示。
     */
    suspend fun run(app: Application, source: String?): Plan {
        DataBackfill.resync(app, source) // 回填类的源（短信、相册这类）照旧；录音 / 视频不在 DataSources.Source 里，这里什么都不做
        val g = runCatching { App.graph }.getOrNull()
        val listed = g?.let {
            runCatching { it.client.request("sources.list", JsonObject(emptyMap()), timeoutMs = 15_000, waitConnectedMs = 0) }.getOrNull()
        }
        val plan = if (listed == null) {
            Plan(source?.trim().orEmpty(), emptyList(), listOf(Skipped(source?.trim().orEmpty(), OFFLINE)))
        } else {
            val rows = listed.objs("sources").associateBy { it.str("source") }
            val on = listed.obj("media_text")?.bool("on") == true
            plan(source, rows.keys.filterNotNull().toSet(), { s -> ImageRules.readOn(rows[s], g?.nodeId.orEmpty()) }, on)
        }
        when {
            plan.sources.contains(MEDIA) -> MediaTextReader.kick(app)
            plan.sources.isNotEmpty() -> ImageReader.kick(app, force = true)
        }
        AppLog.i(TAG, "立即同步 ${plan.source}: sources=${plan.sources} skipped=${plan.skipped.map { it.source + ":" + it.reason }}")
        _last.value = plan
        return plan
    }
}
