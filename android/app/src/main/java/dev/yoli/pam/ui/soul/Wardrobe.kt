// mili 的当日穿搭，头像和衣橱在同一 Activity 内共享。
// Compose 调用 rememberWardrobe()，点选时调用 wear(造型目录名)。
// 使用 wardrobe.get / wardrobe.wear / wardrobe.updated 和当前账号的 ViewCache。
package dev.yoli.pam.ui.soul

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import androidx.compose.runtime.Composable
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ProcessLifecycleOwner
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import dev.yoli.pam.Graph
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.RpcException
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.str
import dev.yoli.pam.ui.LocalGraph
import java.time.LocalDate
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.longOrNull

val MILI_OUTFITS = listOf(
    "00-white", "01-bare", "02-dots", "03-sprinkles", "04-gingham", "05-stars", "06-plaid",
    "07-crayon", "08-monochrome", "09-stickers", "10-leopard", "11-christmas", "12-new-year",
)

data class WardrobeState(
    val outfit: String, val mood: String, val manual: Boolean, val wear: (String) -> Unit,
    val localOnly: Boolean = false, val failed: Boolean = false, val online: Boolean = true,
)

internal data class DailyWear(val outfit: String, val mood: String, val manual: Boolean = false, val rev: Long = 0) {
    fun json(day: LocalDate) = jsonOf("date" to day.toString(), "outfit" to outfit, "mood" to mood, "manual" to manual, "rev" to rev)

    companion object {
        // 未连上且没有当天缓存时，沿用 Core 在没有实时情绪时的每日轮换。
        private val rotation = listOf(
            DailyWear("02-dots", "happy"), DailyWear("04-gingham", "thinking"), DailyWear("03-sprinkles", "playful"),
            DailyWear("05-stars", "proud"), DailyWear("00-white", "sleepy"), DailyWear("07-crayon", "excited"),
            DailyWear("06-plaid", "listening"), DailyWear("09-stickers", "surprised"), DailyWear("08-monochrome", "working"),
            DailyWear("10-leopard", "playful"),
        )

        fun daily(day: LocalDate) = when {
            day.monthValue == 12 && day.dayOfMonth in 24..25 -> DailyWear("11-christmas", "excited")
            day.dayOfYear == 1 -> DailyWear("12-new-year", "excited")
            else -> rotation[Math.floorMod(day.toEpochDay(), rotation.size.toLong()).toInt()]
        }

        fun parse(day: LocalDate, data: JsonObject, cached: Boolean = false): DailyWear? {
            if (data.str("date") != day.toString()) return null
            val outfit = data.str("outfit")?.takeIf { it in MILI_OUTFITS } ?: return null
            val mood = data.str("mood")?.takeIf { it in MOODS } ?: return null
            val manual = (data["manual"] as? JsonPrimitive)?.takeUnless { it.isString }?.booleanOrNull ?: return null
            val rev = (data["rev"] as? JsonPrimitive)?.takeUnless { it.isString }?.longOrNull ?: return null
            if (rev < 1 && !(cached && manual && rev == 0L)) return null
            return DailyWear(outfit, mood, manual, rev)
        }

        fun restore(day: LocalDate, raw: String?): DailyWear {
            val data = raw?.let { runCatching { Json.parseToJsonElement(it) as? JsonObject }.getOrNull() }
            return data?.let { parse(day, it, cached = true) } ?: daily(day)
        }
    }
}

