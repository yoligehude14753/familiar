// 手机本地浏览器（照 Muse localbrowser.*，muse-android 逆向 §5 浏览器一行；dev-contract-v1 §4 browser.open|status|close|act）：手机当执行端，Core 发动作，WebView 在手机上做。
// 用法：NodeExecutor.modules 里的 LocalBrowserCommands()；browser.open 在 App 前台时拉起 BrowserActivity 显示同一个 WebView（LocalBrowser 单例持有，Activity 重建时复用），
// browser.act 按 op 执行（observe 给可交互元素注入 data-pam-ref 并回 ref/role/name/bbox，click/fill/select/hover 用 ref 或 selector），browser.close 关页面并销毁 WebView。
package dev.yoli.pam.node

import android.annotation.SuppressLint
import android.content.Intent
import android.content.MutableContextWrapper
import android.graphics.Bitmap
import android.graphics.Canvas
import android.util.Base64
import android.view.KeyEvent
import android.view.ViewGroup
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import dev.yoli.pam.R
import dev.yoli.pam.net.RpcException
import android.os.SystemClock
import dev.yoli.pam.proto.dbl
import dev.yoli.pam.proto.jsonOf
import dev.yoli.pam.proto.long
import dev.yoli.pam.proto.str
import dev.yoli.pam.proto.bool
import dev.yoli.pam.tr
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import java.io.ByteArrayOutputStream
import java.lang.ref.WeakReference
import kotlin.coroutines.resume

class LocalBrowserCommands : CommandModule {
    override val specs = listOf(
        CommandSpec(
            "browser.open",
            "在用户手机上打开 Familiar 自带的浏览器页（WebView，用手机自己的网络和 IP；不带手机系统浏览器里的登录状态和 Cookie，要登录的网站需用户在这个页面里自己登录）。" +
                "参数 url 要打开的网址（只支持 http / https，不带协议时按 https 补；不填就只打开 / 显示浏览器页）；new_session=true 时先关掉旧的页面重新开（清掉前进后退历史，Cookie 保留）。" +
                "只能在 Familiar 在手机前台时打开：在后台会回 foreground_required 并给用户发通知，这时请用户打开 Familiar 后再试，或改用云浏览器，不要反复重试。" +
                "结果：session、tab（S2）、opened、session_id（旧字段）、url、title、loading、can_go_back、last_error；只有 default profile，一个 session/tab，额外窗口返回 unsupported 且不改变现有页面。" +
                "打开后用 browser.act 操作页面，用完调 browser.close。",
            optional = mapOf(
                "url" to str("要打开的网址（http / https）；省略为 about:blank"),
                "session" to str("S2 会话 ID；同 session 再 open 为开新 tab，仅在现有 tab 已关闭时支持，否则 unsupported"),
                "profile" to str("仅支持 default；其他 profile 返回 unsupported"),
                "new_session" to bool("true = 关掉旧页面重新开一个（默认 false，复用已开的页面）"),
            ),
            hitl = NodePolicy.Group.Browser,
        ),
        CommandSpec(
            "browser.status",
            "看手机浏览器现在的状态，不改动任何东西。结果：open 有没有开着的页面、visible 浏览器页是不是正显示在手机屏幕上、foreground Familiar 是否在前台、" +
                "session_id、url、title、loading、can_go_back、can_go_forward、last_error。另回 sessions 数组（session、profile、active_tab、tabs）；可用 session 筛选。",
            optional = mapOf("session" to str("只返回此 session")),
        ),
        CommandSpec(
            "browser.close",
            "关掉手机浏览器页并销毁页面（Cookie 保留）。给 session 关会话，给 tab 仅关闭该标签，保留空会话供 Core 重新 open；显式 ID 不符回 unknown_tab。结果 closed 为已关 tab ID 数组，另回 was_open。旧调用可省 ID。",
            optional = mapOf("session" to str("会话 ID"), "tab" to str("只关闭此 tab")),
            hitl = NodePolicy.Group.Browser,
        ),
        CommandSpec(
            "browser.act",
            "单 WebView 浏览器动作，S2 参数 session/tab/op；成功回 ok/url/title/tab，拒绝回 ok=false/reason/detail。" +
                "navigate{url}、history{direction=back/forward}、reload、info；observe{mode=auto,query?,limit?} 回 content 树文本（控件 [ref=eN]）及旧 elements/bbox；" +
                "observe{mode=element,ref,fields?} 回 element 字典。ref 在下一次 auto observe 或导航后失效。" +
                "click{ref|look,button=left,count=1|2}、hover{ref|look}、fill{ref|look,text,mode=replace|append}、select{ref,value}；旧 selector/value 仍支持。" +
                "press{ref?,key,modifiers?} 支持命名按键及无 modifiers 的单字符；scroll{ref?|look?,direction=up|down|left|right,pages=1}，旧 dx/dy/to 保留。" +
                "read{mode=text,query?,max_chars?,offset?} 回 text；capture 回 image_b64（也保留 image_base64）、width/height/css_per_pixel。" +
                "click_at{x,y} 带 session 时用最近 capture 像素坐标，旧无 session 调用保持 CSS 坐标。" +
                "wait{ref?|text?,condition=visible|hidden,timeout_ms≤60000}；无目标时干等；旧 selector/ms≤10000 保留。" +
                "只支持 default profile、一个 session 一个 tab，不支持额外标签/窗口、中右键及上传下载。填密码/付款/提交前先问用户；验证码交用户处理。",
            required = mapOf("op" to str("动作：navigate、click、click_at、fill、select、press、scroll、hover、read、observe、capture、wait、history、reload、info")),
            optional = mapOf(
                "session" to str("会话 ID；省略兼容旧调用"),
                "tab" to str("标签 ID；省略为当前标签"),
                "look" to str("目标可见文字，引号内文字优先；ref 失效时回退 look"),
                "text" to str("fill 的文本；wait 等待的可见文本"),
                "mode" to str("fill: replace/append；observe: auto/element；read: text"),
                "query" to str("observe/read 的文字过滤"),
                "fields" to arr("observe element 要返回的字段"),
                "button" to str("click 仅支持 left，其他 unsupported"),
                "count" to int("click 次数 1/2"),
                "pages" to num("scroll 屏数，默认 1"),
                "condition" to str("wait: visible/hidden"),
                "timeout_ms" to int("wait 上限 60000ms"),
                "url" to str("navigate 的网址（http / https）"),
                "ref" to str("observe 返回的元素 ref，如 e12"),
                "selector" to str("CSS 选择器（没有 ref 时用）"),
                "value" to str("fill 要填的文字 / select 要选的选项"),
                "x" to num("click_at 的横坐标（网页 CSS 像素，相对视口左上角）"),
                "y" to num("click_at 的纵坐标（网页 CSS 像素，相对视口左上角）"),
                "key" to str("press 的按键名或单字符"),
                "modifiers" to arr("press 的 Shift/Control/Alt/Meta；单字符组合暂不支持"),
                "dx" to num("scroll 横向像素"),
                "dy" to num("scroll 纵向像素（正数向下）"),
                "to" to str("scroll 到 top / bottom"),
                "max_chars" to int("read 最多读多少字（默认 20000）"),
                "offset" to int("read 从第几个字开始（接着读时填 next_offset）"),
                "limit" to int("observe 最多列多少个元素（默认 100）"),
                "ms" to int("wait 等多少毫秒（≤ 10000）"),
                "direction" to str("history 的方向：back / forward"),
            ),
            hitl = NodePolicy.Group.Browser,
        ),
    )

