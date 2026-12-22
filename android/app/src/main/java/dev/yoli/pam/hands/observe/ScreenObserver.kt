// 被动观察（C0 数据源 G，契约「手机无障碍服务」§4）：同一个 PamAccessibilityService 推来的前台窗口变化事件，去抖后读最上面的应用窗口节点树，
// 降噪渲染成摘要，经 DataSources.publish("screen") → Core device.data.publish(source=screen)；手机任务运行中暂停。读到的如实报，不替 Core 判断（docs/design/screen-msg.md）：
// 这一屏变了（摘要或树的形状）就发一条，带上最大那个列表的结构事实（ChatScreen：各行在哪边、谁、标题、并排没有、到底没有）和比上次新多出来的几行；
// 节点树里读不到字时静默截图在本机识字补上（ScreenOcr，Android 11+，不调模型、图不出手机）。读一次的耗时按包记下，慢的 App 自动拉长间隔（ScreenPacing，数值来自 Core screen.plan）。
// 服务可能比 App 晚起、被关又重开：ScreenWatcher 每几秒看一眼当前实例，换了就重新挂监听（只用服务的 addEventListener / removeEventListener）。
package dev.yoli.pam.hands.observe

import android.content.Context
import android.graphics.Rect
import android.os.SystemClock
import android.util.Log
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import android.view.inputmethod.InputMethodManager
import dev.yoli.pam.App
import dev.yoli.pam.accessibility.PamAccessibilityService
import dev.yoli.pam.hands.PhoneTaskRunner
import dev.yoli.pam.hands.mika.ScreenReader
import dev.yoli.pam.node.DataSources
import dev.yoli.pam.node.DataWatcher
import dev.yoli.pam.proto.jsonOf
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import java.security.MessageDigest
import kotlin.math.max

object ScreenObserver {
    private const val MAX_DEPTH = 40
    private const val MAX_NODES = 800

    data class Observation(val packageName: String, val app: String?, val activity: String?, val title: String?, val summary: String,
                           val nodes: Int, val redacted: Int, val digest: String, val tree: ObsNode)

    /** 读最上面的应用窗口；黑名单、读不到时为 null。[empty]：一个能显示的节点都没有时也返回（被动读屏要截图识字补）。 */
    fun capture(svc: PamAccessibilityService, activityOf: (String) -> String? = ScreenWatcher::activityOf, empty: Boolean = false): Observation? {
        val win = ScreenReader.contentWindows(svc.windows ?: emptyList())
            .firstOrNull { it.type == AccessibilityWindowInfo.TYPE_APPLICATION && it.root != null } ?: return null
        val root = win.root ?: return null
        val pkg = root.packageName?.toString() ?: return null
        val activity = activityOf(pkg)
        if (ObserveRules.blocked(pkg, activity, svc.packageName)) return null
        val app = runCatching { svc.packageManager.getApplicationLabel(svc.packageManager.getApplicationInfo(pkg, 0)).toString() }.getOrNull()
        var count = 0
        val r = Rect()
        fun conv(n: AccessibilityNodeInfo, depth: Int): ObsNode? {
            if (depth > MAX_DEPTH || ++count > MAX_NODES || !n.isVisibleToUser) return null
            val kids = (0 until n.childCount).mapNotNull { i -> n.getChild(i)?.let { conv(it, depth + 1) } }
            n.getBoundsInScreen(r)
            return ObsNode(
                className = n.className?.toString(), text = n.text?.toString(), desc = n.contentDescription?.toString(), hint = n.hintText?.toString(),
                editable = n.isEditable, clickable = n.isClickable, scrollable = n.isScrollable, checked = n.isChecked, selected = n.isSelected,
                enabled = n.isEnabled, secret = ScreenReader.isSecret(n), children = kids, box = ObsBox(r.left, r.top, r.right, r.bottom),
                canScrollDown = n.isScrollable && n.actionList.any {
                    it.id == AccessibilityNodeInfo.ACTION_SCROLL_FORWARD || it.id == android.R.id.accessibilityActionScrollDown
                },
            )
        }
        val tree = conv(root, 0) ?: return null
        val s = ScreenSummary.render(ScreenSummary.header(app, pkg, win.title?.toString()), listOf(tree))
        if (s.printed == 0 && !empty) return null
        return Observation(pkg, app, activity, win.title?.toString(), s.text, s.nodes, s.redacted, "sha1:" + sha1(s.text), tree)
    }