/** 一天、一次连接共享一个实例。在主线程上串行写入，只预览最后一次点选；回执和推送都按当天的 rev 合并。 */
internal class WardrobeDay(
    private val day: LocalDate, cached: String?, private val scope: CoroutineScope,
    private val current: () -> Boolean,
    private val request: suspend (String, JsonObject) -> JsonObject,
    private val save: (String) -> Unit, private val publish: (WardrobeState) -> Unit,
    private val online: Boolean = true,
) {
    private var confirmed = DailyWear.restore(day, cached)
    // 缓存只作首帧。换库或重置后 rev 可能重新从 1 起算，只比较当前连接里收到的版本。
    private var serverRev = 0L
    private var localOnly = false
    private var pending: String? = null

    fun show(failed: Boolean = false) {
        publish(WardrobeState(pending ?: confirmed.outfit, confirmed.mood, pending != null || confirmed.manual, ::wear, localOnly, failed, online))
    }

    private fun valid() = scope.isActive && current()

    private fun commit(next: DailyWear) {
        confirmed = next
        save(next.json(day).toString())
        show()
    }

    fun receive(data: JsonObject): Boolean {
        if (!valid()) return false
        val value = DailyWear.parse(day, data) ?: return false
        if (value.rev > serverRev) {
            serverRev = value.rev
            localOnly = false
            commit(value)
        }
        return true
    }

    private suspend fun sync(method: String, params: JsonObject): Boolean {
        try {
            return receive(request(method, params))
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (e is RpcException && (e.code == "unknown_method" || e.code == "method_not_found") && valid()) {
                localOnly = true
                show()
            }
            return false
        }
    }

    suspend fun refresh() { sync("wardrobe.get", jsonOf("date" to day.toString())) }

    private fun wear(outfit: String) {
        if (!online || !valid() || outfit !in MILI_OUTFITS || pending == outfit) return
        if (pending == null && (localOnly || serverRev > 0) && confirmed.manual && confirmed.outfit == outfit) { show(); return }
        val writing = pending != null
        pending = outfit
        show()
        if (writing) return
        scope.launch {
            while (valid()) {
                val next = pending ?: break
                val accepted = !localOnly && sync("wardrobe.wear", jsonOf("date" to day.toString(), "outfit" to next))
                if (!valid()) return@launch
                if (localOnly) commit(DailyWear(next, confirmed.mood, manual = true))
                if (next == pending) {
                    pending = null
                    show(failed = !accepted && !localOnly && !(confirmed.manual && confirmed.outfit == next))
                }
            }
        }
    }
}

private const val CACHE = "mili.wardrobe"

private class WardrobeViewModel(g: Graph) : ViewModel() {
    private val initial = DailyWear.restore(LocalDate.now(), g.viewCache.get(CACHE))
    val state = MutableStateFlow(WardrobeState(initial.outfit, initial.mood, initial.manual, {}, online = false))

    init {
        viewModelScope.launch {
            ProcessLifecycleOwner.get().lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
                val client = g.client
                combine(localDays(g.app), client.state, client.generationFlow, g.relogins) { day, status, gen, account ->
                    Triple(day, if (status is ConnState.Connected) gen else 0L, account)
                }.distinctUntilChanged().collectLatest { (day, generation, account) ->
                    coroutineScope {
                        val wardrobe = WardrobeDay(day, g.viewCache.get(CACHE), this,
                            online = generation != 0L,
                            current = { day == LocalDate.now() && generation == client.connectionGeneration && account == g.relogins.value },
                            request = { method, params -> client.request(method, params, timeoutMs = 8_000, waitConnectedMs = 0) },
                            save = { g.viewCache.put(CACHE, it) }, publish = { state.value = it },
                        )
                        wardrobe.show()
                        if (generation == 0L) awaitCancellation()
                        launch { wardrobe.refresh() }
                        client.events.collect { ev ->
                            if (ev.event == "wardrobe.updated" && (ev.seq ?: Long.MAX_VALUE) > client.helloSeq) wardrobe.receive(ev.payload)
                        }
                    }
                }
            }
        }
    }

    // 每次回前台立即按本地日期重取。持续停留时由系统午夜广播触发，手动校时和旅行换时区也会重算。
    private fun localDays(ctx: Context) = callbackFlow {
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context?, intent: Intent?) { trySend(LocalDate.now()) }
        }
        val filter = IntentFilter(Intent.ACTION_DATE_CHANGED).apply {
            addAction(Intent.ACTION_TIME_CHANGED)
            addAction(Intent.ACTION_TIMEZONE_CHANGED)
        }
        ContextCompat.registerReceiver(ctx, receiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
        trySend(LocalDate.now())
        awaitClose { ctx.unregisterReceiver(receiver) }
    }
}

@Composable
fun rememberWardrobe(): WardrobeState {
    val graph = LocalGraph.current
    val vm = viewModel<WardrobeViewModel> { WardrobeViewModel(graph) }
    return vm.state.collectAsStateWithLifecycle().value
}