    override suspend fun run(command: String, p: JsonObject, x: NodeCtx): JsonObject = when (command) {
        "browser.status" -> LocalBrowser.lock.withLock { LocalBrowser.status(x.isForeground(), p.str("session")) }
        "browser.open" -> LocalBrowser.lock.withLock { open(p, x) }
        "browser.close" -> LocalBrowser.lock.withLock {
            withContext(Dispatchers.Main) {
                LocalBrowser.validate(p)
                val closed = listOfNotNull(LocalBrowser.tabId)
                val wasOpen = LocalBrowser.web != null
                LocalBrowser.destroy(keepSession = !p.str("tab").isNullOrBlank())
                jsonOf("closed" to closed, "was_open" to wasOpen)
            }
        }
        "browser.act" -> LocalBrowser.lock.withLock {
            try {
                withContext(Dispatchers.Main) { LocalBrowser.validate(p, requireTab = true) }
                val result = act(p, x)
                if (LocalBrowser.popupBlocked) fail("unsupported", "单 WebView 不支持新标签 / 窗口，已阻止新窗口")
                withContext(Dispatchers.Main) { LocalBrowser.info() }.merge(jsonOf("ok" to true)).merge(result)
            } catch (e: RpcException) {
                // 协议拒绝放在 result 内；WebView 不可用等运行失败仍交给 invoke 的外层 error。
                if (e.code in setOf("unavailable", "not_open")) throw e
                jsonOf("ok" to false, "reason" to when (e.code) {
                    "ref_not_found", "not_found" -> "not_visible"
                    "script_timeout", "script_error" -> "page_unresponsive"
                    "invalid_params", "not_editable", "not_select", "no_history" -> "unsupported"
                    "option_not_found" -> "not_visible"
                    else -> e.code
                }, "detail" to e.raw)
            }
        }
        else -> invalid("不支持的命令：$command")
    }

    /** 加载等待上限：不超过 15 s，也不超过本次 invoke 剩余预算（留 3 s 回结果） */
    private suspend fun loadBudget(x: NodeCtx) = minOf(15_000L, x.remainingMs() - 3_000L).coerceAtLeast(500L)

    private suspend fun open(p: JsonObject, x: NodeCtx): JsonObject {
        // S2 的 open(session) 是新标签，不是 navigate；先拒绝，不能覆盖已有页。
        withContext(Dispatchers.Main) {
            if ((p.str("profile") ?: "default") != "default") fail("unsupported", "手机仅支持 default profile，不支持隔离档案")
            if (!p.str("session").isNullOrBlank()) {
                LocalBrowser.validate(p)
                if (LocalBrowser.web != null) fail("unsupported", "手机仅支持一个 tab；打开第二标签不会改变当前页面")
            } else if (p.str("profile") != null && LocalBrowser.web != null) {
                fail("unsupported", "手机仅支持一个 session / tab；请先关闭现有会话")
            }
        }
        if (!x.isForeground()) {
            if (x.notifier.canAsk()) x.notifier.nodeNotify(tr(R.string.nd_browser_bg_title), tr(R.string.nd_browser_bg_body), cls = "blocked")
            fail("foreground_required", "手机浏览器要 App 在前台；请用户打开 Familiar 后再试，或改用云浏览器")
        }
        val url = p.str("url")?.takeIf { it.isNotBlank() }?.let { if (it == "about:blank") it else checkUrl(it) }
        val fresh = withContext(Dispatchers.Main) {
            if (p.bool("new_session") == true) LocalBrowser.destroy()
            val had = LocalBrowser.web != null
            LocalBrowser.ensure(x.ctx) ?: fail("unavailable", "这台手机的系统 WebView 不可用（没装或被停用），请改用云浏览器")
            if (url != null) LocalBrowser.load(url) else if (!had) LocalBrowser.load("about:blank")
            !had
        }
        if (!LocalBrowser.visible.value) {
            x.ctx.startActivity(Intent(x.ctx, BrowserActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT))
            if (withTimeoutOrNull(5_000) { LocalBrowser.visible.first { it } } == null)
                fail("unavailable", "浏览器页没能显示出来（可能用户刚切走了 Familiar），请用户打开 Familiar 后再试")
        }
        if (url != null) LocalBrowser.awaitLoad(loadBudget(x))
        return withContext(Dispatchers.Main) { LocalBrowser.info() }.merge(jsonOf("opened" to true, "new_session" to fresh))
    }

