// 一次听写，用自带模型（sherpa-onnx 流式识别，模型见 AsrModel）：AudioRecord 16 kHz 单声道 → 后台线程边送边解码 → 主线程回调。
// 音频只在本进程内存里，不写盘、不上传。和 ServerDictationEngine 同一个 DictationEngine 接口，输入栏不用分两种。
// 先加载识别器、再开录音，录音开了才回报就绪（界面这时才显示「正在听」），加载期间的声音不会在缓冲里堆着、也不会丢开头的字。
// 识别器加载失败：原生库的问题 → 这次进程里不再用自带引擎（engine_failed）；否则重算模型文件的 sha256，有不一致 → model_corrupt 并删掉模型目录等重下，全一致 → engine_failed。
// 端点：说完停顿约 1.2 秒或一直没开口 6 秒自动结束；一次最长 120 秒。
package dev.yoli.pam.voice

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Build
import android.os.Handler
import android.os.Looper
import com.k2fsa.sherpa.onnx.EndpointConfig
import com.k2fsa.sherpa.onnx.EndpointRule
import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineRecognizer
import com.k2fsa.sherpa.onnx.OnlineRecognizerConfig
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig
import com.k2fsa.sherpa.onnx.OnlineZipformer2CtcModelConfig
import java.io.File

