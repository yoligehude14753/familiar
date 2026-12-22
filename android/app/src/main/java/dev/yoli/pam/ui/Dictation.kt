// 输入栏的语音输入状态（voice_input 模块，docs/design/voice-input.md）：点麦克风 → 申请录音权限 → 识别 → 边识别边写进输入框。
// 只在现有麦克风键上做状态：启动中（引擎还没起来，样式随识别中）/ 听着（浅 accent 圆底、图标呼吸，同 web .composer-mic.on，引擎回报就绪才显示）/ 识别中（图标半透明）/ 缺录音权限（灰，点了申请或出原因一行）。
// 本机引擎只有自带模型（VoiceInput.choose，SherpaDictationEngine），系统本机识别不参与。
// 走本机还是服务器（AsrRoute，用户 11-12 定、11-17 改）：识别方式「自动」（默认）时自带模型能用就用它，模型没下完、引擎起不来 / 模型损坏、内存低、跟不上时
// 交给连着的 Familiar 服务器（ServerDictationEngine），服务器不行就留在本机；「只用这台手机」「只用服务器」照设置走。只在开始那一下选，中途不换。
// Core 的模型还没下好（reason = no_model）：这一次照常请求，Core 由此开始下，阶段留在启动中显示进度；下好后用户再点一次开始。
// 「自动」时自带模型在后台下（按 policy 只在不计流量的网络）；「只用这台手机」还是点灰麦克风出下载行、用户点了才下。
// 识别出的字接在开始听之前框里已有的字后面；用户中途自己改了字就停止听，不覆盖用户的修改。
package dev.yoli.pam.ui

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat
import dev.yoli.pam.R
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.tr
import dev.yoli.pam.voice.AsrModel
import dev.yoli.pam.voice.AsrRoute
import dev.yoli.pam.voice.DictationEngine
import dev.yoli.pam.voice.ServerDictationEngine
import dev.yoli.pam.voice.SherpaDictationEngine
import dev.yoli.pam.voice.VoiceInput
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

/** 启动中（Starting）= 引擎还没回报就绪：模型加载、Core 接受开始；就绪后才是正在听。 */
enum class DictPhase { Idle, Starting, Listening, Finishing;
    /** 引擎回报就绪：只有启动中会变成正在听 */
    fun ready(): DictPhase = if (this == Starting) Listening else this
}

@Stable
class Dictation {
    var phase by mutableStateOf(DictPhase.Idle); internal set
    /** 输入栏上方那一行原因；显示约 2 秒后清掉 */
    var tip by mutableStateOf<String?>(null)
    /** 自带模型的状态（AsrModel.state） */
    var model by mutableStateOf<AsrModel.State>(AsrModel.State.Unknown); internal set
    /** 输入栏上方显示自带模型的下载行（点了灰麦克风之后；下好后出一次「已就绪」再收起） */
    var offer by mutableStateOf(false)
    /** 识别方式（这台设备的设置） */
    var mode by mutableStateOf(AsrRoute.mode.value); internal set
    /** 服务器识别现在能不能用（没连上算不能） */
    var server by mutableStateOf(AsrRoute.Server.OFFLINE); internal set
    /** 这次听写交给了服务器：输入栏给一个很轻的标记 */
    var viaServer by mutableStateOf(false); internal set
    /** Core 的识别模型还没下好、这一次在等它：启动中显示它的进度（have / size） */
    var coreModel by mutableStateOf<AsrRoute.CoreModel?>(null); internal set
    val choice: VoiceInput.Engine get() = VoiceInput.choose(AsrModel.avail(model), SherpaDictationEngine.supported)
    /** 不看内存和本机健康的预判（显示用）；真开始时按当下再判一次 */
    val plan: AsrRoute.Decision get() = AsrRoute.decide(mode, choice, server, false, AsrRoute.Health(), 0)
    private val localShown: Boolean get() = choice == VoiceInput.Engine.Sherpa || choice == VoiceInput.Engine.Offer
    /** 放麦克风：本机有引擎（或能下模型），或服务器能去请求；「只用服务器」总放（不可用时灰着说原因）；还不知道本机模型情况且服务器也不行时先不放 */
    val available: Boolean get() = when (mode) {
        AsrRoute.Mode.Local -> localShown
        AsrRoute.Mode.Server -> true
        AsrRoute.Mode.Auto -> localShown || server.usable || choice != VoiceInput.Engine.Pending
    }
    /** 要先下载自带模型：麦克风灰掉，点了出下载行（服务器也接不了的时候） */
    val needsModel: Boolean get() = mode != AsrRoute.Mode.Server && plan.use == AsrRoute.Use.None && choice == VoiceInput.Engine.Offer
    /** 本机和服务器都接不了（其余情况）：麦克风灰掉，点了说两边各自的原因 */
    val blocked: Boolean get() = available && plan.use == AsrRoute.Use.None && !needsModel
    internal var onDownload: () -> Unit = {}
    fun download() = onDownload()
    fun pause() = AsrModel.pause()
    /** 有没有录音权限；没有时麦克风灰掉，点了申请 */
    var permitted by mutableStateOf(false); internal set
    internal var session: DictationEngine? = null
    internal var prefix = ""
    internal var written = ""
    internal var onMic: () -> Unit = {}