    private suspend fun act(p: JsonObject, x: NodeCtx): JsonObject {
        val op = p.str("op")?.trim()?.takeIf { it.isNotEmpty() } ?: invalid("缺少 op")
        val w = withContext(Dispatchers.Main) { LocalBrowser.web } ?: fail("not_open", "手机浏览器没有开着的页面，先调 browser.open")
        if (p.str("tab") != null && !LocalBrowser.visible.value) {
            if (!x.isForeground()) fail("not_visible", "请用户先打开 Familiar，才能显示此 tab")
            x.ctx.startActivity(Intent(x.ctx, BrowserActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT))
            if (withTimeoutOrNull(5_000) { LocalBrowser.visible.first { it } } == null) fail("not_visible", "浏览器页未能显示")
        }
        LocalBrowser.popupBlocked = false
        return when (op) {
            "info" -> withContext(Dispatchers.Main) { LocalBrowser.info() }
            "navigate" -> {
                val requested = p.str("url")?.takeIf { it.isNotBlank() } ?: fail("bad_url", "navigate 要给 url")
                if (p.str("session") != null && !Regex("^https?://", RegexOption.IGNORE_CASE).containsMatchIn(requested)) fail("bad_url", "navigate 只接受 http(s) URL")
                val url = checkUrl(requested)
                withContext(Dispatchers.Main) { LocalBrowser.load(url) }
                afterLoad(x, LocalBrowser.awaitLoad(loadBudget(x)))
            }
            "reload" -> {
                withContext(Dispatchers.Main) { LocalBrowser.loading.value = true; LocalBrowser.lastError = null; w.reload() }
                afterLoad(x, LocalBrowser.awaitLoad(loadBudget(x)))
            }
            "history" -> {
                val back = when (p.str("direction")) { "back" -> true; "forward" -> false; else -> invalid("history 的 direction 只能是 back / forward") }
                withContext(Dispatchers.Main) {
                    if (back && !w.canGoBack()) fail("no_history", "已经是第一页，没有可以后退的页面")
                    if (!back && !w.canGoForward()) fail("no_history", "没有可以前进的页面")
                    LocalBrowser.loading.value = true
                    if (back) w.goBack() else w.goForward()
                }
                afterLoad(x, LocalBrowser.awaitLoad(loadBudget(x)))
            }
            "observe" -> js(w, "observe", p)
            "read" -> js(w, "read", p)
            "click", "hover" -> {
                target(p)
                if (op == "click" && ((p.str("button") ?: "left") != "left" || (p.long("count") ?: 1L) !in 1L..2L))
                    fail("unsupported", "仅支持 left click，count 为 1 或 2")
                settle(x, js(w, op, p))
            }
            "click_at" -> {
                var px = p.dbl("x") ?: invalid("click_at 要给 x"); var py = p.dbl("y") ?: invalid("click_at 要给 y")
                if (!px.isFinite() || !py.isFinite() || px < 0 || py < 0) invalid("x、y 必须是非负有限数")
                // S2 坐标对应最近一次 capture 的像素；无 session 的旧调用仍用 CSS 像素。
                if (p.str("session") != null) {
                    val cw = LocalBrowser.captureWidth
                    val ch = LocalBrowser.captureHeight
                    if (cw <= 0 || ch <= 0) fail("needs_reference", "click_at 前先 capture 获取截图")
                    if (px >= cw || py >= ch) fail("not_visible", "坐标超出截图区域")
                    px *= LocalBrowser.captureCssX
                    py *= LocalBrowser.captureCssY
                }
                settle(x, js(w, "click_at", jsonOf("x" to px, "y" to py)))
            }
            "fill", "select" -> {
                target(p)
                val v = (if (op == "fill") p.str("text") else null) ?: p.str("value") ?: invalid("$op 要给 text / value")
                if (op == "fill" && (p.str("mode") ?: "replace") !in setOf("replace", "append")) fail("unsupported", "fill mode 只能是 replace / append")
                js(w, op, p.merge(jsonOf("value" to v)))
            }
            "scroll" -> js(w, "scroll", p)
            "press" -> {
                if (!p.str("ref").isNullOrBlank()) js(w, "focus", p)
                settle(x, press(w, p))
            }
            "wait" -> waitFor(w, p, x)
            "capture" -> capture(w)
            else -> invalid("不支持的 op：$op。可用：navigate、click、click_at、fill、select、press、scroll、hover、read、observe、capture、wait、history、reload、info")
        }
    }

    private fun target(p: JsonObject) {
        if (listOf("ref", "selector", "look").all { p.str(it).isNullOrBlank() }) fail("needs_reference", "要给 ref、look 或旧参数 selector")
    }

    /** 页面加载完（或超时）后回当前页信息；超时不算失败，告诉模型可以接着 wait */
    private suspend fun afterLoad(x: NodeCtx, done: Boolean): JsonObject {
        val info = withContext(Dispatchers.Main) { LocalBrowser.info() }
        return if (done) info else info.merge(jsonOf("message" to "页面还没加载完，可以 browser.act wait 再等，或直接 observe / read 看已加载的部分"))
    }

    /** 点击 / 按键可能触发跳转：等 300 ms 看有没有开始加载，开始了就等加载完，再附上当前 url / title */
    private suspend fun settle(x: NodeCtx, r: JsonObject): JsonObject {
        delay(300)
        if (LocalBrowser.loading.value) LocalBrowser.awaitLoad(loadBudget(x))
        val info = withContext(Dispatchers.Main) { LocalBrowser.info() }
        return r.merge(jsonOf("url" to info.str("url"), "title" to info.str("title"), "loading" to LocalBrowser.loading.value))
    }