    private fun sha1(s: String): String =
        MessageDigest.getInstance("SHA-1").digest(s.toByteArray()).joinToString("") { "%02x".format(it) }
}

/** DataSources 的 screen 源：开关打开就挂到无障碍服务上。 */
object ScreenWatcher : DataWatcher {
    override val source = DataSources.Source.Screen
    private const val TAG = "PamScreen"
    private val EVENTS = setOf("TYPE_WINDOW_STATE_CHANGED", "TYPE_WINDOW_CONTENT_CHANGED", "TYPE_VIEW_SCROLLED")
    private const val PLAN_EVERY_MS = 10 * 60_000L
    private const val OCR_MAX_CHARS = 4_000

    private var scope: CoroutineScope? = null
    private var attached: PamAccessibilityService? = null
    private var appCtx: Context? = null
    private var pending: Job? = null
    private var firstChangeAt = 0L
    @Volatile private var plan = ScreenPlan()
    private val pacing = ScreenPacing()
    private val chats = ChatDiff()
    /** 每个包上次读到的（摘要 digest, 树的形状）：都没变就是这一屏没变，不再发 */
    private val last = HashMap<String, Pair<String, Int>>()
    @Volatile private var imes: Set<String> = emptySet()

    /** 每个包最近一次窗口切换到的 Activity 类名（窗口状态变化事件的 className）；输入法弹起不会冲掉底下 App 的那条 */
    private val activities = java.util.concurrent.ConcurrentHashMap<String, String>()
    /** 最近一次切到前台的应用（不算输入法、不算副屏） */
    @Volatile private var foreground: String? = null

    fun activityOf(pkg: String): String? = activities[pkg]

    private val listener: (PamAccessibilityService.RecordedEvent) -> Unit = { ev ->
        val pkg = ev.packageName
        // 输入法、副屏（手机任务的虚拟屏）上的变化不是他在看的那一屏；Familiar 自己在前台时不读（读自己的树要占自己的主线程）
        if (pkg != null && ev.displayId == 0 && pkg !in imes) {
            if (ev.type == "TYPE_WINDOW_STATE_CHANGED") {
                ev.className?.let { activities[pkg] = it }
                foreground = pkg
            }
            val own = attached?.packageName
            if (ev.type in EVENTS && pkg != own && foreground != own) schedule()
        }
    }

    @Synchronized override fun start(ctx: Context) {
        if (scope != null) return
        val s = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        scope = s
        appCtx = ctx.applicationContext
        imes = runCatching {
            (ctx.getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager).enabledInputMethodList.map { it.packageName }.toSet()
        }.getOrDefault(emptySet())
        s.launch {
            var planAt = 0L
            while (isActive) {
                val svc = PamAccessibilityService.get()
                if (svc !== attached) synchronized(this@ScreenWatcher) {
                    attached?.removeEventListener(listener)
                    svc?.addEventListener(listener)
                    attached = svc
                }
                val t = SystemClock.uptimeMillis()
                if (planAt == 0L || t - planAt >= PLAN_EVERY_MS) {
                    planAt = t
                    // 旧 Core 没有 screen.plan、连不上：照用手上的（一开始是默认值）
                    runCatching { App.graph.client.request("screen.plan", JsonObject(emptyMap()), timeoutMs = 10_000, waitConnectedMs = 0) }
                        .getOrNull()?.let { plan = ScreenPlan.of(it) }
                }
                delay(3_000)
            }
        }
    }

    @Synchronized override fun stop(ctx: Context) {
        attached?.removeEventListener(listener)
        attached = null
        scope?.cancel()
        scope = null
    }

