// 录音和视频转成文字（docs/design/media-text.md）的纯规则，单测在 test/node/MediaTextRulesTest.kt：
// 哪些音频算录音、这一轮挑哪几条（新出现的先、再补存量）、声音怎么变成 Core 要的 16 kHz 单声道、视频在哪几个时间点取帧。
package dev.yoli.pam.node

object MediaTextRules {
    const val RECORDINGS = "android.recordings"
    const val VIDEOS = "android.videos"
    val SOURCES = listOf(RECORDINGS, VIDEOS)
    const val RATE = 16_000
    /** 一轮最多送几条：Core 那边一次也只转一小批 */
    const val BATCH = 3

    /** source：RECORDINGS / VIDEOS；at：拍摄 / 录制时间（毫秒）；added：进相册 / 文件夹的时间（毫秒） */
    data class Media(val id: Long, val source: String, val name: String, val at: Long, val added: Long, val durationMs: Long,
                     /** 文件原始信息：最后修改时间（毫秒）、格式、字节数；拿不到 = 0 / null */
                     val modified: Long = 0L, val mime: String? = null, val bytes: Long = 0L,
                     /** 这条音频在 MediaStore 的判定下是不是「录音」（isRecording 的结论，ON_DEMAND 下被带进来的音乐是 false）。
                      *  media.list 的 is_recording 用它，不再一律写 true —— 否则模型会把音乐当录音转写 */
                     val recording: Boolean = false)

    /** Core 下发的 max_seconds 的默认值和上限：16 kHz 16 位单声道一秒 32 KB，30 分钟约 58 MB 已是内存里整段攒下来的极限；
     *  不夹的话 Core 配错一个大数就整段解进内存（OOM），且 秒数 × 32000 在 Int 里 18 小时就溢出 */
    const val DEFAULT_SECONDS = 300
    const val MAX_SECONDS_CAP = 1800

    fun secondsOf(raw: Int?): Int = (raw ?: DEFAULT_SECONDS).coerceIn(1, MAX_SECONDS_CAP)

    /** maxSeconds 秒的 PCM 字节数（用 Long 乘再夹，不在 Int 里溢出） */
    fun pcmBytes(seconds: Int): Int = (seconds.toLong().coerceIn(0L, MAX_SECONDS_CAP.toLong()) * RATE * 2).toInt()

    /** 系统给的标记里，铃声、闹钟、通知音不算；系统标了是录音的算；没标录音的只收不是音乐的那些 */
    fun isRecording(ringtone: Boolean, alarm: Boolean, notification: Boolean, music: Boolean, recording: Boolean): Boolean =
        isRecording(null, null, null, ringtone, alarm, notification, music, recording)

    /** 看哪些音频的用途：节律（SYNC）只认录音；按需取回（ON_DEMAND，media.list / media.fetch 共用同一个）连音乐也能点名取回 */
    enum class Scope(val includeMusic: Boolean) { SYNC(false), ON_DEMAND(true) }

    /**
     * 录音目录（MediaStore 的 RELATIVE_PATH，小写、带结尾 /）—— **只看目录就认，不看扩展名、不看 is_music**：
     * MIUI 录音机的 sound_recorder/app_rec（普通录音）、call_rec（通话录音）、fm_rec（FM 录音），各家录音 App 的 Recordings、
     * 播客（是说话，值得转写）、中文「录音」目录、以及泛指的 recorder。这一档是为了 MIUI/API 30 那种「录音被标成 is_music=1」的形态。
     */
    val RECORDING_DIRS = listOf(
        "sound_recorder/", "app_rec/", "call_rec/", "fm_rec/", "miui/sound_recorder/",
        "recordings/", "recording/", "podcasts/", "podcast/", "录音/", "recorder/", "voicerecorder/",
    )

    /** 音乐目录：这里的音频**一律不转文字**（宁可漏一条，也不把整个音乐库送去转写）。此档优先于文件名、mime、is_music */
    val MUSIC_DIRS = listOf("music/", "ringtones/", "alarms/", "notifications/", "铃声/")

