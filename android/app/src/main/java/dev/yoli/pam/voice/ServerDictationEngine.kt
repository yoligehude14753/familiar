// 一次听写，交给连着的 Familiar 服务器识别（docs/design/voice-input.md「服务器识别」，CONTRACT「语音」）：
// voice.dictation.start → 返回之后才开录音、回报就绪 → 每 100 ms 一块 PCM 走二进制帧（0x56 | stream_no | s16le）→ Core 推 voice.transcript partial
// （整句）→ Core 判说完（endpoint）或用户点停 → voice.dictation.finish 拿最终文字。录音只在内存里一块块发出去，不写盘。
// 错误只有码（busy / idle_timeout / engine_failed / bad_frame / not_available），按码映射成 Why，文字在 strings.xml。
// Core 的模型还没下好：start 回 not_available 并带 model{state, have, size}，这一次不开始，回调 onCoreModel 给界面显示进度（不算失败）。
// 和本机引擎同一个 DictationEngine 接口；开始就失败（忙、不可用、没连上）报 Server* 原因，由输入栏决定要不要换本机接着听。
package dev.yoli.pam.voice

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.Frame
import dev.yoli.pam.proto.bool
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.obj
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.yield
import kotlinx.serialization.json.JsonObject
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder

class ServerDictationEngine(
    private val link: Link,
    private val scope: CoroutineScope,
    private val cb: DictationEngine.Callback,
    /** 开一个 16 kHz 单声道的录音源；返回 null = 麦克风打不开 */
    private val mic: () -> Pcm? = { Mic.open(null) },
    /** 把回调切到主线程（测试里直接调） */
    private val post: (() -> Unit) -> Unit,
    private val maxMs: Long = 120_000,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) : DictationEngine {
    /** 和 Core 的连接：CoreClient 包一层（ui/Dictation.kt），测试换成假的 */
    interface Link {
        suspend fun request(method: String, params: JsonObject): JsonObject
        fun sendBinary(b: ByteArray): Boolean
        val frames: Flow<Frame.Voice>
    }

    /** 录音源：read 阻塞读满一块，返回读到的样本数；0 = 放完了（测试 / debug 音频），负数 = 出错 */
    interface Pcm {
        fun read(buf: ShortArray): Int
        fun close()
    }

    companion object {
        const val RATE = 16000
        const val CHUNK = RATE / 10 // 100 ms

        fun frame(streamNo: Long, pcm: ShortArray, n: Int): ByteArray {
            val b = ByteBuffer.allocate(5 + 2 * n)
            b.put(0x56); b.order(ByteOrder.BIG_ENDIAN).putInt(streamNo.toInt())
            b.order(ByteOrder.LITTLE_ENDIAN)
            for (i in 0 until n) b.putShort(pcm[i])
            return b.array()
        }

        /** 错误码 → 原因：busy → 忙；idle_timeout → 中断（听到一半没了）；其余（engine_failed / bad_frame / not_available、没连上、超时）→ 服务器不可用 */
        fun whyOf(code: String): VoiceInput.Why = when (code) {
            "busy" -> VoiceInput.Why.ServerBusy
            "idle_timeout" -> VoiceInput.Why.ServerLost
            else -> VoiceInput.Why.ServerDown
        }
    }

    @Volatile private var over = false
    @Volatile private var stopAsked = false
    @Volatile private var id: String? = null
    @Volatile var heard = ""; private set
    private var job: Job? = null

    override fun start() {
        job = scope.launch(io) { run() }
    }

    private suspend fun run() {
        val r = try {
            withTimeout(8_000) { link.request("voice.dictation.start", jsonOf("sample_rate_hz" to RATE)) }
        } catch (e: RpcException) {
            // Core 的模型还没下好：这一次不开始，界面显示进度；下好后 voice.model 事件通知，用户再点一次
            val m = if (e.code == "not_available") AsrRoute.CoreModel.of(e.model) else null
            if (m != null && m.ask) return fail(whyOf(e.code)) // 新装 Core 还没问过用户要不要下模型（model.ask）：手机端不替用户同意，这一次按服务器不可用处理，由网页 / Mac 端点同意
            if (m != null && !m.ready) return post { if (!over) { over = true; cb.onCoreModel(m) } }
            return fail(whyOf(e.code))
        } catch (e: kotlinx.coroutines.TimeoutCancellationException) { return fail(VoiceInput.Why.ServerDown) }
        val did = r.str("dictation_id") ?: return fail(VoiceInput.Why.ServerDown)
        val streamNo = r.long("stream_no") ?: return fail(VoiceInput.Why.ServerDown)
        id = did
        if (over) { cancelRemote(did); return }
        val listen = scope.launch {
            link.frames.collect { f ->
                if (f.id != did || over) return@collect
                when (f.type) {
                    "voice.transcript" -> {
                        val t = f.obj.str("text")?.trim().orEmpty()
                        if (t.isNotEmpty() && t != heard) { heard = t; post { if (!over) cb.onPartial(t) } }
                        if (f.obj.bool("endpoint") == true) stopAsked = true
                    }
                    "voice.error" -> { errWhy = whyOf(f.obj.obj("error")?.str("code").orEmpty()); stopAsked = true; lost = true }
                }
            }
        }
        val src = mic() ?: run { listen.cancel(); cancelRemote(did); return fail(VoiceInput.Why.MicBusy) }
        post { if (!over) cb.onReady() } // start 已返回、录音已开：这时才算在听
        val buf = ShortArray(CHUNK)
        var sentMs = 0L
        try {
            while (!over && !stopAsked && !lost && sentMs < maxMs) {
                val n = src.read(buf)
                if (n < 0) { listen.cancel(); cancelRemote(did); return fail(if (heard.isEmpty()) VoiceInput.Why.MicBusy else VoiceInput.Why.ServerLost) }
                if (n == 0) break
                if (!link.sendBinary(frame(streamNo, buf, n))) { lost = true; break }
                sentMs += n * 1000L / RATE
                yield() // 让 endpoint / 出错帧在两块之间生效
            }
        } finally { src.close() }
        if (over) { listen.cancel(); cancelRemote(did); return }
        post { if (!over) cb.onFinishing() }
        val fin = if (lost) null else try {
            withTimeout(8_000) { link.request("voice.dictation.finish", jsonOf("dictation_id" to did)) }.str("text")?.trim()
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException && e !is kotlinx.coroutines.TimeoutCancellationException) throw e
            if (e is RpcException) errWhy = whyOf(e.code)
            null
        }
        listen.cancel()
        if (fin == null) {
            if (!lost) cancelRemote(did)
            // 中途断了：已认出的字留在框里，照实说一句
            return fail(if (heard.isEmpty()) errWhy ?: VoiceInput.Why.ServerDown else VoiceInput.Why.ServerLost)
        }
        val text = fin.ifEmpty { heard }
        post {
            if (over) return@post
            over = true
            if (text.isEmpty()) cb.onFailed(VoiceInput.Why.NoSpeech) else cb.onDone(text)
        }
    }

    @Volatile private var lost = false
    /** Core 推的 voice.error / finish 回的错误码对应的原因（没认出字时报它） */
    @Volatile private var errWhy: VoiceInput.Why? = null

    private fun cancelRemote(did: String) {
        scope.launch(io) { runCatching { withTimeout(5_000) { link.request("voice.dictation.cancel", jsonOf("dictation_id" to did)) } } }
    }

    private fun fail(why: VoiceInput.Why) = post { if (!over) { over = true; cb.onFailed(why) } }

    override fun stop() { if (!over) stopAsked = true }

    override fun cancel() {
        if (over) return
        over = true; stopAsked = true
        id?.let { cancelRemote(it) }
    }

    /** 真麦克风（16 kHz 单声道 VOICE_RECOGNITION，缓冲 3 秒）；debug 包 files/voice_test.pcm 在时按实时速度放它（同本机引擎） */
    object Mic {
        @SuppressLint("MissingPermission") // 调用方已确认 RECORD_AUDIO
        fun open(filesDir: File?): Pcm? {
            debug(filesDir)?.let { return it }
            val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            val rec = runCatching { AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(min, RATE * 2 * 3)) }.getOrNull() ?: return null
            if (rec.state != AudioRecord.STATE_INITIALIZED) { rec.release(); return null }
            rec.startRecording()
            if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) { rec.release(); return null }
            return object : Pcm {
                override fun read(buf: ShortArray): Int = rec.read(buf, 0, buf.size)
                override fun close() { runCatching { rec.stop() }; runCatching { rec.release() } }
            }
        }

        private fun debug(filesDir: File?): Pcm? {
            if (!dev.yoli.pam.BuildConfig.DEBUG || filesDir == null) return null
            val f = File(filesDir, "voice_test.pcm").takeIf { it.isFile } ?: return null
            val b = f.readBytes()
            val all = ShortArray(b.size / 2) { i -> ((b[2 * i].toInt() and 0xff) or (b[2 * i + 1].toInt() shl 8)).toShort() }
            var pos = 0
            return object : Pcm {
                override fun read(buf: ShortArray): Int {
                    if (pos >= all.size) return 0
                    val k = minOf(buf.size, all.size - pos); System.arraycopy(all, pos, buf, 0, k); pos += k
                    Thread.sleep(k * 1000L / RATE); return k
                }
                override fun close() {}
            }
        }
    }
}