    private suspend fun press(w: WebView, p: JsonObject): JsonObject {
        val key = p.str("key") ?: invalid("press 要给 key")
        val mods = p.arr("modifiers").mapNotNull { (it as? JsonPrimitive)?.contentOrNull }
        val masks = mapOf("Shift" to KeyEvent.META_SHIFT_ON, "Control" to KeyEvent.META_CTRL_ON, "Alt" to KeyEvent.META_ALT_ON, "Meta" to KeyEvent.META_META_ON)
        if (mods.any { it !in masks }) fail("unsupported", "未知 modifiers")
        if (key.lowercase() in setOf("c", "v", "x") && mods.any { it == "Control" || it == "Meta" }) fail("unsupported", "不支持剪贴板组合键")
        val meta = mods.fold(0) { acc, mod -> acc or masks.getValue(mod) }
        val code = KEYS[key]
        if (code == null && (key.length != 1 || mods.isNotEmpty())) fail("unsupported", "单字符输入不支持 modifiers；命名按键可使用 modifiers")
        withContext(Dispatchers.Main) {
            if (!w.hasFocus()) w.requestFocus()
            if (code == null) w.dispatchKeyEvent(KeyEvent(SystemClock.uptimeMillis(), key, 0, 0))
            else {
                val now = SystemClock.uptimeMillis()
                w.dispatchKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_DOWN, code, 0, meta))
                w.dispatchKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_UP, code, 0, meta))
            }
        }
        return jsonOf("pressed" to key)
    }

    private suspend fun waitFor(w: WebView, p: JsonObject, x: NodeCtx): JsonObject {
        val targeted = listOf("ref", "text", "selector").any { !p.str(it).isNullOrBlank() }
        val condition = p.str("condition") ?: "visible"
        if (condition !in setOf("visible", "hidden")) fail("unsupported", "wait condition 只能是 visible / hidden")
        val ms = p.long("timeout_ms") ?: p.long("ms") ?: if (targeted) 10_000L else 1_000L
        val max = if (p.long("timeout_ms") != null) 60_000L else 10_000L
        if (ms !in 0L..max) invalid("等待时间要在 0–$max ms 之间")
        val limit = minOf(ms, x.remainingMs() - 3_000L).coerceAtLeast(0L)
        val start = SystemClock.elapsedRealtime()
        if (!targeted) {
            delay(limit)
            if (limit < ms) fail("page_unresponsive", "本次命令剩余时间不足以完成等待")
            return jsonOf("waited_ms" to (SystemClock.elapsedRealtime() - start))
        }
        while (true) {
            val found = js(w, "exists", p).bool("exists") == true
            if (found == (condition == "visible")) return jsonOf("found" to found, "waited_ms" to (SystemClock.elapsedRealtime() - start))
            if (SystemClock.elapsedRealtime() - start >= limit) {
                // 旧 selector/ms 保留 found=false；S2 返回明确的动作拒绝。
                if (p.str("session") == null && p.long("timeout_ms") == null && p.str("condition") == null) return jsonOf("found" to false, "waited_ms" to (SystemClock.elapsedRealtime() - start))
                fail(if (condition == "visible") "not_visible" else "page_busy", "等待 $condition 超时（${limit}ms）")
            }
            delay(minOf(250L, (limit - (SystemClock.elapsedRealtime() - start)).coerceAtLeast(1L)))
        }
    }

    private suspend fun capture(w: WebView): JsonObject {
        val vp = js(w, "viewport", JsonObject(emptyMap()))
        val bmp = withContext(Dispatchers.Main) {
            if (!LocalBrowser.visible.value || w.width <= 0 || w.height <= 0)
                fail("not_visible", "浏览器页现在没显示在手机屏幕上，截不了图；可以先 browser.open 把它调出来，或改用 read / observe")
            val scale = minOf(1f, CAPTURE_MAX_W.toFloat() / w.width)
            Bitmap.createBitmap((w.width * scale).toInt().coerceAtLeast(1), (w.height * scale).toInt().coerceAtLeast(1), Bitmap.Config.ARGB_8888).also { b ->
                val c = Canvas(b)
                c.scale(scale, scale)
                c.translate(-w.scrollX.toFloat(), -w.scrollY.toFloat()) // View.draw 画在滚动后的坐标系里，同 core-ktx drawToBitmap
                w.draw(c)
            }
        }
        val b64 = withContext(Dispatchers.Default) {
            val out = ByteArrayOutputStream()
            bmp.compress(Bitmap.CompressFormat.JPEG, 70, out)
            Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP)
        }
        val bw = bmp.width; val bh = bmp.height
        bmp.recycle()
        val cssW = vp.dbl("width") ?: 0.0
        val cssH = vp.dbl("height") ?: 0.0
        LocalBrowser.captureWidth = bw; LocalBrowser.captureHeight = bh
        LocalBrowser.captureCssX = cssW / bw; LocalBrowser.captureCssY = cssH / bh
        return jsonOf(
            "image_b64" to b64, "image_base64" to b64, "mime_type" to "image/jpeg", "width" to bw, "height" to bh,
            "viewport_width" to vp.long("width"), "viewport_height" to vp.long("height"),
            "css_per_pixel" to if (cssW > 0) cssW / bw else null,
        )
    }

    /** 跑注入脚本里的一个动作；脚本回 {error: code} 时转成给模型看的错误 */
    private suspend fun js(w: WebView, op: String, args: JsonObject): JsonObject {
        val script = PAGE_JS + ";JSON.stringify(window.__pam(" + JsonPrimitive(op) + "," + args + "))"
        val raw = withTimeoutOrNull(8_000) { withContext(Dispatchers.Main) { w.evalJs(script) } }
            ?: fail("script_timeout", "页面脚本 8 秒没有响应（页面可能卡住或正在跳转），可以 wait 后重试或 reload")
        val text = (runCatching { Json.parseToJsonElement(raw) }.getOrNull() as? JsonPrimitive)?.contentOrNull
            ?: fail("script_error", "页面没有返回结果（可能正在跳转），稍后重试")
        val r = runCatching { Json.parseToJsonElement(text).jsonObject }.getOrNull() ?: fail("script_error", "页面脚本返回的结果读不了")
        val code = r.str("error") ?: return r
        return when (code) {
            "unsupported", "ambiguous", "covered", "not_visible", "needs_reference" -> fail(code, r.str("detail") ?: code)
            "ref_not_found" -> fail("ref_not_found", "ref 已失效（页面跳转、刷新或内容变了），先 observe 拿新的 ref")
            "not_found" -> fail("not_found", "按 selector 没找到元素")
            "bad_selector" -> invalid("selector 不是合法的 CSS 选择器")
            "need_target" -> invalid("要给 ref（observe 返回的）或 selector")
            "nothing_at_point" -> fail("not_found", "这个坐标上没有元素（可能超出了视口），坐标用网页 CSS 像素、相对视口左上角")
            "disabled" -> fail("disabled", "这个元素是禁用 / 只读的，点不了也填不了")
            "not_editable" -> fail("not_editable", "这个元素不能填文字；fill 只用于文本输入框、多行框和可编辑区，勾选框用 click")
            "use_select" -> fail("not_editable", "这是下拉框，用 op=select")
            "not_select" -> fail("not_select", "这个元素不是下拉框（<select>）；自定义下拉菜单先 click 展开，再 observe 点里面的选项")
            "option_not_found" -> fail("option_not_found", "下拉框里没有这个选项。现有选项：" + r.arr("options").joinToString("、") { (it as? JsonPrimitive)?.contentOrNull ?: "" })
            else -> fail("script_error", "页面脚本出错：" + (r.str("detail") ?: code))
        }
    }

    private fun checkUrl(s: String): String {
        val u = s.trim()
        val scheme = schemeOf(u)
        return when {
            scheme == null -> "https://$u"
            scheme == "http" || scheme == "https" -> u
            else -> fail("bad_url", "只支持 http / https 网址，收到的是 $scheme:")
        }
    }

    private fun JsonObject.arr(k: String) = (this[k] as? kotlinx.serialization.json.JsonArray) ?: emptyList()

    companion object {
        private const val CAPTURE_MAX_W = 1024

        /** 网址里的协议（小写）；没有协议返回 null。example.com:8080/x、localhost:3000 是「主机:端口」，不是协议，不能被当成 example.com: 协议拒掉；
         *  javascript:、file:、intent: 这类照旧是协议 */
        fun schemeOf(u: String): String? {
            val head = Regex("^([A-Za-z][A-Za-z0-9+.-]*):").find(u)?.groupValues?.get(1) ?: return null
            val hostPort = (head.contains('.') || head.equals("localhost", true)) && Regex("^[^:/?#]+:\\d+(?:[/?#]|$)").containsMatchIn(u)
            return if (hostPort) null else head.lowercase()
        }

        private val KEYS = mapOf(
            "Enter" to KeyEvent.KEYCODE_ENTER, "Tab" to KeyEvent.KEYCODE_TAB, "Escape" to KeyEvent.KEYCODE_ESCAPE,
            "Backspace" to KeyEvent.KEYCODE_DEL, "Delete" to KeyEvent.KEYCODE_FORWARD_DEL, "Space" to KeyEvent.KEYCODE_SPACE,
            "ArrowUp" to KeyEvent.KEYCODE_DPAD_UP, "ArrowDown" to KeyEvent.KEYCODE_DPAD_DOWN,
            "ArrowLeft" to KeyEvent.KEYCODE_DPAD_LEFT, "ArrowRight" to KeyEvent.KEYCODE_DPAD_RIGHT,
            "Home" to KeyEvent.KEYCODE_MOVE_HOME, "End" to KeyEvent.KEYCODE_MOVE_END,
            "PageUp" to KeyEvent.KEYCODE_PAGE_UP, "PageDown" to KeyEvent.KEYCODE_PAGE_DOWN,
        )

        /** 注入页面的动作库：每个文档装一次（window.__pam），ref 计数跟着文档走，跳转后旧 ref 自然失效。
         *  fill / select 用原型上的 value setter 赋值再派发 input、change，React 等受控组件才认。注意：这段是 Kotlin 原始字符串，不能出现美元符号 */
        private val PAGE_JS = """
(function(){
if (window.__pam) return;
var seq = Date.now() * 1000;
var blockedWindow = false;
window.open = function(){ blockedWindow = true; return null; };
var SEL = 'a[href],button,input,textarea,select,summary,[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=option],[role=switch],[role=combobox],[role=textbox],[contenteditable=""],[contenteditable=true],[onclick],[tabindex]:not([tabindex="-1"])';
function err(code, extra){ var o = {error: code}; if (extra) for (var k in extra) o[k] = extra[k]; return o; }
function vis(e){ if (!e || !e.isConnected) return false; var s = getComputedStyle(e); if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) return false; var r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }
function bbox(e){ var r = e.getBoundingClientRect(); return {x: Math.round(r.left), y: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height)}; }
function txt(s, n){ s = (s || '').replace(/\s+/g, ' ').trim(); return s.length > n ? s.slice(0, n) + '…' : s; }
function labelOf(e){ if (e.labels && e.labels.length) return e.labels[0].innerText; var id = e.getAttribute('aria-labelledby'); if (id) { var l = document.getElementById(id.split(' ')[0]); if (l) return l.innerText; } return ''; }
function nameOf(e){ var t = e.tagName.toLowerCase(); var btn = t === 'input' && /^(submit|button|reset)/i.test(e.type || ''); return txt(e.getAttribute('aria-label') || labelOf(e) || e.getAttribute('placeholder') || e.getAttribute('alt') || e.getAttribute('title') || (btn ? e.value : '') || (t === 'input' || t === 'textarea' || t === 'select' ? '' : e.innerText) || e.getAttribute('name') || '', 80); }
function roleOf(e){ var r = e.getAttribute('role'); if (r) return r; var t = e.tagName.toLowerCase(); if (t === 'a') return 'link'; if (t === 'button' || t === 'summary') return 'button'; if (t === 'select') return 'combobox'; if (t === 'textarea') return 'textbox';
  if (t === 'input') { var ty = (e.type || 'text').toLowerCase(); if (ty === 'checkbox' || ty === 'radio') return ty; if (/^(submit|button|reset|image)/.test(ty)) return 'button'; if (ty === 'range') return 'slider'; return 'textbox'; }
  if (e.isContentEditable) return 'textbox'; return 'generic'; }
function refOf(e){ if (!e.getAttribute('data-pam-ref')) e.setAttribute('data-pam-ref', 'e' + (++seq)); return e.getAttribute('data-pam-ref'); }
function brief(e){ return {ref: refOf(e), tag: e.tagName.toLowerCase(), role: roleOf(e), name: nameOf(e)}; }
function find(a){ var e = null;
  if (a.ref) e = document.querySelector('[data-pam-ref="' + String(a.ref).replace(/["\\]/g, '') + '"]');
  if (!e && a.look) {
    var quoted = String(a.look).match(/["“「『]([^"”」』]+)["”」』]/); var q = (quoted ? quoted[1] : String(a.look)).trim().toLowerCase();
    var all = Array.prototype.slice.call(document.querySelectorAll(SEL)).filter(vis);
    var matches = all.filter(function(n){ return nameOf(n).toLowerCase() === q; });
    if (!matches.length) matches = all.filter(function(n){ return q && nameOf(n).toLowerCase().indexOf(q) >= 0; });
    if (matches.length > 1) throw err('ambiguous', {detail: 'look 匹配多个控件，请 observe 后用 ref'});
    e = matches[0]; if (!e) throw err('not_found');
  }
  if (!e && a.selector) { try { e = document.querySelector(a.selector); } catch (x) { throw err('bad_selector'); } if (!e) throw err('not_found'); }
  if (!e) throw err(a.ref ? 'ref_not_found' : 'need_target');
  return e; }
function center(e){ if (!vis(e)) throw err('not_visible'); e.scrollIntoView({block: 'center', inline: 'center'}); var r = e.getBoundingClientRect(); return {x: r.left + r.width / 2, y: r.top + r.height / 2}; }
function checkedPoint(e){ var p = center(e); var top = document.elementFromPoint(p.x, p.y); if (!top || !(e === top || e.contains(top))) throw err('covered', {detail: '目标中心被遮挡'}); return p; }
function rejectNewTab(e){ var link = e.closest('a[href],area[href]'); var form = e.form;
  if ((link && (link.target || (document.querySelector('base[target]') || {}).target) && (link.target || document.querySelector('base[target]').target).toLowerCase() !== '_self') || (form && (e.formTarget || form.target) && (e.formTarget || form.target).toLowerCase() !== '_self')) throw err('unsupported', {detail: '单 WebView 不支持新标签 / 窗口，请用 navigate 打开链接'}); }
function mouse(e, type, p){ var o = {bubbles: true, cancelable: true, composed: true, clientX: p.x, clientY: p.y, view: window}; e.dispatchEvent(type.indexOf('pointer') === 0 ? new PointerEvent(type, o) : new MouseEvent(type, o)); }
function clickEl(e, p){ if (e.disabled || e.getAttribute('aria-disabled') === 'true') throw err('disabled'); rejectNewTab(e); mouse(e, 'pointerdown', p); mouse(e, 'mousedown', p); if (e.focus) e.focus({preventScroll: true}); mouse(e, 'pointerup', p); mouse(e, 'mouseup', p); e.click(); }
function setVal(e, v){ var proto = e instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : e instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, v); e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); }
var ops = {
  observe: function(a){
    if (a.mode === 'element') {
      if (!a.ref) throw err('needs_reference'); var e = find({ref: a.ref}); var state = {visible: vis(e), disabled: !!e.disabled || e.getAttribute('aria-disabled') === 'true', readonly: !!e.readOnly, checked: !!e.checked, selected: !!e.selected, expanded: e.getAttribute('aria-expanded')};
      var data = {text: e.innerText || e.textContent || '', value: e.type === 'password' ? (e.value ? '••••' : '') : (e.value || ''), href: e.href || '', image_url: e.currentSrc || e.src || '', role: roleOf(e), name: nameOf(e), state: state};
      var fields = Array.isArray(a.fields) ? a.fields : Object.keys(data); var result = {}; fields.forEach(function(k){ if (Object.prototype.hasOwnProperty.call(data, k)) result[k] = data[k]; }); return {element: result};
    }
    if (a.mode && a.mode !== 'auto') throw err('unsupported');
    document.querySelectorAll('[data-pam-ref]').forEach(function(e){ e.removeAttribute('data-pam-ref'); });
    var lim = Math.min(Math.max(Number(a.limit) || 100, 1), 300); var all = Array.prototype.slice.call(document.querySelectorAll(SEL)).filter(vis); var vw = innerWidth, vh = innerHeight;
    var out = all.slice(0, lim).map(function(e){ var o = brief(e); var b = bbox(e); o.bbox = b; o.in_viewport = b.y < vh && b.y + b.height > 0 && b.x < vw && b.x + b.width > 0; var t = o.tag;
      if (t === 'input' || t === 'textarea' || t === 'select') { o.type = e.type || t; o.value = (e.type === 'password') ? (e.value ? '••••' : '') : txt(e.value, 80); }
      if (e.type === 'checkbox' || e.type === 'radio') o.checked = !!e.checked; if (e.disabled) o.disabled = true; if (t === 'a') o.href = e.href; return o; });
    var lines = [], q = String(a.query || '').toLowerCase(); var seen = 0;
    function tree(n, depth){ if (seen >= 2000 || depth > 40) return; if (n.nodeType === 3) { var text = txt(n.textContent, 1000); if (text && (!q || text.toLowerCase().indexOf(q) >= 0)) { lines.push('  '.repeat(depth) + '- text ' + JSON.stringify(text)); seen++; } return; }
      if (n.nodeType !== 1 || /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE)$/.test(n.tagName) || !vis(n)) return;
      var ref = n.getAttribute('data-pam-ref'); var role = roleOf(n), name = nameOf(n); var interactive = ref && out.some(function(o){ return o.ref === ref; });
      if (interactive) { if (!q || (name + ' ' + n.innerText).toLowerCase().indexOf(q) >= 0) { lines.push('  '.repeat(depth) + '- ' + role + ' ' + JSON.stringify(name) + ' [ref=' + ref + ']' + (n.disabled ? ' [disabled]' : '')); seen++; } return; }
      Array.prototype.forEach.call(n.childNodes, function(c){ tree(c, Math.min(depth + (n.tagName === 'BODY' ? 0 : 1), 20)); }); }
    if (document.body) tree(document.body, 0);
    return {content: lines.join('\n'), elements: out, count: out.length, total: all.length, truncated: all.length > out.length || seen >= 2000, url: location.href, title: document.title, viewport: {width: vw, height: vh, scroll_x: Math.round(scrollX), scroll_y: Math.round(scrollY)}}; },
  click: function(a){ var e = find(a), p = checkedPoint(e); clickEl(e, p); if (Number(a.count) === 2) { clickEl(e, p); e.dispatchEvent(new MouseEvent('dblclick', {bubbles: true, cancelable: true, clientX: p.x, clientY: p.y, detail: 2})); } return {clicked: brief(e)}; },
  click_at: function(a){ var p = {x: Number(a.x), y: Number(a.y)}; var e = document.elementFromPoint(p.x, p.y); if (!e) throw err('nothing_at_point'); clickEl(e, p); return {clicked: brief(e)}; },
  fill: function(a){ var e = find(a); var v = a.value == null ? '' : String(a.value); if (e.disabled || e.readOnly || e.getAttribute('aria-disabled') === 'true' || e.getAttribute('aria-readonly') === 'true') throw err('disabled'); checkedPoint(e); if (a.mode === 'append') v = (e.isContentEditable ? (e.innerText || '') : (e.value || '')) + v;
    if (e.isContentEditable) { e.focus(); document.execCommand('selectAll', false, null); if (!document.execCommand('insertText', false, v)) { e.textContent = v; e.dispatchEvent(new Event('input', {bubbles: true})); } return {filled: brief(e), length: v.length}; }
    var t = e.tagName.toLowerCase(); if (t === 'select') throw err('use_select'); if (t !== 'input' && t !== 'textarea') throw err('not_editable');
    if (/^(checkbox|radio|file|submit|button|reset|image|range|color)/.test((e.type || '').toLowerCase())) throw err('not_editable'); if (e.disabled || e.readOnly) throw err('disabled');
    e.focus(); setVal(e, v); return {filled: brief(e), length: v.length}; },
  select: function(a){ var e = find(a); if (e.tagName.toLowerCase() !== 'select') throw err('not_select'); if (e.disabled) throw err('disabled'); var v = a.value == null ? '' : String(a.value).trim(); var opts = Array.prototype.slice.call(e.options);
    var o = opts.filter(function(x){ return x.value === v; })[0] || opts.filter(function(x){ return x.text.trim() === v; })[0] || opts.filter(function(x){ return v && x.text.trim().toLowerCase().indexOf(v.toLowerCase()) >= 0; })[0];
    if (!o) throw err('option_not_found', {options: opts.slice(0, 50).map(function(x){ return x.text.trim(); })}); setVal(e, o.value); return {selected: {value: o.value, text: o.text.trim()}, ref: refOf(e)}; },
  hover: function(a){ var e = find(a); var p = center(e); ['pointerover', 'pointerenter', 'mouseover', 'mouseenter', 'pointermove', 'mousemove'].forEach(function(t){ mouse(e, t, p); }); return {hovered: brief(e)}; },
  scroll: function(a){ if (a.direction) {
      if (['up','down','left','right'].indexOf(a.direction) < 0) throw err('unsupported', {detail: 'scroll direction 必须是 up/down/left/right'});
      var pages = a.pages == null ? 1 : Number(a.pages); if (!isFinite(pages) || pages < 0) throw err('unsupported', {detail: 'pages 必须是非负数'});
      var el = (a.ref || a.look || a.selector) ? find(a) : null; var dx = (a.direction === 'right' ? 1 : a.direction === 'left' ? -1 : 0) * (el ? el.clientWidth : innerWidth) * pages;
      var dy = (a.direction === 'down' ? 1 : a.direction === 'up' ? -1 : 0) * (el ? el.clientHeight : innerHeight) * pages;
      if (el) el.scrollBy(dx, dy); else scrollBy(dx, dy);
    } else if (a.to === 'top') scrollTo(0, 0); else if (a.to === 'bottom') scrollTo(0, document.documentElement.scrollHeight); else if (a.ref || a.look || a.selector) find(a).scrollIntoView({block: 'center'});
    else { var none = a.dx == null && a.dy == null; scrollBy(Number(a.dx || 0), none ? innerHeight * 0.8 : Number(a.dy || 0)); }
    var h = document.documentElement.scrollHeight; return {scroll_x: Math.round(scrollX), scroll_y: Math.round(scrollY), page_height: h, at_bottom: scrollY + innerHeight >= h - 2}; },
  read: function(a){ if (a.mode && a.mode !== 'text') throw err('unsupported'); var all = (document.body ? document.body.innerText : '') || ''; if (a.query) all = all.split('\n').filter(function(line){ return line.toLowerCase().indexOf(String(a.query).toLowerCase()) >= 0; }).join('\n'); var off = Math.max(0, Number(a.offset) || 0), max = Math.min(Math.max(Number(a.max_chars) || 20000, 1), 100000); var t = all.slice(off, off + max); var end = off + t.length;
    return {text: t, count: t.length, total_chars: all.length, offset: off, truncated: end < all.length, next_offset: end < all.length ? end : null}; },
  focus: function(a){ var e = find(a); checkedPoint(e); if (e.disabled) throw err('disabled'); e.focus(); return {}; },
  exists: function(a){ if (a.text) { var text = (document.body && document.body.innerText) || ''; return {exists: text.indexOf(String(a.text)) >= 0}; } var e; try { e = find(a); } catch (x) { if (x.error === 'ref_not_found' || x.error === 'not_found') return {exists: false}; throw x; } return {exists: vis(e)}; },
  viewport: function(){ return {width: innerWidth, height: innerHeight, dpr: devicePixelRatio, scroll_x: Math.round(scrollX), scroll_y: Math.round(scrollY)}; }
};
window.__pam = function(op, a){ try { blockedWindow = false; var f = ops[op]; if (!f) return err('unknown_op'); var result = f(a || {}); if (blockedWindow) return err('unsupported', {detail: '单 WebView 已阻止 window.open 新窗口'}); return result; } catch (x) { if (x && x.error) return x; return err('script_error', {detail: String((x && x.message) || x)}); } };
})()
"""
    }
}