    fun tap() = onMic()

    /** 切后台、锁屏、来电：启动中的取消，听着的按已说的收尾 */
    internal fun interrupt() { if (phase == DictPhase.Starting) cancel() else if (phase == DictPhase.Listening) session?.stop() }

    /** 离开页面、切会话、发送：停掉，已写进去的字留着。 */
    fun cancel() {
        session?.cancel(); session = null
        phase = DictPhase.Idle
        coreModel = null
        viaServer = false
        offer = false
    }
}

fun whyText(w: VoiceInput.Why): String = tr(when (w) {
    VoiceInput.Why.NoPermission -> R.string.cc_mic_why_no_permission
    VoiceInput.Why.MicBusy -> R.string.cc_mic_why_mic_busy
    VoiceInput.Why.NoSpeech -> R.string.cc_mic_why_no_speech
    VoiceInput.Why.ModelCorrupt -> R.string.cc_mic_why_model_corrupt
    VoiceInput.Why.EngineFailed -> R.string.cc_mic_why_engine_failed
    VoiceInput.Why.ServerBusy -> R.string.vs_why_busy
    VoiceInput.Why.ServerDown -> R.string.vs_why_error
    VoiceInput.Why.ServerLost -> R.string.vs_why_lost
})

/** 服务器识别不可用的原因（hello_ok.voice.server.reason，AsrRoute.Server） */
fun serverWhyText(reason: String?): String = tr(when (reason) {
    "offline" -> R.string.vs_why_offline
    "off" -> R.string.vs_why_off
    "no_engine" -> R.string.vs_why_no_engine
    "no_model" -> R.string.vs_why_no_model
    "engine_failed" -> R.string.vs_why_engine_failed
    "busy" -> R.string.vs_why_busy
    else -> R.string.vs_why_error
})

/** 两边都接不了时那一句：「只用服务器」只说服务器的原因；其余说本机的 +「；」+ 服务器的 */
fun blockedText(d: Dictation): String {
    val p = d.plan
    val server = serverWhyText(p.server.ifEmpty { d.server.reason })
    if (d.mode == AsrRoute.Mode.Server) return tr(R.string.vs_why_server_only, server)
    val local = when (d.choice) {
        VoiceInput.Engine.Offer -> tr(R.string.vs_local_model_not_ready)
        else -> tr(R.string.cc_mic_why_no_ondevice)
    }
    return tr(R.string.vs_why_both, local, server)
}

