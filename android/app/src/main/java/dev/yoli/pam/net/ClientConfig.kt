// 客户端下发配置（docs/design/hotcfg.md §2、proto/CONTRACT.md hello_ok.client_config / config.updated；同 web lib/clientConfig.ts）：
// Core 在 policies/client.toml 写了的链接、阈值、文案，每次 hello_ok 整份替换、config.updated 推来也整份替换，存本机（没连上时也用上次的）；
// 缺的键一律用调用方给的本地默认值。旧 Core 的 hello_ok 没这个字段：清掉缓存，全用本地默认值，行为和以前一样。
package dev.yoli.pam.net

import android.content.Context
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.ui.PlainKv
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.doubleOrNull

object ClientConfig {
    const val KEY = "client_config"
    private val EMPTY = JsonObject(emptyMap())
    private val _values = MutableStateFlow(EMPTY)
    /** 整份 values（{links, route, text: {zh, en}}）；Compose 里 collectAsState 它，下发的改了跟着重画 */
    val values: StateFlow<JsonObject> = _values
    private var kv: PlainKv? = null

    fun load(c: Context) = loadFrom(PlainKv.of(c))

    fun loadFrom(store: PlainKv) {
        kv = store
        val raw = runCatching { store.get(KEY) }.getOrNull() ?: return
        runCatching { FrameCodec.json.parseToJsonElement(raw) as? JsonObject }.getOrNull()?.let { _values.value = it }
    }

    /** hello_ok.client_config / config.updated 的 payload（{values, rev}）；null 或坏数据 = 旧 Core，回到本地默认 */
    fun onSnapshot(snap: JsonObject?) {
        val v = snap?.get("values") as? JsonObject ?: EMPTY
        _values.value = v
        runCatching { kv?.put(KEY, v.toString()) }
    }

    private fun section(name: String): JsonObject? = _values.value[name] as? JsonObject

    /** 文案：Core 下发了这一端语言的这条就用它，否则用本地的（调用方传 tr(...) 的结果） */
    fun text(id: String, english: Boolean, local: String): String {
        val m = (section("text")?.get(if (english) "en" else "zh") as? JsonObject) ?: return local
        return (m[id] as? JsonPrimitive)?.takeIf { it.isString && it.content.isNotBlank() }?.content ?: local
    }

    /** 链接：只认 http(s)，其余用本地的 */
    fun link(id: String, local: String): String =
        (section("links")?.get(id) as? JsonPrimitive)?.takeIf { it.isString }?.content?.takeIf { it.startsWith("https://") || it.startsWith("http://") } ?: local

    /** 数值阈值：正数才用 */
    fun num(id: String, local: Double): Double =
        (section("route")?.get(id) as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull?.takeIf { it > 0 && it.isFinite() } ?: local

    /** media 段（产物预取，docs/design/media-fetch.md）的数值：正数才用，缺 / 不对用 local */
    fun mediaNum(id: String, local: Double): Double =
        (section("media")?.get(id) as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull?.takeIf { it > 0 && it.isFinite() } ?: local

    /** media 段的开关：Core 写了 true 才是 true，其余（缺、false、不是布尔）都是 false */
    fun mediaFlag(id: String): Boolean = (section("media")?.get(id) as? JsonPrimitive)?.takeIf { !it.isString }?.content == "true"

    /** 隧道排除名单（tunnel.deny，Core 下发）：路径以名单里任一项开头就不走隧道。没下发名单（旧 Core、坏数据）一律当「不走隧道」，端上不留兜底名单 */
    fun tunnelDenied(path: String): Boolean {
        val deny = (section("tunnel")?.get("deny") as? kotlinx.serialization.json.JsonArray)
            ?.mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content?.takeIf { s -> s.isNotEmpty() } }
        return deny.isNullOrEmpty() || deny.any { path.startsWith(it) }
    }

    /** 无限制模式（edition.unrestricted，Core 下发、本机缓存）：Core 明确给了 true 才算开；没连过、旧 Core、坏数据一律按关（正式版行为） */
    fun unrestricted(): Boolean = unrestrictedOrNull() == true

    /** 无限制模式开关 Core 明确给的值；没连过、旧 Core、坏数据（没有这一段、不是布尔）为 null。「不知道」和「关着」在这里分得开：
     *  监听开关变化的（hands/shell/UnrestrictedGrant.kt）只认明确给的值，不把一次读不到当成「关了」 */
    fun unrestrictedOrNull(): Boolean? = when ((section("edition")?.get("unrestricted") as? JsonPrimitive)?.takeIf { !it.isString }?.content) {
        "true" -> true
        "false" -> false
        else -> null
    }

    /** edition.updated（edition.set 之后 Core 只发这一个，不发 config.updated）：把新值并进缓存的 edition 段，
     *  SystemGrantPolicy 和监听开关的 UnrestrictedGrant 不用等下次 hello_ok 就看得到；下次 hello_ok 照旧整份替换 */
    fun onEdition(unrestricted: Boolean) {
        val edition = JsonObject((section("edition") ?: EMPTY) + ("unrestricted" to JsonPrimitive(unrestricted)))
        val v = JsonObject(_values.value + ("edition" to edition))
        _values.value = v
        runCatching { kv?.put(KEY, v.toString()) }
    }

    /** 测试用：清空 */
    fun resetForTest(store: PlainKv?) { kv = store; _values.value = EMPTY }
}