/** 手机浏览器的唯一页面：WebView 和状态都在这里，BrowserActivity 只负责显示（重建时把同一个 WebView 挂上去）。web / activity 只在主线程读写 */
object LocalBrowser {
    /** 同一时刻只做一个动作（open / close / act），免得两次 invoke 交错操作同一页面 */
    val lock = Mutex()
    var web: WebView? = null; private set
    private var sessionId: String? = null
    var tabId: String? = null; private set
    private var nextTab = 0L
    var captureWidth = 0
    var captureHeight = 0
    var captureCssX = 1.0
    var captureCssY = 1.0
    private var activity: WeakReference<BrowserActivity>? = null

    /** 主线程；旧参数可省 session/tab，但显式传入时绝不误操作别的页面。 */
    fun validate(p: JsonObject, requireTab: Boolean = false) {
        if (p.str("session") != null && p.str("session") != sessionId) fail("unknown_tab", "没有这个 session")
        if (p.str("tab") != null && (p.str("tab") != tabId || web == null)) fail("unknown_tab", "没有这个 tab")
        if (requireTab && web == null && sessionId != null) fail("unknown_tab", "此会话的 tab 已关闭")
    }
    /** 浏览器页正显示在屏幕上（BrowserActivity resumed） */
    val visible = MutableStateFlow(false)
    val loading = MutableStateFlow(false)
    val url = MutableStateFlow("")
    val title = MutableStateFlow("")
    val progress = MutableStateFlow(0)
    /** 主页面最近一次加载失败的原因；新加载开始时清掉 */
    @Volatile var lastError: String? = null
    @Volatile var popupBlocked = false