class SherpaDictationEngine(context: Context, private val dir: File, private val model: AsrModel.Manifest,
                            private val cb: DictationEngine.Callback,
                            /** 处理耗时持续超过音频时长（AsrRoute.SlowMeter）时调一次：这次照常听完，下一次「自动」改走服务器 */
                            policy: AsrRoute.Policy = AsrRoute.Policy(), private val onSlow: () -> Unit = {}) : DictationEngine {
    companion object {
        const val RATE = 16000
        private const val MAX_MS = 120_000L

        /** 原生库只打了 arm64-v8a（docs/design/voice-input.md）：32 位或 x86 进程里没有，不提供自带引擎。加载失败过也算没有。 */
        @Volatile private var broken = false
        val supported: Boolean
            get() = !broken && android.os.Process.is64Bit() && Build.SUPPORTED_64_BIT_ABIS.firstOrNull() == "arm64-v8a"

        /** 识别器加载一次整个进程复用；模型换了或删了才重建。 */
        @Volatile private var shared: Pair<String, OnlineRecognizer>? = null

        @Synchronized private fun recognizer(dir: File, m: AsrModel.Manifest): OnlineRecognizer {
            val key = dir.path + "@" + m.version + "@" + m.size
            shared?.let { if (it.first == key) return it.second; it.second.release() }
            fun p(role: String) = File(dir, m.file(role).name).path
            val model = if (m.kind == "ctc") OnlineModelConfig(zipformer2Ctc = OnlineZipformer2CtcModelConfig(model = p("model")), tokens = p("tokens"), numThreads = 2)
                else OnlineModelConfig(transducer = OnlineTransducerModelConfig(encoder = p("encoder"), decoder = p("decoder"), joiner = p("joiner")), tokens = p("tokens"), numThreads = 2)
            val cfg = OnlineRecognizerConfig(
                featConfig = FeatureConfig(sampleRate = RATE, featureDim = 80),
                modelConfig = model,
                endpointConfig = EndpointConfig(
                    rule1 = EndpointRule(false, 6.0f, 0.0f),
                    rule2 = EndpointRule(true, 1.2f, 0.0f),
                    rule3 = EndpointRule(false, 0.0f, 120.0f),
                ),
                enableEndpoint = true,
                decodingMethod = "greedy_search",
            )
            return OnlineRecognizer(null, cfg).also { shared = key to it }
        }

        /** 设置页删了模型：放掉原生内存。 */
        @Synchronized fun release() { shared?.second?.release(); shared = null }
    }

    private val ctx = context.applicationContext
    private val main = Handler(Looper.getMainLooper())
    private val slow = AsrRoute.SlowMeter(policy)
    @Volatile private var stopAsked = false
    @Volatile private var over = false

    override fun start() {
        Thread({ run() }, "sherpa-dictation").start()
    }

    @SuppressLint("MissingPermission") // 调用方已确认 RECORD_AUDIO
    private fun run() {
        var rec: AudioRecord? = null
        var last = ""
        try {
            val r = try { recognizer(dir, model) } catch (e: Throwable) {
                // 原生库加载失败：这次进程里不再用自带引擎
                if (e is UnsatisfiedLinkError || e is ExceptionInInitializerError || e is NoClassDefFoundError) {
                    broken = true
                    return fail(VoiceInput.Why.EngineFailed)
                }
                // 模型文件坏了：删掉等重下；文件都对就是引擎的问题
                if (AsrModel.corrupt(dir, model)) { release(); AsrModel.discard(dir, model); return fail(VoiceInput.Why.ModelCorrupt) }
                return fail(VoiceInput.Why.EngineFailed)
            }
            val stream = r.createStream()
            val src = debugPcm()
            if (src == null) {
                val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
                rec = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(min, RATE * 2 * 3))
                if (rec.state != AudioRecord.STATE_INITIALIZED) { stream.release(); return fail(VoiceInput.Why.MicBusy) }
                rec.startRecording()
                if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) { stream.release(); return fail(VoiceInput.Why.MicBusy) }
            }
            if (over) { stream.release(); return }
            post { if (!over) cb.onReady() }
            val buf = ShortArray(RATE / 10) // 100 ms 一块
            var pos = 0
            val until = System.currentTimeMillis() + MAX_MS
            while (!over && !stopAsked && System.currentTimeMillis() < until) {
                val n = if (src != null) {
                    if (pos >= src.size) 0 else { val k = minOf(buf.size, src.size - pos); System.arraycopy(src, pos, buf, 0, k); pos += k; Thread.sleep(100); k }
                } else rec!!.read(buf, 0, buf.size)
                if (n < 0) return fail(VoiceInput.Why.MicBusy)
                if (n == 0 && src != null) break // 测试音频放完
                val t0 = System.nanoTime()
                stream.acceptWaveform(FloatArray(n) { buf[it] / 32768f }, RATE)
                while (r.isReady(stream)) r.decode(stream)
                if (!slow.tripped && slow.add(n * 1000.0 / RATE, (System.nanoTime() - t0) / 1e6)) onSlow()
                val t = r.getResult(stream).text.trim()
                if (t.isNotEmpty() && t != last) { last = t; post { if (!over) cb.onPartial(t) } }
                if (r.isEndpoint(stream)) break
            }
            runCatching { rec?.stop() }
            if (over) { stream.release(); return }
            post { if (!over) cb.onFinishing() }
            stream.acceptWaveform(FloatArray(RATE * 8 / 10), RATE) // 补 0.8 秒静音再收尾，不然最后一个字常被吞掉
            stream.inputFinished()
            while (r.isReady(stream)) r.decode(stream)
            val fin = r.getResult(stream).text.trim().ifEmpty { last }
            stream.release()
            post {
                if (over) return@post
                over = true
                if (fin.isEmpty()) cb.onFailed(VoiceInput.Why.NoSpeech) else cb.onDone(fin)
            }
        } catch (e: Throwable) {
            fail(VoiceInput.Why.MicBusy)
        } finally {
            runCatching { rec?.stop() }; runCatching { rec?.release() }
        }
    }

    private fun fail(why: VoiceInput.Why) = post { if (!over) { over = true; cb.onFailed(why) } }

    /** 只在 debug 包：files/voice_test.pcm（16 kHz 单声道 16 位）存在时用它代替麦克风，模拟器上不外放也能验识别。 */
    private fun debugPcm(): ShortArray? {
        if (!dev.yoli.pam.BuildConfig.DEBUG) return null
        val f = File(ctx.filesDir, "voice_test.pcm").takeIf { it.isFile } ?: return null
        val b = f.readBytes()
        return ShortArray(b.size / 2) { i -> ((b[2 * i].toInt() and 0xff) or (b[2 * i + 1].toInt() shl 8)).toShort() }
    }

    private fun post(f: () -> Unit) { main.post(f) }

    override fun stop() { if (!over) stopAsked = true }

    override fun cancel() { over = true; stopAsked = true }
}