    /** 屏幕安静 debounce 就读；一直在变（动图、对方正在输入）从第一次变化起最多等 max_wait；这个 App 读起来慢就等到它的间隔过了 */
    @Synchronized private fun schedule() {
        val s = scope ?: return
        val p = plan
        val t = SystemClock.uptimeMillis()
        if (pending?.isActive != true) firstChangeAt = t
        pending?.cancel()
        val wait = max(p.debounceMs.coerceAtMost(firstChangeAt + p.maxWaitMs - t).coerceAtLeast(0), pacing.waitFor(foreground, p))
        pending = s.launch {
            delay(wait)
            publishNow()
        }
    }

    private suspend fun publishNow() {
        if (PhoneTaskRunner.running) return
        val svc = attached ?: return
        val p = plan
        val t0 = SystemClock.uptimeMillis()
        val o = runCatching { ScreenObserver.capture(svc, empty = true) }.getOrNull() ?: return
        val pkg = o.packageName
        val readMs = SystemClock.uptimeMillis() - t0
        val now = o.digest to ScreenSummary.shape(o.tree)
        val changed = synchronized(last) {
            (last[pkg] != now).also { if (it) { if (last.size > 200) last.clear(); last[pkg] = now } }
        }
        if (!changed) {
            pacing.record(pkg, readMs)
            Log.d(TAG, "read $pkg nodes=${o.nodes} ms=$readMs same")
            return
        }
        // 有密码框的一屏（redacted > 0）不排列表、不截图：摘要里本来就把它打了码
        val safe = o.redacted == 0
        var chat = if (safe) runCatching { ChatScreen.read(o.tree) }.getOrNull() else null
        val win = o.tree.box
        val wantOcr = safe && p.ocr && win != null && (chat?.textless == true || ScreenSummary.textChars(o.tree) < p.ocrTextBelow)
        var ocr: String? = null
        var ocrMs: Long? = null
        if (wantOcr) {
            val t1 = SystemClock.uptimeMillis()
            val ctx = appCtx
            val lines = if (ctx == null) null else runCatching { ScreenOcr.read(ctx, svc, chat?.listBox ?: win!!, pkg) }.getOrNull()
            ocrMs = SystemClock.uptimeMillis() - t1
            if (lines != null) {
                ocr = lines.joinToString("\n") { it.first }.take(OCR_MAX_CHARS)
                if (chat != null) chat = ChatScreen.fromOcr(chat, lines, win!!)
            }
        }
        pacing.record(pkg, readMs + (ocrMs ?: 0))
        val view = chat
        val fresh = view?.let { chats.fresh(pkg + "\u0000" + it.title, it) }.orEmpty()
        Log.d(TAG, "read $pkg nodes=${o.nodes} ms=$readMs ocr=${ocrMs ?: "-"} rows=${view?.rows?.size ?: "-"} new=${fresh.size} avg=${pacing.averageMs(pkg)}")
        DataSources.publish(source.id, listOf(jsonOf(
            "ts_ms" to System.currentTimeMillis(), "package" to pkg, "app" to o.app, "activity" to o.activity, "title" to o.title,
            "summary" to o.summary, "nodes" to o.nodes, "redacted" to o.redacted, "digest" to o.digest, "read_ms" to readMs,
            "ocr_ms" to ocrMs, "ocr" to ocr, "list" to view?.let { listFacts(it, fresh, ocr != null) },
        )))
    }

    /** 列表的结构事实和这次新多出来的几行（带它们前面几行当上文）；算不算消息、是谁说的交给 Core。 */
    private fun listFacts(v: ChatView, fresh: List<Int>, fromOcr: Boolean): JsonObject {
        fun row(r: ChatRow) = jsonOf("side" to r.side.name.lowercase(), "sender" to r.sender, "text" to r.text, "media" to r.media)
        val first = fresh.firstOrNull()
        return jsonOf(
            "title" to v.title, "group" to v.group, "both_sides" to v.bothSides, "side_by_side" to v.sideBySide, "at_bottom" to v.atBottom,
            "from" to if (fromOcr) "ocr" else "tree", "rows" to v.rows.size,
            "added" to JsonArray(fresh.map { row(v.rows[it]) }),
            "before" to JsonArray(if (first == null) emptyList() else v.rows.subList((first - 4).coerceAtLeast(0), first).map(::row)),
        )
    }
}