    /** 没有就建一个（主线程）；系统 WebView 不可用时回 null。用 MutableContextWrapper 建，挂到 Activity 时换成 Activity 上下文（下拉框等弹窗要 Activity） */
    @SuppressLint("SetJavaScriptEnabled")
    fun ensure(ctx: android.content.Context): WebView? {
        web?.let { return it }
        val w = runCatching { WebView(MutableContextWrapper(ctx.applicationContext)) }.getOrNull() ?: return null
        w.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            safeBrowsingEnabled = true
            setSupportMultipleWindows(true) // 新窗口交由 onCreateWindow 拒绝，不能覆盖唯一页面
            javaScriptCanOpenWindowsAutomatically = false
            useWideViewPort = true
            loadWithOverviewMode = true
            builtInZoomControls = true
            displayZoomControls = false
        }
        w.webViewClient = Client()
        w.webChromeClient = Chrome()
        web = w
        if (sessionId == null) sessionId = "phone-" + java.util.UUID.randomUUID().toString()
        tabId = "t" + (++nextTab)
        captureWidth = 0; captureHeight = 0
        url.value = ""; title.value = ""; progress.value = 0; loading.value = false; lastError = null
        return w
    }

    /** 主线程：开始加载，先把 loading 置 true，awaitLoad 才不会抢在 onPageStarted 之前读到旧的 false */
    fun load(u: String) {
        val w = web ?: return
        lastError = null
        loading.value = true
        url.value = u
        w.loadUrl(u)
    }

    /** 等到加载完；超时回 false（不算失败） */
    suspend fun awaitLoad(maxMs: Long): Boolean = withTimeoutOrNull(maxMs) { loading.first { !it } } != null

    /** 主线程：关页面、销毁 WebView；回关之前有没有开着 */
    fun destroy(keepSession: Boolean = false): Boolean {
        if (!keepSession) sessionId = null
        tabId = null; captureWidth = 0; captureHeight = 0
        val w = web ?: run { activity?.get()?.finish(); activity = null; return false }
        web = null
        (w.parent as? ViewGroup)?.removeView(w)
        w.stopLoading()
        w.destroy()
        loading.value = false; progress.value = 0
        activity?.get()?.takeIf { !it.isFinishing }?.finish()
        activity = null
        return true
    }

    /** 主线程：BrowserActivity 创建时挂上 */
    fun attach(a: BrowserActivity) {
        activity = WeakReference(a)
        (web?.context as? MutableContextWrapper)?.setBaseContext(a)
    }

    /** 主线程：BrowserActivity 销毁时摘下；finishing（用户关掉 / 返回到底）就连页面一起销毁，配置变化重建则只摘 View 留给新 Activity */
    fun detach(a: BrowserActivity, finishing: Boolean) {
        if (activity?.get() !== a) return
        visible.value = false
        activity = null
        val w = web ?: return
        (w.parent as? ViewGroup)?.removeView(w)
        (w.context as? MutableContextWrapper)?.setBaseContext(a.applicationContext)
        if (finishing) destroy()
    }

    /** 主线程 */
    fun info(): JsonObject {
        val w = web
        return jsonOf(
            "open" to (w != null), "session_id" to sessionId, "session" to sessionId, "tab" to tabId, "profile" to "default", "visible" to visible.value,
            "url" to (w?.url ?: url.value), "title" to (w?.title ?: title.value),
            "loading" to loading.value, "progress" to progress.value,
            "can_go_back" to (w?.canGoBack() ?: false), "can_go_forward" to (w?.canGoForward() ?: false),
            "last_error" to lastError,
        )
    }

    suspend fun status(foreground: Boolean, session: String? = null): JsonObject = withContext(Dispatchers.Main) {
        val state = info()
        val tabs = if (web == null) emptyList() else listOf(jsonOf("tab" to tabId, "url" to state.str("url"), "title" to state.str("title"), "active" to true))
        val sessions = if (sessionId == null || (session != null && session != sessionId)) emptyList() else
            listOf(jsonOf("session" to sessionId, "profile" to "default", "active_tab" to tabId, "tabs" to tabs))
        state.merge(jsonOf("foreground" to foreground, "sessions" to sessions))
    }

    private class Client : WebViewClient() {
        /** 只放行 http / https（about:blank 也放）；intent:、file:、javascript: 等一律拦下 */
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val s = request.url.scheme?.lowercase()
            if (s == "http" || s == "https" || s == "about") return false
            if (request.isForMainFrame) lastError = "已拦截非 http / https 链接：${request.url.scheme}:"
            return true
        }
        override fun onPageStarted(view: WebView, u: String, favicon: Bitmap?) { if (view === web) { loading.value = true; url.value = u } }
        override fun onPageFinished(view: WebView, u: String) { if (view === web) { loading.value = false; url.value = u; title.value = view.title ?: "" } }
        override fun doUpdateVisitedHistory(view: WebView, u: String, isReload: Boolean) { if (view === web) url.value = u }
        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (view === web && request.isForMainFrame) { lastError = "${error.errorCode} ${error.description}"; loading.value = false }
        }
        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, errorResponse: WebResourceResponse) {
            if (view === web && request.isForMainFrame) lastError = "HTTP ${errorResponse.statusCode}"
        }
        /** 渲染进程崩了 / 被系统回收：不处理的话整个 App 跟着崩；这里销毁页面，下次 browser.open 重开 */
        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            if (view === web) destroy() else { (view.parent as? ViewGroup)?.removeView(view); view.destroy() }
            return true
        }
    }

    private class Chrome : WebChromeClient() {
        override fun onCreateWindow(view: WebView, isDialog: Boolean, isUserGesture: Boolean, resultMsg: android.os.Message): Boolean {
            popupBlocked = true
            return false
        }
        override fun onProgressChanged(view: WebView, newProgress: Int) { if (view === web) progress.value = newProgress }
        override fun onReceivedTitle(view: WebView, t: String?) { if (view === web) title.value = t ?: "" }
    }
}

/** 两个结果合并（后者覆盖同名键）；Map 的 + 回的是 Map 不是 JsonObject */
private fun JsonObject.merge(o: JsonObject): JsonObject = JsonObject(this + o)

/** evaluateJavascript 包成挂起函数（主线程调）；回调里的值是脚本最后一个表达式的 JSON 编码 */
private suspend fun WebView.evalJs(script: String): String = suspendCancellableCoroutine { c ->
    evaluateJavascript(script) { r -> if (c.isActive) c.resume(r ?: "null") }
}