    /** 录音文件名的特征（小写）：中文「录音 / 会议 / 通话」、rec 前缀目录名已被上面覆盖，这里管 rec-/rec_/rec. 、voice memo、interview */
    val NAME_HINTS = listOf("录音", "会议", "通话", "interview", "meeting", "memo", "voice", "rec_", "rec-", "rec.", "recording", "_rec")

    /** 录音常见的容器 / mime（m4a = audio/mp4、aac、amr、3gp、wav）：MIUI 录音机出的就是 m4a。mp3 / flac 不算 —— 那是音乐的样子 */
    val RECORDING_MIMES = listOf("audio/mp4", "audio/x-m4a", "audio/m4a", "audio/aac", "audio/aac-adts", "audio/amr", "audio/amr-wb", "audio/3gpp", "audio/wav", "audio/x-wav")
    val RECORDING_EXTS = listOf(".m4a", ".aac", ".amr", ".3gp", ".wav", ".opus")

    /**
     * 这一条音频算不算录音。**判定优先级（高 → 低）**：
     *  0. 系统分类的铃声 / 闹钟 / 通知音 → 不算（这三类不看别的，怎么都不转）
     *  1. 目录特征：MUSIC_DIRS → 不算（音乐反例保护）；RECORDING_DIRS → 算
     *  2. 文件名特征（NAME_HINTS，如「会议1-首次拜访.m4a」）→ 算
     *  3. 系统的 IS_RECORDING=1（API 31+ 才有这一列）→ 算
     *  4. mime / 扩展名是录音容器（m4a/aac/amr/3gp/wav）→ 算
     *  5. 兜底：is_music=0 → 算，is_music=1 → 不算（老形态 / API<31 没 IS_RECORDING 时的原行为）
     * name / path / mime 拿不到（老调用、旧系统没 RELATIVE_PATH）时自动跳过 1–4 档，等价于原来的 `recording || !music`。
     */
    fun isRecording(name: String?, path: String?, mime: String?, ringtone: Boolean, alarm: Boolean, notification: Boolean,
                    music: Boolean, recording: Boolean): Boolean {
        if (ringtone || alarm || notification) return false
        val p = path?.lowercase()?.replace('\\', '/')?.let { if (it.endsWith("/")) it else "$it/" }.orEmpty()
        val n = name?.lowercase().orEmpty()
        if (p.isNotEmpty()) {
            if (MUSIC_DIRS.any { p.contains(it) }) return false
            if (RECORDING_DIRS.any { d -> p.split('/').any { it == d.trimEnd('/') } || p.contains(d) }) return true
        }
        if (n.isNotEmpty() && NAME_HINTS.any { n.contains(it) }) return true
        if (recording) return true
        val m = mime?.lowercase().orEmpty()
        if (m.isNotEmpty() && RECORDING_MIMES.any { m.startsWith(it) }) return true
        val ext = n.substringAfterLast('.', "")
        if (RECORDING_EXTS.any { it == ".$ext" }) return true
        return !music
    }

    /** 某个用途下这条音频要不要看：录音本身要看；ON_DEMAND 连音乐也看（节律那条路永远 SYNC，音乐不进转写）。
     *  media.list 与 media.fetch 必须用同一个 scope 判断，否则「list 列得出来、fetch 取不回来」 */
    fun listed(scope: Scope, recording: Boolean, ringtone: Boolean, alarm: Boolean, notification: Boolean): Boolean =
        !ringtone && !alarm && !notification && (recording || scope.includeMusic)

    /** 这一轮送哪几条：读取开着的源里没送过的，新出现的（进来时间不早于这个源开始读的时刻 base）先、新的在前；backfill 开着才补存量。
     *  返回 (条目, 是不是新出现的) */
    fun pick(all: List<Media>, done: Set<Long>, readOn: Collection<String>, base: Map<String, Long>, backfill: Boolean, n: Int = BATCH): List<Pair<Media, Boolean>> {
        val todo = all.filter { it.source in readOn && it.id !in done }
        val (fresh, old) = todo.partition { it.added >= (base[it.source] ?: Long.MAX_VALUE) }
        val out = fresh.sortedByDescending { it.added }.map { it to true }
        return (out + if (backfill) old.sortedByDescending { it.at }.map { it to false } else emptyList()).take(n)
    }