/** [read] 取输入框现在的字，[write] 程序写字（不算用户输入）。换 [draftKey] 时停掉正在听的。[active] 模块开着且这个输入栏放麦克风：否则不探引擎、不问模型。 */
@Composable
fun rememberDictation(draftKey: String, read: () -> String, write: (String) -> Unit, active: Boolean = true): Dictation {
    val ctx = LocalContext.current
    val d = remember { Dictation() }
    val readNow by rememberUpdatedState(read)
    val writeNow by rememberUpdatedState(write)
    val activeNow by rememberUpdatedState(active)
    fun granted() = ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
    val g = LocalGraph.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    remember { AsrRoute.load(ctx) }
    LaunchedEffect(Unit) { AsrModel.state.collect { d.model = it } }
    LaunchedEffect(Unit) { AsrRoute.mode.collect { d.mode = it } }
    LaunchedEffect(Unit) {
        combine(g.client.state, g.client.voiceServer) { s, v -> if (s is ConnState.Connected) v else AsrRoute.Server.OFFLINE }.collect { v ->
            d.server = v
            // 在等 Core 下模型（启动中）：进度跟着 voice.model 走；下好了收起等待（麦克风可用，用户再点一次开始，不自动开麦）；带 error 按服务器出错显示
            if (d.coreModel != null && d.phase == DictPhase.Starting && d.session == null) when (AsrRoute.coreWait(v.model)) {
                AsrRoute.CoreWait.Keep -> v.model?.let { d.coreModel = it }
                AsrRoute.CoreWait.Ready -> { d.coreModel = null; d.phase = DictPhase.Idle }
                AsrRoute.CoreWait.Failed -> { d.coreModel = null; d.phase = DictPhase.Idle; d.tip = whyText(VoiceInput.Why.ServerDown) }
            }
        }
    }
    // 看自带模型：本机已下好不联网；握手清单到了才知道要不要下。只用服务器时不问；下载中、上次下失败（等用户点重试）也不重置
    fun refreshModel() {
        if (activeNow && d.mode != AsrRoute.Mode.Server && SherpaDictationEngine.supported && d.model !is AsrModel.State.Downloading && d.model !is AsrModel.State.Failed)
            scope.launch { AsrModel.refresh(g) }
    }
    LaunchedEffect(active, d.mode) {
        if (!active) return@LaunchedEffect
        d.permitted = granted()
        refreshModel()
    }
    // 「自动」：自带模型在后台下（不用点；系统识别不参与，每台手机都要自带模型），下好之后本机接手；用户点过暂停就不自己再开
    LaunchedEffect(active, d.mode, d.model) {
        val m = d.model
        if (!active || !SherpaDictationEngine.supported || m !is AsrModel.State.Available || AsrModel.pausedByUser) return@LaunchedEffect
        val metered = runCatching { ctx.getSystemService(android.net.ConnectivityManager::class.java)?.isActiveNetworkMetered }.getOrNull() ?: true
        if (AsrRoute.autoDownload(d.mode, g.client.voicePolicy, metered)) AsrModel.start(g)
    }
    // hello_ok 到了 / 重连后清单变了（换了模型）：按新清单再判断一次，本机对不上就当没下过
    LaunchedEffect(Unit) {
        g.client.asrModels.collect { h ->
            if (h == null || !activeNow || d.mode == AsrRoute.Mode.Server || !SherpaDictationEngine.supported) return@collect
            if (d.model !is AsrModel.State.Downloading) AsrModel.refresh(g)
        }
    }
    d.onDownload = { AsrModel.start(g) }
    // 从系统设置回来：权限可能改了。切后台、锁屏（ON_STOP）：停听写，已识别的字留在框里（照系统输入法）
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val o = LifecycleEventObserver { _, e ->
            if (e == Lifecycle.Event.ON_RESUME) { d.permitted = granted(); if (d.model == AsrModel.State.Unknown) refreshModel() }
            if (e == Lifecycle.Event.ON_STOP) d.interrupt()
        }
        owner.lifecycle.addObserver(o)
        onDispose { owner.lifecycle.removeObserver(o) }
    }
    // 来电响铃、接通电话或网络通话：同样停
    val audio = remember { ctx.getSystemService(android.media.AudioManager::class.java) }
    DisposableEffect(audio) {
        if (audio == null || android.os.Build.VERSION.SDK_INT < android.os.Build.VERSION_CODES.S) return@DisposableEffect onDispose {}
        val l = android.media.AudioManager.OnModeChangedListener { m -> if (VoiceInput.callInterrupts(m)) d.interrupt() }
        audio.addOnModeChangedListener(ContextCompat.getMainExecutor(ctx), l)
        onDispose { audio.removeOnModeChangedListener(l) }
    }
    DisposableEffect(draftKey) { onDispose { d.cancel() } }

    fun fail(w: VoiceInput.Why) {
        d.session = null; d.phase = DictPhase.Idle; d.viaServer = false; d.coreModel = null
        refreshModel()
        if (w == VoiceInput.Why.NoPermission) d.permitted = false
        d.tip = whyText(w)
    }

    val main = remember { android.os.Handler(android.os.Looper.getMainLooper()) }
    val link = remember {
        object : ServerDictationEngine.Link {
            override suspend fun request(method: String, params: kotlinx.serialization.json.JsonObject) =
                g.client.request(method, params, timeoutMs = 8_000, waitConnectedMs = 0)
            override fun sendBinary(b: ByteArray) = g.client.sendBinary(b)
            override val frames = g.client.voice
        }
    }

    fun lowMemory(p: AsrRoute.Policy): Boolean = runCatching {
        val am = ctx.getSystemService(android.app.ActivityManager::class.java) ?: return false
        val mi = android.app.ActivityManager.MemoryInfo().also { am.getMemoryInfo(it) }
        mi.lowMemory || mi.availMem < p.minAvailMemMb * 1024 * 1024
    }.getOrDefault(false)

    fun now() = android.os.SystemClock.elapsedRealtime()

    lateinit var run: (AsrRoute.Use) -> Unit

    fun callback(use: AsrRoute.Use) = object : DictationEngine.Callback {
        override fun onReady() { d.phase = d.phase.ready() }
        override fun onCoreModel(model: AsrRoute.CoreModel) {
            if (d.phase == DictPhase.Idle) return
            when (AsrRoute.coreWait(model)) {
                // 这一次不开始：阶段留在启动中，用 have / size 显示进度，下好后用户再点一次
                AsrRoute.CoreWait.Keep -> { d.session = null; d.coreModel = model; d.phase = DictPhase.Starting }
                AsrRoute.CoreWait.Ready -> { d.session = null; d.coreModel = null; d.phase = DictPhase.Idle }
                AsrRoute.CoreWait.Failed -> fail(VoiceInput.Why.ServerDown)
            }
        }
        override fun onPartial(text: String) {
            if (d.phase == DictPhase.Idle) return
            if (readNow() != d.written) { d.cancel(); return } // 用户自己改了字：停，不覆盖
            d.written = VoiceInput.join(d.prefix, text); writeNow(d.written)
        }
        override fun onLevel(rmsDb: Float) {}
        override fun onFinishing() { if (d.phase != DictPhase.Idle) { d.phase = DictPhase.Finishing } }
        override fun onDone(text: String) {
            if (d.phase == DictPhase.Idle) return
            if (readNow() == d.written) { d.written = VoiceInput.join(d.prefix, text); writeNow(d.written) }
            if (use == AsrRoute.Use.Local) AsrRoute.clearFailed()
            d.session = null; d.phase = DictPhase.Idle; d.viaServer = false
        }
        override fun onFailed(why: VoiceInput.Why) {
            if (d.phase == DictPhase.Idle) return
            if (use == AsrRoute.Use.Local && AsrRoute.engineFault(use, why)) AsrRoute.markFailed(now())
            val next = AsrRoute.fallback(d.mode, use, why, d.written != d.prefix, d.choice, d.server)
            if (next != null) { run(next); return } // 还没认出字：这一次换另一边接着听（引擎不可用类原因；权限、麦克风被占不换）
            fail(why)
        }
    }

    run = { use ->
        val ready = d.model as? AsrModel.State.Ready
        val s: DictationEngine? = when {
            use == AsrRoute.Use.Server -> ServerDictationEngine(link, g.scope, callback(use), mic = { ServerDictationEngine.Mic.open(ctx.filesDir) }, post = { f -> main.post(f) })
            ready != null && d.choice == VoiceInput.Engine.Sherpa -> SherpaDictationEngine(ctx, ready.dir, ready.manifest, callback(use), g.client.voicePolicy) { AsrRoute.markSlow(now()) }
            else -> null
        }
        if (s == null) fail(VoiceInput.Why.EngineFailed) else {
            d.viaServer = use == AsrRoute.Use.Server
            d.coreModel = null
            d.phase = DictPhase.Starting // 引擎回报就绪（onReady）才显示正在听
            d.session = s
            s.start()
        }
    }

    fun begin() {
        val pol = g.client.voicePolicy
        val dec = AsrRoute.decide(d.mode, d.choice, d.server, lowMemory(pol), AsrRoute.health, now(), pol)
        if (dec.use == AsrRoute.Use.None) {
            if (d.needsModel) d.offer = !d.offer else d.tip = blockedText(d) // 模型还没下：出 / 收下载行；两边都不行：说原因
            return
        }
        if (audio != null && VoiceInput.callInterrupts(audio.mode)) { d.tip = whyText(VoiceInput.Why.MicBusy); return } // 正在通话：不开始
        d.offer = false
        d.prefix = readNow(); d.written = d.prefix
        run(dec.use)
    }

    val act = ctx as? android.app.Activity
    var asked by remember { mutableStateOf(false) }
    val perm = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
        d.permitted = ok
        if (ok) begin() else d.tip = whyText(VoiceInput.Why.NoPermission)
    }
    d.onMic = {
        when (d.phase) {
            DictPhase.Starting -> d.cancel() // 启动中再点一次 = 取消
            DictPhase.Listening -> d.session?.stop()
            DictPhase.Finishing -> {}
            DictPhase.Idle -> {
                when {
                    d.needsModel -> d.offer = !d.offer // 先下模型，真开始听时再要录音权限
                    d.blocked -> d.tip = blockedText(d)
                    granted() -> { d.permitted = true; begin() }
                    // 拒绝过且系统不再弹框：去本 App 的系统设置页开
                    asked && act != null && !androidx.core.app.ActivityCompat.shouldShowRequestPermissionRationale(act, Manifest.permission.RECORD_AUDIO) -> {
                        d.tip = whyText(VoiceInput.Why.NoPermission)
                        runCatching { ctx.startActivity(android.content.Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS, android.net.Uri.fromParts("package", ctx.packageName, null))) }
                    }
                    else -> { asked = true; perm.launch(Manifest.permission.RECORD_AUDIO) }
                }
            }
        }
    }
    return d
}
