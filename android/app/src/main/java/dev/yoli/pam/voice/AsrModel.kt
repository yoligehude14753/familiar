// 自带识别模型（docs/design/voice-input.md「Android 自带模型」）：手机自己跑 sherpa-onnx 流式模型，卡 / 配置差 / 引擎不可用时交给自己的 Core。
// 清单随握手来（hello_ok.voice.asr_models：每个文件带 name / size / sha256 / urls），不再向 Core 取 <id>.json，也不依赖 Core 有没有这份模型。
// 文件按 urls 的顺序轮流试（Core 自己的相对路径用当前入口拼成绝对地址，镜像是绝对地址原样用），请求不带令牌，Range 续传，下完比 sha256。
// 存 filesDir/asr/<ID>/：先写 <name>.part，按已有字节续传；大小和 sha256 都对上才改名；全部就位最后写 manifest.json，它在 = 已下好。
// 握手清单与本机 manifest.json 对不上（换了模型）= 当作没下过，按新清单重下，不提示。
package dev.yoli.pam.voice

import dev.yoli.pam.Graph
import dev.yoli.pam.net.AuthApi
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import kotlinx.serialization.json.put
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

object AsrModel {
    /** 默认模型：sherpa-onnx streaming-zipformer-multi-zh-hans int8（约 76 MB，中文流式，无标点）；清单由 Core 随握手下发 */
    const val ID = "zh-multi-int8"
    /** 每种模型要的文件角色 */
    val ROLES = mapOf("transducer" to listOf("encoder", "decoder", "joiner", "tokens"), "ctc" to listOf("model", "tokens"))
    private const val MARGIN = 8L * 1024 * 1024
    private const val TRIES = 4
    private val SAFE = Regex("^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
    private val HEX64 = Regex("^[0-9a-f]{64}$")

    data class FileSpec(val role: String, val name: String, val size: Long, val sha256: String)
    /** [raw] 是不带地址的规范 JSON（落盘成 manifest.json）；[urls] 是握手里每个文件的下载地址（文件名 → 地址表），不参与相等判断。 */
    data class Manifest(val id: String, val version: String, val kind: String, val files: List<FileSpec>, val raw: String) {
        val size: Long get() = files.sumOf { it.size }
        fun file(role: String): FileSpec = files.first { it.role == role }
        var urls: Map<String, List<String>> = emptyMap(); private set
        fun withUrls(u: Map<String, List<String>>): Manifest = copy().also { it.urls = u }
    }

    /** 清单不合格（缺角色、重名、文件名带路径、大小或 sha256 格式不对）返回 null：按没有这个模型处理。 */
    fun parse(raw: String): Manifest? = runCatching { Json.parseToJsonElement(raw).jsonObject }.getOrNull()?.let { parse(it) }

    /** 握手里 voice.asr_models 的一项（也是 manifest.json 的格式，后者没有 urls）。 */
    fun parse(o: JsonObject): Manifest? = runCatching {
        val kind = o["kind"]?.jsonPrimitive?.content ?: "transducer"
        val need = ROLES[kind] ?: return null
        val urls = HashMap<String, List<String>>()
        val files = o["files"]!!.jsonArray.map { e ->
            val j = e.jsonObject
            val spec = FileSpec(j["role"]!!.jsonPrimitive.content, j["name"]!!.jsonPrimitive.content, j["size"]!!.jsonPrimitive.long,
                j["sha256"]!!.jsonPrimitive.content.lowercase())
            (j["urls"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content }?.let { urls[spec.name] = it }
            spec
        }.filter { it.role in need }
        if (files.map { it.role }.sorted() != need.sorted() || files.map { it.name }.toSet().size != files.size) return null
        if (files.any { !SAFE.matches(it.name) || it.name == "manifest.json" || it.size <= 0 || !HEX64.matches(it.sha256) }) return null
        val id = o["id"]?.jsonPrimitive?.content ?: ID
        val version = o["version"]?.jsonPrimitive?.content.orEmpty()
        Manifest(id, version, kind, files, canonical(id, version, kind, files)).withUrls(urls)
    }.getOrNull()

    private fun canonical(id: String, version: String, kind: String, files: List<FileSpec>): String = buildJsonObject {
        put("id", id); put("version", version); put("kind", kind)
        put("files", buildJsonArray { files.forEach { f -> add(buildJsonObject { put("role", f.role); put("name", f.name); put("size", f.size); put("sha256", f.sha256) }) } })
    }.toString()

    /** 握手清单里的地址表 → 这次能用的绝对地址：绝对地址原样用，以 / 开头的是 Core 自己的路径，用 [bases]（当前连的入口）拼；没有入口就跳过。顺序不变。 */
    fun resolve(urls: List<String>, bases: List<String>): List<String> = urls.flatMap { u ->
        when {
            u.startsWith("https://") || u.startsWith("http://") -> listOf(u)
            u.startsWith("/") -> bases.map { it.trimEnd('/') + u }
            else -> emptyList()
        }
    }.distinct()

    /** 本机已下好的模型：manifest.json 在、每个文件大小都对（sha256 在下载时验过，不每次重算 69 MB）。 */
    fun local(dir: File): Manifest? {
        val m = File(dir, "manifest.json").takeIf { it.isFile }?.let { parse(it.readText()) } ?: return null
        return m.takeIf { it.files.all { f -> File(dir, f.name).let { x -> x.isFile && x.length() == f.size } } }
    }

    /** 已在本机的字节：下完的按全长，.part 按长度，比应有的还长的当 0（会重下）。 */
    fun have(dir: File, m: Manifest): Long = m.files.sumOf { f ->
        val done = File(dir, f.name); val part = File(dir, f.name + ".part")
        when {
            done.isFile && done.length() == f.size -> f.size
            part.isFile && part.length() <= f.size -> part.length()
            else -> 0L
        }
    }

    /** 本机占用（设置页显示）：目录下所有文件。 */
    fun onDisk(dir: File): Long = dir.walkTopDown().filter { it.isFile }.sumOf { it.length() }

    enum class Outcome { Done, Paused, Network, Hash, Space, Gone }

    /**
     * 下载或续传整个模型（阻塞，在 IO 线程调）。[urls] 给文件名返回要轮流试的地址（请求不带令牌）；
     * 一个地址失败（404、连不上、断了）就换下一个，已有的 .part 接着续；[paused] 每块之间看一次；[progress] 报已在本机的总字节。
     */
    fun download(http: OkHttpClient, urls: (String) -> List<String>, dir: File, m: Manifest,
                 paused: () -> Boolean = { false }, progress: (Long) -> Unit = {}): Outcome {
        dir.mkdirs()
        File(dir, "manifest.json").delete() // 下载中不算已下好
        if (dir.usableSpace < m.size - have(dir, m) + MARGIN) return Outcome.Space
        for (f in m.files) {
            val done = File(dir, f.name)
            if (done.isFile && done.length() == f.size) continue
            done.delete()
            val part = File(dir, f.name + ".part")
            if (part.length() > f.size) part.delete()
            val list = urls(f.name).ifEmpty { return Outcome.Network }
            val before = have(dir, m) - part.length()
            var tries = 0
            var gone = 0
            while (part.length() < f.size) {
                when (val r = fetchOnce(http, list[tries % list.size], part, f.size, paused) { progress(before + it) }) {
                    null -> {}
                    Outcome.Network, Outcome.Gone -> {
                        tries++
                        if (r == Outcome.Gone) gone++
                        // 每个地址都回 404 才算「没有这个文件」；其余失败多试几轮
                        val stop = if (gone == tries) tries >= list.size else tries >= maxOf(TRIES, list.size)
                        if (stop) return if (gone == tries) Outcome.Gone else Outcome.Network
                    }
                    else -> return r
                }
            }
            if (sha256(part) != f.sha256) { part.delete(); return Outcome.Hash }
            if (!part.renameTo(done)) return Outcome.Network
        }
        File(dir, "manifest.json.tmp").apply { writeText(m.raw) }.renameTo(File(dir, "manifest.json"))
        // 换了版本留下的旧文件
        val keep = m.files.map { it.name }.toSet() + "manifest.json"
        dir.listFiles()?.filter { it.name !in keep }?.forEach { it.delete() }
        return Outcome.Done
    }

    /**
     * 下载，碰到校验不对或文件没了（Core 换了模型）就用 [latest] 取握手里现在的清单：清单变了按新的重下，没变就照实报。返回结果和最后用的清单。
     */
    fun downloadFresh(http: OkHttpClient, urls: (String) -> List<String>, dir: File, m: Manifest, latest: () -> Manifest?,
                      paused: () -> Boolean = { false }, progress: (Long) -> Unit = {}): Pair<Outcome, Manifest> {
        var cur = m
        repeat(3) {
            val out = download(http, urls, dir, cur, paused, progress)
            if (out != Outcome.Hash && out != Outcome.Gone) return out to cur
            val fresh = latest() ?: return out to cur
            if (same(fresh, cur)) return out to cur
            cur = fresh
        }
        return download(http, urls, dir, cur, paused, progress) to cur
    }

    /** 两份清单是不是同一个模型：版本和每个文件（名字、大小、sha256）都一样。 */
    fun same(a: Manifest, b: Manifest): Boolean = a.version == b.version && a.kind == b.kind && a.files.toSet() == b.files.toSet()

    /** 模型目录里有没有坏文件：缺文件，或任何一个文件的 sha256 和清单不一致。 */
    fun corrupt(dir: File, m: Manifest): Boolean = m.files.any { f -> File(dir, f.name).let { !it.isFile || sha256(it) != f.sha256 } }

    /** 坏文件自愈：删掉整个模型目录，状态回到「未下载」（有握手清单就是 Available），下次按清单重下。 */
    fun discard(dir: File, m: Manifest) {
        dir.deleteRecursively()
        _state.value = State.Available(m, 0)
    }

    /** 下一段：.part 有内容就带 Range（206 追加，200 说明不支持续传就从头写）。正常读完返回 null。 */
    private fun fetchOnce(http: OkHttpClient, url: String, part: File, size: Long, paused: () -> Boolean, progress: (Long) -> Unit): Outcome? {
        val have = if (part.isFile) part.length() else 0L
        val req = Request.Builder().url(url).apply {
            if (have > 0) header("Range", "bytes=$have-")
        }.build()
        try {
            http.newCall(req).execute().use { r ->
                when {
                    r.code == 404 -> return Outcome.Gone
                    r.code == 416 && have > 0 -> { part.delete(); return Outcome.Network }
                    !r.isSuccessful -> return Outcome.Network
                }
                val append = have > 0 && r.code == 206
                var now = if (append) have else 0L
                var shown = now
                r.body!!.byteStream().use { input ->
                    FileOutputStream(part, append).use { out ->
                        val buf = ByteArray(64 * 1024)
                        while (true) {
                            if (paused()) return Outcome.Paused
                            val n = input.read(buf); if (n < 0) break
                            if (now + n > size) { part.delete(); return Outcome.Hash } // 比清单说的还长：文件不对
                            out.write(buf, 0, n); now += n
                            if (now - shown >= 256 * 1024) { shown = now; progress(now) }
                        }
                    }
                }
                progress(now)
                if (now < size) return Outcome.Network // 连接提前断了：算一次失败，下一次从 .part 续
            }
        } catch (e: IOException) {
            return Outcome.Network
        }
        return null
    }

    fun sha256(f: File): String {
        val md = MessageDigest.getInstance("SHA-256")
        f.inputStream().use { i -> val buf = ByteArray(64 * 1024); while (true) { val n = i.read(buf); if (n < 0) break; md.update(buf, 0, n) } }
        return md.digest().joinToString("") { "%02x".format(it) }
    }

    /** 大小给人看：MB 取整（清单 69.4 MB 显示 69）。 */
    fun mb(bytes: Long): String = ((bytes + 524288) / 1048576).toString()

    // ---- 进程里的状态（输入栏和设置页共用）----

    sealed interface State {
        /** 握手还没到（或连不上过）、本机也没有：先不放麦克风 */
        data object Unknown : State
        /** 握手清单有、本机还没下完（含换了模型）：[have] 已下字节 */
        data class Available(val manifest: Manifest, val have: Long) : State
        data class Downloading(val manifest: Manifest, val have: Long) : State
        data class Failed(val manifest: Manifest, val have: Long, val why: Outcome) : State
        /** 本机下好了 */
        data class Ready(val dir: File, val manifest: Manifest) : State
    }

    fun avail(s: State): VoiceInput.ModelAvail = when (s) {
        State.Unknown -> VoiceInput.ModelAvail.Unknown
        is State.Ready -> VoiceInput.ModelAvail.Ready
        else -> VoiceInput.ModelAvail.Hosted
    }

    /**
     * 按本机目录和握手清单判状态：本机下好了且和清单一致（或握手里没有这个模型 / 还没握手，离线也能用）= Ready；
     * 握手有清单而本机没有或对不上 = Available（按清单下）；都没有 = Unknown。
     */
    fun stateFor(dir: File, hosted: Manifest?): State {
        val l = local(dir)
        return when {
            l != null && (hosted == null || same(l, hosted)) -> State.Ready(dir, l)
            hosted != null -> State.Available(hosted, have(dir, hosted))
            else -> State.Unknown
        }
    }

    private val _state = MutableStateFlow<State>(State.Unknown)
    val state: StateFlow<State> = _state
    private val busy = AtomicBoolean(false)
    @Volatile private var pauseAsked = false
    /** 用户点过「暂停」：「自动」的后台下载不再自己开，等用户点「继续」 */
    @Volatile var pausedByUser = false; private set

    fun dir(g: Graph) = File(g.app.filesDir, "asr/$ID")

    @Volatile private var http: OkHttpClient? = null // 共用连接池，读超时有限（Graph.http 为 WS 设成了 0）
    private fun httpFor(g: Graph) = http ?: g.http.newBuilder().readTimeout(60, TimeUnit.SECONDS).build().also { http = it }

    /** 握手里这个模型的清单；还没握手或这台 Core 没带（voice_input 关着）是 null。 */
    private fun hosted(g: Graph): Manifest? = g.client.asrModels.value?.firstOrNull { it.id == ID }

    /** 文件名 → 要轮流试的绝对地址：清单里的 urls，相对路径用现在连的入口（大文件优先走 Cloudflare 入口，同 FileTransfer）拼。[known] 收着用过的清单地址（下载中换清单时用）。 */
    private fun source(g: Graph, known: MutableMap<String, List<String>>): (String) -> List<String> {
        val core = g.store.session()?.coreUrl ?: g.store.lastCoreUrl()
        val bases = core?.let { AuthApi.bulkBases(it).map { b -> b.url } }.orEmpty() // M54：大小不传，识别模型按原来的路下
        return { n: String -> resolve(known[n].orEmpty(), bases) }
    }

    /** 本机下好了就直接 Ready（离线也能用）；握手到了且本机没有 / 对不上 → Available。下载中不打断。 */
    suspend fun refresh(g: Graph) = withContext(Dispatchers.IO) {
        if (busy.get()) return@withContext
        _state.value = stateFor(dir(g), hosted(g))
    }

    /** 用户点了「下载」/「重试」，或「自动」时后台开始：在进程级 scope 里下，离开聊天页不打断。先按握手现在的清单下（重试不用上次存的旧清单）。 */
    fun start(g: Graph) {
        val m0 = when (val s = _state.value) { is State.Available -> s.manifest; is State.Failed -> s.manifest; else -> return }
        if (!busy.compareAndSet(false, true)) return
        pauseAsked = false; pausedByUser = false
        val d = dir(g)
        val m = hosted(g) ?: m0
        _state.value = State.Downloading(m, have(d, m))
        g.scope.launch(Dispatchers.IO) {
            try {
                val known = ConcurrentHashMap<String, List<String>>().apply { putAll(m0.urls); putAll(m.urls) }
                val (out, used) = downloadFresh(httpFor(g), source(g, known), d, m, { hosted(g)?.also { known.putAll(it.urls) } }, { pauseAsked }) { _state.value = State.Downloading(m, it) }
                _state.value = when (out) {
                    Outcome.Done -> State.Ready(d, used)
                    Outcome.Paused -> State.Available(used, have(d, used))
                    else -> State.Failed(used, have(d, used), out)
                }
            } finally { busy.set(false) }
        }
    }

    fun pause() { pauseAsked = true; pausedByUser = true }

    /** 设置页「删除」：停掉下载、删整个目录；之后再要用就按握手清单重新下。 */
    fun delete(g: Graph) {
        pauseAsked = true
        g.scope.launch(Dispatchers.IO) {
            while (busy.get()) kotlinx.coroutines.delay(50)
            dir(g).deleteRecursively()
            SherpaDictationEngine.release()
            _state.value = State.Unknown
            refresh(g)
        }
    }
}