    /** 交错的 16 位样本（channels 路）→ 单声道 16 kHz 小端字节：各路取平均，再按线性插值换采样率 */
    fun toMono16k(samples: ShortArray, channels: Int, rate: Int): ByteArray {
        val ch = channels.coerceAtLeast(1)
        val frames = samples.size / ch
        val mono = FloatArray(frames) { f -> var s = 0; for (c in 0 until ch) s += samples[f * ch + c]; s.toFloat() / ch }
        val outN = if (rate <= 0 || frames == 0) 0 else (frames.toLong() * RATE / rate).toInt()
        val out = ByteArray(outN * 2)
        for (i in 0 until outN) {
            val pos = i.toDouble() * rate / RATE
            val a = pos.toInt().coerceAtMost(frames - 1)
            val b = (a + 1).coerceAtMost(frames - 1)
            val v = (mono[a] + (mono[b] - mono[a]) * (pos - a)).toInt().coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt())
            out[i * 2] = (v and 0xff).toByte()
            out[i * 2 + 1] = (v shr 8 and 0xff).toByte()
        }
        return out
    }

    /** 视频取帧的时间点（微秒）：把整段均分成 frames + 1 份，取中间的分界点，避开片头片尾 */
    fun frameTimes(durationMs: Long, frames: Int): List<Long> =
        if (durationMs <= 0 || frames <= 0) emptyList() else (1..frames).map { durationMs * 1000 * it / (frames + 1) }

    // ---------------- 按需取回（media.fetch，D14）的分段 ----------------

    /** 一段要投给 Core 的原件切片：name 就是 Core 那边的名字（<origin>-p<k>of<n>，落 media_text.NAME_RE 的 ^[A-Za-z0-9_-]{1,80}$） */
    data class Part(val no: Int, val total: Int, val startMs: Long, val endMs: Long, val name: String)

    /** 一次 media.fetch 最多投几段：一段 ≤ max_seconds（300 s ≈ 9.6 MB），12 段 ≈ 一小时，再长就分批取，别把一次 invoke 拖过 10 分钟时限 */
    const val PARTS_PER_FETCH = 12

    /** 原件的稳定 id（media_origins 契约）：<a><MediaStore id>-<指纹 8 位 16 进制>。指纹只跟文件本身走（字节数 + 最后修改时间），
     *  同一份原件每次列 / 每次取回都一样；重录一遍（大小或修改时间变了）就是新原件，不会把旧段的转写认成新的。 */
    fun originOf(mediaStoreId: Long, sizeBytes: Long, modifiedMs: Long): String =
        "a$mediaStoreId-" + String.format("%08x", (sizeBytes * 31 + modifiedMs).toInt())

    /**
     * 原件 → 要投的段。时长不知道时按字节估（16 kHz 单声道一秒 32 KB，同 RATE）。
     * fromPart：上一批投到第几段（1 起），分批取的时候从下一段接着投。
     * 返回的这一批最多 PARTS_PER_FETCH 段；total 一直是整条的总段数（Core 据此知道覆盖到哪）。
     */
    fun partsOf(origin: String, durationMs: Long, sizeBytes: Long, maxSeconds: Int, fromPart: Int = 1): List<Part> {
        val seconds = when {
            durationMs > 0 -> (durationMs + 999) / 1000
            sizeBytes > 0 -> (sizeBytes + RATE * 2 - 1) / (RATE * 2)
            else -> 1L
        }
        val width = secondsOf(maxSeconds).toLong()
        val total = ((seconds + width - 1) / width).toInt().coerceAtLeast(1)
        val first = fromPart.coerceIn(1, total)
        return (first..total).take(PARTS_PER_FETCH).map { no ->
            val startMs = (no - 1) * width * 1000
            Part(no, total, startMs, minOf(startMs + width * 1000, if (durationMs > 0) durationMs else startMs + width * 1000),
                "$origin-p${"%03d".format(no)}of${"%03d".format(total)}")
        }
    }

    /** 几帧取出的字拼在一起：空的、和上一帧一样的不要 */
    fun joinFrames(texts: List<String>): String =
        texts.map { it.trim() }.filter { it.isNotEmpty() }.fold(mutableListOf<String>()) { acc, t -> if (acc.lastOrNull() != t) acc += t; acc }.joinToString("\n")
}
