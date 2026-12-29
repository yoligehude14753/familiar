// Android Option A 主壳：唯一主界面是 React WebView（web/dist 经 syncWebAssets 打进 assets，由 WebAssetLoader 挂在
// https://appassets.androidplatform.net/）。Kotlin 保留薄原生层：FGS、Graph/CoreClient、NodeExecutor、phone 自动化、
// 权限 / 应用锁 / 通知 / 文件落地 / SSH OwnMachine；旧的 Compose Chat/Settings 不再从 MainActivity 路由。
package dev.yoli.pam.shell

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.provider.OpenableColumns
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.webkit.WebSettings
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebMessageCompat
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import dev.yoli.pam.App
import dev.yoli.pam.BuildConfig
import dev.yoli.pam.R
import dev.yoli.pam.net.FileTransfer
import dev.yoli.pam.ota.Updater
import dev.yoli.pam.ui.OpenRequest
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.ReceiveChannel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.io.ByteArrayInputStream
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import kotlin.coroutines.resume

/** 回退路径（WebMessageListener 不可用）的 @JavascriptInterface；入口再做一次壳源校验。 */
class PamWebViewBridge(
    private val shell: ShellBridge,
    private val mainHandler: Handler,
    private val originTrusted: () -> Boolean,
    private val token: String,
    private val emitJs: (String) -> Unit,
) {
    private fun emit(script: String) {
        if (Looper.myLooper() == Looper.getMainLooper()) emitJs(script)
        else mainHandler.post { emitJs(script) }
    }

    @JavascriptInterface
    fun postMessage(requestId: String, json: String, pageToken: String) {
        if (pageToken != token || !originTrusted()) return
        mainHandler.post {
            if (!originTrusted()) return@post
            shell.dispatch(requestId, json) { reply ->
                val script = "window.__pamBridgeReply&&window.__pamBridgeReply(" +
                    JsonPrimitive(requestId).toString() + "," +
                    JsonPrimitive(reply.toString()).toString() + ")"
                emit(script)
            }
        }
    }

    @JavascriptInterface
    fun pageReady() {
        // 页面的 ready 消息走 postMessage；保留方法给可能直接调用的原生/测试脚本
    }
}

private data class PendingPermission(
    val request: PermissionRequest,
    val resources: Array<String>,
    val permissions: Array<String>,
)

/** 系统分享进来的附件（一批只消费一次，WebView 重建不重放）。 */
data class ShareRequest(val nonce: Long, val files: List<Uri>, val rejected: Int = 0)

private fun blockedResponse(): WebResourceResponse = WebResourceResponse(
    "text/plain", "utf-8", 403, "Forbidden",
    mapOf("Cache-Control" to "no-store"),
    ByteArrayInputStream(ByteArray(0)),
)

private fun proxyResponseFrom(res: HttpResult, uri: Uri): WebResourceResponse {
    val contentType = res.headers.entries.firstOrNull { it.key.equals("Content-Type", true) }?.value.orEmpty()
    val mime = contentType.substringBefore(';').trim().ifBlank { WebAssetServer.mimeOf(uri.path.orEmpty().substringAfterLast('/')) }
    val charset = Regex("(?i)charset=([A-Za-z0-9._-]+)").find(contentType)?.groupValues?.getOrNull(1)
    val encoding = charset ?: if (mime.startsWith("text/") || mime == "application/javascript" || mime == "application/json") "utf-8" else null
    val forbidden = setOf("content-length", "content-encoding", "transfer-encoding", "connection", "set-cookie")
    val headers = res.headers.filterKeys { it.lowercase() !in forbidden }
    return WebResourceResponse(mime, encoding, res.status, "HTTP ${res.status}", headers, ByteArrayInputStream(res.body))
}

private fun hasTrustedBrowserOrigin(url: String?): Boolean = ShellWebSecurity.isTrustedShellUrl(url)

/** 安装页面→原生桥：优先 WebMessageListener（只对 appassets 源暴露 JS 对象），否则退回校验源的 JavascriptInterface。 */
private fun attachShellBridge(
    webView: WebView,
    shell: ShellBridge,
    mainHandler: Handler,
    token: String,
    emit: (String) -> Unit,
): String {
    if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
        try {
            WebViewCompat.addWebMessageListener(
                webView,
                "PamAndroidBridge",
                setOf(ShellWebSecurity.ORIGIN),
                object : WebViewCompat.WebMessageListener {
                    override fun onPostMessage(
                        view: WebView,
                        message: WebMessageCompat,
                        sourceOrigin: Uri,
                        isMainFrame: Boolean,
                        replyProxy: JavaScriptReplyProxy,
                    ) {
                        if (!isMainFrame || !ShellWebSecurity.isTrustedOrigin(sourceOrigin.toString())) return
                        if (!ShellWebSecurity.isTrustedShellUrl(view.url)) return
                        val raw = message.data ?: return
                        val envelope = ShellContract.parse(raw) ?: return
                        val id = envelope.jStr("id")?.takeIf { it.isNotBlank() } ?: return
                        val payload = envelope.jStr("message") ?: return
                        mainHandler.post {
                            if (!ShellWebSecurity.isTrustedShellUrl(view.url)) return@post
                            shell.dispatch(id, payload) { reply ->
                                val out = kotlinx.serialization.json.buildJsonObject {
                                    put("id", id)
                                    put("reply", reply.toString())
                                }.toString()
                                mainHandler.post {
                                    try {
                                        replyProxy.postMessage(out)
                                    } catch (_: RuntimeException) {
                                        // replyProxy 可能在页面重载后失效；丢弃即可
                                    }
                                }
                            }
                        }
                    }
                },
            )
            return "listener"
        } catch (_: RuntimeException) {
            // WebView 实现不支持时回退到校验源的 JavascriptInterface
        }
    }
    webView.addJavascriptInterface(
        PamWebViewBridge(shell, mainHandler, { hasTrustedBrowserOrigin(webView.url) }, token, emit),
        "PamAndroidBridge",
    )
    return "interface"
}

// null 仅表示清理还在进行。阻塞后的迟到成功不能覆盖失败，也不能影响下一次退出。
internal const val LOGOUT_STORAGE_JS = """
(function() {
  var result = window.__pamLogoutStorage = {done: null};
  function fail(e) {
    console.warn('[pam] logout storage failed', e);
    result.done = false;
  }
  try {
    var rm = ['pam.boot.v1','pam.main_session','pam.session','pam.first_send','pam.memory.from','pam.memory.search_q',
      'pam.search_back','pam.settings.page','pam.open_agent_panel','pam.newside.prefill','pam.newgroup','pam.router.session',
      'pam.device_secret','pam.share.pending'];
    rm.forEach(function(k) { localStorage.removeItem(k); });
    for (var i = localStorage.length - 1; i >= 0; i--) {
      var k = localStorage.key(i);
      if (k && (k.indexOf('pam.draft.') === 0 || k.indexOf('pam.memory.draft.') === 0 || k.indexOf('pam.carry.') === 0))
        localStorage.removeItem(k);
    }
    for (var j = sessionStorage.length - 1; j >= 0; j--) {
      var key = sessionStorage.key(j);
      if (key && key !== 'pam.participant.v1') sessionStorage.removeItem(key);
    }
    var left = 2;
    function cleared() {
      if (--left === 0 && result.done === null) result.done = localStorage.getItem('pam.boot.v1') === null;
    }
    var carry = indexedDB.deleteDatabase('pam-carry');
    carry.onsuccess = cleared;
    carry.onerror = carry.onblocked = fail;
    var req = indexedDB.open('pam');
    req.onupgradeneeded = function() { req.result.createObjectStore('kv'); };
    req.onerror = req.onblocked = fail;
    req.onsuccess = function() {
      var db = req.result;
      try {
        var stores = Array.from(db.objectStoreNames);
        var tx = db.transaction(stores, 'readwrite');
        tx.oncomplete = cleared;
        tx.onerror = tx.onabort = fail;
        stores.forEach(function(name) { tx.objectStore(name).clear(); });
      } catch (e) { fail(e); }
      finally { db.close(); }
    };
    return true;
  } catch (e) { fail(e); return false; }
})()
"""

private suspend fun WebView.awaitScript(script: String): String? = suspendCancellableCoroutine { cont ->
    evaluateJavascript(script) { if (cont.isActive) cont.resume(it) }
}

internal suspend fun awaitLogoutStorage(read: suspend () -> String?): Boolean {
    repeat(20) {
        when (read()) {
            "true" -> return true
            "null" -> delay(25)
            else -> return false
        }
    }
    return false
}

private suspend fun clearWebStorageInWebView(webView: WebView): Boolean = withContext(Dispatchers.Main.immediate) {
    try {
        val started = webView.awaitScript(LOGOUT_STORAGE_JS)
        CookieManager.getInstance().removeAllCookies(null)
        CookieManager.getInstance().flush()
        webView.clearCache(true)
        webView.clearHistory()
        started == "true" && awaitLogoutStorage { webView.awaitScript("window.__pamLogoutStorage.done") }
    } catch (e: CancellationException) {
        throw e
    } catch (e: RuntimeException) {
        android.util.Log.w("pam", "WebView logout cleanup failed", e)
        false
    }
}

private fun sharedDisplayName(context: Context, uri: Uri): String {
    val fromProvider = runCatching {
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getString(0) else null
        }
    }.getOrNull()
    return fromProvider?.takeIf { it.isNotBlank() }
        ?: uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() }
        ?: "shared"
}

internal class ShareBatch(var denied: Int = 0) {
    val items = ArrayList<JsonObject>()
    var unreadable = 0
    var undelivered = 0
    val failed get() = denied + unreadable + undelivered
    val messageRes get() = when {
        undelivered > 0 && (denied > 0 || unreadable > 0) -> R.string.pick_share_mixed_failed_fmt
        undelivered > 0 -> R.string.pick_share_delivery_failed_fmt
        unreadable > 0 -> R.string.pick_share_read_failed_fmt
        else -> R.string.pick_share_denied_fmt
    }

    fun copy(file: File, open: () -> java.io.InputStream?): Boolean {
        try {
            val size = open()?.use { input -> file.outputStream().use { input.copyTo(it, 64 * 1024) } }
            if (size != null && size > 0) return true
            unreadable++
        } catch (e: CancellationException) {
            throw e
        } catch (e: SecurityException) {
            denied++
        } catch (e: java.io.IOException) {
            unreadable++
        } catch (e: RuntimeException) {
            // 第三方内容提供方也可能抛 IllegalArgumentException 等运行时错误。
            android.util.Log.w("pam", "Share provider failed: ${e.javaClass.simpleName}")
            unreadable++
        }
        if (file.exists() && !file.delete()) android.util.Log.w("pam", "Cannot remove incomplete share")
        return false
    }
}

/** 每个附件单独读取，失败的文件不注册到壳源，其他文件仍可加入聊天。 */
private suspend fun prepareSharedAssets(context: Context, server: WebAssetServer, request: ShareRequest): ShareBatch = withContext(Dispatchers.IO) {
    val batch = ShareBatch(request.rejected)
    val dir = File(context.cacheDir, "shell-share")
    dir.mkdirs()
    for (uri in request.files) {
        val name = sharedDisplayName(context, uri)
        val mime = runCatching { context.contentResolver.getType(uri) }.getOrNull().orEmpty()
            .ifBlank { FileTransfer.mimeOf(name.substringAfterLast('.', "").lowercase()) }
        val token = java.util.UUID.randomUUID().toString().replace("-", "")
        val file = File(dir, token + "-" + FileTransfer.safeName(name))
        if (!batch.copy(file) { context.contentResolver.openInputStream(uri) }) continue
        server.putSharedAsset(token, file, mime)
        batch.items.add(buildJsonObject {
            put("url", "https://${WebAssetServer.DOMAIN}/${WebAssetServer.SHARED_PREFIX}$token")
            put("name", name)
            put("mime", mime)
        })
    }
    batch
}

// WebView 不等待 JS Promise。按批次读回实际新增的附件数，页面切换或过期后不再投递。
internal fun shareDeliveryScript(key: String, items: List<JsonObject>) = """
(function() {
  var composer = document.querySelector('.composer .composer-add')?.closest('.composer');
  if (!composer || location.hash !== '#/chat') return false;
  var items = ${buildJsonArray { items.forEach { add(it) } }};
  var key = ${JsonPrimitive(key)}, hash = location.hash;
  var batch = window[key] = {count:0, pending:items.length};
  var before = new Set(composer.querySelectorAll('.attach-item'));
  var confirmed = new Set();
  items.forEach(async function(it) {
    try {
      var response = await fetch(it.url, {cache:'no-store'});
      if (!response.ok) throw new Error('http ' + response.status);
      var blob = await response.blob();
      if (!blob.size) throw new Error('empty attachment');
      if (window[key] !== batch || location.hash !== hash || !composer.isConnected || !composer.querySelector('.composer-add')) return;
      var dt = new DataTransfer();
      dt.items.add(new File([blob], it.name, {type:it.mime || blob.type || 'application/octet-stream'}));
      var event = new DragEvent('drop', {bubbles:true, cancelable:true, dataTransfer:dt});
      if (window.dispatchEvent(event)) return;
      await new Promise(requestAnimationFrame);
      var added = Array.from(composer.querySelectorAll('.attach-item')).some(function(el) {
        return !before.has(el) && (el.title === it.name || el.title.indexOf(it.name + ' · ') === 0);
      });
      if (added) confirmed.add(it.name);
      batch.count = confirmed.size;
    } catch (e) { console.warn('[pam] share delivery failed', e); }
    finally { batch.pending--; }
  });
  return true;
})()
"""

// 只扣除已在附件条里确认的文件。超时或页面重载时，未确认的部分仍计为失败。
internal suspend fun ShareBatch.awaitDelivery(start: suspend () -> String?, read: suspend () -> String?) {
    undelivered = items.size
    withTimeoutOrNull(10_000L) {
        while (true) {
            when (start()) {
                "true" -> break
                "false" -> delay(200)
                else -> return@withTimeoutOrNull
            }
        }
        do {
            delay(200)
            val receipt = read()?.let(ShellContract::parse) ?: break
            val count = receipt.jLong("count")?.takeIf { it in 0L..items.size.toLong() } ?: break
            undelivered = items.size - count.toInt()
        } while (receipt.jLong("pending") != 0L)
    }
}

@Composable
fun ShellWebHost(
    modifier: Modifier = Modifier,
    firstOpen: Boolean = false,
    openRequests: StateFlow<OpenRequest?>? = null,
    shareRequests: ReceiveChannel<ShareRequest>? = null,
    onFirstOpenDone: () -> Unit = {},
    onShowFirstOpen: () -> Unit = {},
) {
    val context = LocalContext.current
    val activity = context as? Activity
    val activityRef = rememberUpdatedState(activity)
    val firstOpenDoneRef = rememberUpdatedState(onFirstOpenDone)
    val showFirstOpenRef = rememberUpdatedState(onShowFirstOpen)
    val scope = remember { CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate) }
    val mainHandler = remember { Handler(Looper.getMainLooper()) }
    val webViewRef = remember { AtomicReference<WebView?>(null) }
    val assetServer = remember(context) { WebAssetServer(context.applicationContext) }
    val fileChooser = remember { FileChooserBridge() }
    val loadedRef = remember { arrayOfNulls<Boolean?>(1) }
    val bridgeModeRef = remember { AtomicReference("interface") }
    val bridgeToken = remember { java.util.UUID.randomUUID().toString() }
    val pageReadyRef = remember { AtomicBoolean(false) }
    var pageReady by remember { mutableStateOf(false) }
    val pushQueue = remember { ArrayDeque<String>() }
    val pushLock = remember { Any() }
    val updateBootstrapRef = remember { AtomicReference<() -> Unit> { } }
    val resetActionRef = remember { AtomicReference<() -> Unit> { } }
    val showFirstOpenActionRef = remember { AtomicReference<() -> Unit> { } }
    val pendingPermission = remember { AtomicReference<PendingPermission?>(null) }

    val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { res ->
        val p = pendingPermission.getAndSet(null) ?: return@rememberLauncherForActivityResult
        val granted = p.permissions.all { res[it] == true }
        if (granted) {
            p.request.grant(p.resources)
        } else {
            p.request.deny()
        }
    }

    val emitPush: (String) -> Unit = remember(webViewRef) {
        { json ->
            val wv = webViewRef.get()
            if (wv != null) {
                wv.post {
                    wv.evaluateJavascript(
                        "window.__pamBridgePush&&window.__pamBridgePush(${JsonPrimitive(json)});" +
                            "window.__pamFlushPushes&&window.__pamFlushPushes();",
                        null,
                    )
                }
            }
        }
    }
    val push: (String) -> Unit = { json ->
        if (pageReadyRef.get() && webViewRef.get() != null) {
            emitPush(json)
        } else {
            synchronized(pushLock) {
                if (pushQueue.size >= 256) pushQueue.removeFirst()
                pushQueue.addLast(json)
            }
        }
    }
    fun flushPendingPushes() {
        val batch = synchronized(pushLock) {
            val out = pushQueue.toList()
            pushQueue.clear()
            out
        }
        batch.forEach { emitPush(it) }
        val wv = webViewRef.get()
        wv?.post {
            wv.evaluateJavascript("window.__pamFlushPushes&&window.__pamFlushPushes()", null)
        }
    }
    fun clearPendingPushes() {
        synchronized(pushLock) { pushQueue.clear() }
    }

    val graph = remember { App.graph }
    val runtime = remember(graph) {
        AndroidShellRuntime(
            graph,
            { activityRef.value },
            { firstOpenDoneRef.value() },
            onShowFirstOpen = { showFirstOpenActionRef.get()() },
            onResetDevice = { resetActionRef.get()() },
        )
    }
    val transport = remember(graph) {
        NativeTransportBridge(
            GraphTransportHost(graph), scope, push,
            bootCacheClearer = {
                assetServer.clearSharedAssets()
                webViewRef.get()?.let { clearWebStorageInWebView(it) } ?: false
            },
        ).also { it.onSessionChanged = { updateBootstrapRef.get()() } }
    }
    val ownMachine = remember(graph) { OwnMachineBridge(AndroidOwnMachineOps(graph), scope, push) }
    val projects = remember { ProjectMappingBridge() }
    val shell = remember(graph) {
        ShellBridge(runtime, transport, ownMachine, projects, scope, push, onReady = {
            pageReadyRef.set(true)
            pageReady = true
            flushPendingPushes()
            transport.replayCurrentConnection()
        })
    }

    val fileLauncher = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { res ->
        fileChooser.deliver(FileChooserBridge.parseResult(res.resultCode, res.data))
    }

    fun updateBootstrap() {
        val boot = shell.bootstrapJson(firstOpen)
        val mode = bridgeModeRef.get()
        val js = "(function(){" +
            "if(window.__pamBridgePush){" +
            "window.__PAM_NATIVE__=" + boot.toString() + ";" +
            "return;" +
            "}" +
            BOOTSTRAP_BODY
                .replace("__BOOT__", boot.toString())
                .replace("__BRIDGE_MODE__", JsonPrimitive(mode).toString())
                .replace("__BRIDGE_TOKEN__", JsonPrimitive(bridgeToken).toString()) +
            "})();"
        assetServer.bootstrapScript = js
    }
    updateBootstrapRef.set { updateBootstrap() }
    showFirstOpenActionRef.set {
        pageReadyRef.set(false)
        pageReady = false
        clearPendingPushes()
        updateBootstrap()
        onShowFirstOpen()
    }

    fun loadEntry() {
        pageReadyRef.set(false)
        pageReady = false
        clearPendingPushes()
        webViewRef.get()?.loadUrl(WebAssetServer.ENTRY_URL)
    }

    resetActionRef.set {
        val wv = webViewRef.get()
        scope.launch {
            if (wv != null) clearWebStorageInWebView(wv)
            assetServer.clearSharedAssets()
            pageReadyRef.set(false)
            pageReady = false
            clearPendingPushes()
            updateBootstrap()
            wv?.loadUrl(WebAssetServer.ENTRY_URL)
            onShowFirstOpen()
        }
    }

    DisposableEffect(Unit) {
        onDispose {
            runCatching { webViewRef.get()?.removeJavascriptInterface("PamAndroidBridge") }
            runCatching { webViewRef.get()?.destroy() }
            webViewRef.set(null)
            assetServer.bootstrapScript = ""
            scope.cancel()
        }
    }

    fun applyOpenRequest(r: OpenRequest) {
        val wv = webViewRef.get() ?: return
        val hash = ShellWebSecurity.openRequestHash(r)
        val prefill = ShellWebSecurity.openRequestPrefill(r)
        val prefillLiteral = prefill?.second?.let { JsonPrimitive(it).toString() } ?: "null"
        val keyLiteral = prefill?.first?.let { JsonPrimitive("pam.draft." + it).toString() } ?: "null"
        val draftKeyLiteral = prefill?.first?.let { JsonPrimitive(it).toString() } ?: "null"
        val script = "(function(){try{" +
            "var h=" + JsonPrimitive(hash).toString() + ";" +
            "if(location.hash!==h)location.hash=h;" +
            "var p=" + prefillLiteral + ";" +
            "if(p!==null){" +
            "var k=" + keyLiteral + ";" +
            "try{sessionStorage.setItem(k,p);}catch(e){}" +
            "var dk=" + draftKeyLiteral + ";" +
            "var ev=function(){try{window.dispatchEvent(new CustomEvent('pam:focus-composer',{detail:{draftKey:dk,prefill:p}}));}catch(e){}};" +
            "setTimeout(ev,200);setTimeout(ev,600);" +
            "}" +
            "}catch(e){}})()"
        wv.post { wv.evaluateJavascript(script, null) }
    }

    suspend fun deliverShareRequest(r: ShareRequest) {
        val key = "__pamShare_${r.nonce}"
        var batch = ShareBatch(r.rejected).apply { undelivered = r.files.size }
        try {
            batch = prepareSharedAssets(context, assetServer, r)
            batch.undelivered = batch.items.size
            if (batch.items.isEmpty()) return
            val wv = webViewRef.get() ?: return
            val script = shareDeliveryScript(key, batch.items)
            try {
                batch.awaitDelivery(
                    start = { if (pageReadyRef.get()) wv.awaitScript(script) else "false" },
                    read = { wv.awaitScript("window['$key']") },
                )
            } finally {
                if (webViewRef.get() === wv) wv.evaluateJavascript("delete window['$key']", null)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: RuntimeException) {
            android.util.Log.w("pam", "Share delivery failed", e)
        } finally {
            // WebView 重建也会取消投递，仍需告知用户哪些附件没有送达。
            if (batch.failed > 0) {
                Toast.makeText(context.applicationContext, context.getString(batch.messageRes, batch.failed), Toast.LENGTH_LONG).show()
            }
        }
    }

    var pendingOpen by remember { mutableStateOf<OpenRequest?>(null) }

    if (openRequests != null) {
        val req by openRequests.collectAsStateWithLifecycle()
        LaunchedEffect(req?.nonce) {
            val r = req ?: return@LaunchedEffect
            if (pageReadyRef.get()) applyOpenRequest(r) else pendingOpen = r
        }
    }
    LaunchedEffect(pageReady, pendingOpen?.nonce) {
        val r = pendingOpen ?: return@LaunchedEffect
        if (pageReady) {
            pendingOpen = null
            applyOpenRequest(r)
        }
    }
    LaunchedEffect(shareRequests) {
        if (shareRequests != null) for (request in shareRequests) deliverShareRequest(request)
    }

    // OTA 状态与就绪包变化主动推给 WebView（自动检查 / 后台下载 / 系统安装回执都会改状态，不再等页面主动问）。
    LaunchedEffect(graph) {
        combine(Updater.checkState, Updater.state) { check, ready ->
            val status = ShellPlatformLogic.updateStatus(check, ready)
            val update: JsonElement = (ready as? Updater.State.Ready)?.let { r ->
                buildJsonObject {
                    put("version", r.rel.version)
                    put("build", r.rel.build)
                }
            } ?: JsonNull
            status to update
        }
            .distinctUntilChanged()
            .collect { (status, update) ->
                push(buildJsonObject { put("channel", "update_status"); put("data", status) }.toString())
                push(buildJsonObject { put("channel", "update"); put("data", update) }.toString())
            }
    }

    AndroidView(
        modifier = modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing),
        factory = { ctx ->
            WebView(ctx).apply {
                layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
                settings.apply {
                    javaScriptEnabled = true
                    domStorageEnabled = true
                    databaseEnabled = true
                    allowFileAccess = false
                    allowContentAccess = false
                    javaScriptCanOpenWindowsAutomatically = false
                    mediaPlaybackRequiresUserGesture = false
                    setSupportMultipleWindows(false)
                    // 壳源是 https，局域网 Core 是 http：只放行可被兼容模式接受的媒体/子帧；其余外部源仍由
                    // shouldInterceptRequest 拦下，Core 的 http 请求统一经 proxyCoreRequest 走原生会话/隧道。
                    mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE
                    userAgentString = userAgentString + " FamiliarAndroid/${BuildConfig.VERSION_NAME}"
                }
                bridgeModeRef.set(
                    attachShellBridge(this, shell, mainHandler, bridgeToken) { script ->
                        post { evaluateJavascript(script, null) }
                    },
                )
                webViewClient = object : WebViewClient() {
                    override fun onPageStarted(view: WebView?, url: String?, favicon: android.graphics.Bitmap?) {
                        pageReadyRef.set(false)
                        pageReady = false
                        clearPendingPushes()
                    }

                    override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
                        val uri = request.url
                        val url = uri.toString()
                        if (ShellWebSecurity.isTrustedShellUrl(url)) {
                            return assetServer.shouldInterceptRequest(uri) ?: blockedResponse()
                        }
                        if (uri.scheme.equals("blob", true) || uri.scheme.equals("data", true)) return null
                        if (ShellWebSecurity.isBilibiliResourceUrl(url)) return null
                        val method = request.method ?: "GET"
                        if ((method.equals("GET", true) || method.equals("HEAD", true)) && transport.isProxyableCoreUrl(url)) {
                            val safeHeaders = request.requestHeaders.orEmpty().filterKeys { k ->
                                k.lowercase() in setOf("range", "if-none-match", "if-modified-since", "accept", "accept-language", "content-type")
                            }
                            val res = transport.proxyCoreRequest(method, url, safeHeaders)
                            if (res != null) return proxyResponseFrom(res, uri)
                        }
                        // 非壳源（含远程 iframe / 子资源 / 非 Core 主机）一律拦截，不让 WebView 直连外部
                        return blockedResponse()
                    }

                    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                        val uri = request.url
                        val url = uri.toString()
                        if (request.isForMainFrame && ShellWebSecurity.isTrustedShellUrl(url)) return false
                        if (!request.isForMainFrame) {
                            // 子帧只放行壳源、已绑定 Core（LAN http 经壳内代理）与 B 站官方播放器 / 其资源，其余一律拦下
                            if (ShellWebSecurity.isTrustedShellUrl(url)) return false
                            if (uri.scheme.equals("http", true) || uri.scheme.equals("https", true)) {
                                if (transport.isProxyableCoreUrl(url)) return false
                                if (ShellWebSecurity.isBilibiliPlayerUrl(url) || ShellWebSecurity.isBilibiliResourceUrl(url)) return false
                            }
                            return true
                        }
                        if (ShellWebSecurity.isSafeExternalUrl(url)) runtime.urlOpen(url)
                        return true
                    }

                    override fun onPageFinished(view: WebView, url: String) {}
                }
                webChromeClient = object : WebChromeClient() {
                    override fun onShowFileChooser(
                        webView: WebView?,
                        filePathCallback: ValueCallback<Array<Uri>>?,
                        fileChooserParams: FileChooserParams?,
                    ): Boolean {
                        if (!fileChooser.onShowFileChooser(filePathCallback, fileChooserParams)) return false
                        val accept = fileChooserParams?.acceptTypes
                        val multiple = fileChooserParams?.mode == FileChooserParams.MODE_OPEN_MULTIPLE
                        fileChooser.setMultiple(multiple)
                        return try {
                            fileLauncher.launch(FileChooserBridge.buildIntent(accept, multiple))
                            true
                        } catch (e: RuntimeException) {
                            fileChooser.deliver(null)
                            false
                        }
                    }

                    override fun onPermissionRequest(request: PermissionRequest?) {
                        if (request == null) return
                        if (!ShellWebSecurity.isTrustedOrigin(request.origin?.toString())) {
                            request.deny()
                            return
                        }
                        val available = request.resources.orEmpty().toList()
                        val resources = ArrayList<String>()
                        val permissions = LinkedHashMap<String, String>()
                        if (available.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)) {
                            resources.add(PermissionRequest.RESOURCE_AUDIO_CAPTURE)
                            permissions[Manifest.permission.RECORD_AUDIO] = Manifest.permission.RECORD_AUDIO
                        }
                        if (available.contains(PermissionRequest.RESOURCE_VIDEO_CAPTURE)) {
                            resources.add(PermissionRequest.RESOURCE_VIDEO_CAPTURE)
                            permissions[Manifest.permission.CAMERA] = Manifest.permission.CAMERA
                        }
                        if (resources.isEmpty()) {
                            request.deny()
                            return
                        }
                        val missing = permissions.keys.filter { perm ->
                            ContextCompat.checkSelfPermission(ctx, perm) != PackageManager.PERMISSION_GRANTED
                        }
                        if (missing.isEmpty()) {
                            request.grant(resources.toTypedArray())
                            return
                        }
                        pendingPermission.getAndSet(null)?.request?.deny()
                        pendingPermission.set(PendingPermission(request, resources.toTypedArray(), missing.toTypedArray()))
                        try {
                            permissionLauncher.launch(missing.toTypedArray())
                        } catch (e: RuntimeException) {
                            pendingPermission.set(null)
                            request.deny()
                        }
                    }

                    override fun onConsoleMessage(consoleMessage: android.webkit.ConsoleMessage?): Boolean {
                        if (consoleMessage != null) android.util.Log.i("PamWebView", "${consoleMessage.message()} (${consoleMessage.sourceId()}:${consoleMessage.lineNumber()})")
                        return true
                    }
                }
                webViewRef.set(this)
                updateBootstrap()
                loadUrl(WebAssetServer.ENTRY_URL)
                loadedRef[0] = firstOpen
            }
        },
        update = { webView ->
            webViewRef.set(webView)
        },
    )

    LaunchedEffect(firstOpen) {
        if (loadedRef[0] == firstOpen) return@LaunchedEffect
        updateBootstrap()
        loadedRef[0] = firstOpen
        loadEntry()
    }

    val lifecycleOwner = LocalLifecycleOwner.current
    DisposableEffect(lifecycleOwner, webViewRef) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_RESUME -> webViewRef.get()?.onResume()
                Lifecycle.Event.ON_PAUSE -> webViewRef.get()?.onPause()
                else -> {}
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }
}

/** shim 正文：__BOOT__ 替换为 __PAM_NATIVE__ JSON。用经典脚本在 bundle 前安装 messageHandlers.pam Promise 与推送分发。 */
private val BOOTSTRAP_BODY = """
if (window.__pamBridgeInstalled) { window.__PAM_NATIVE__ = __BOOT__; window.__pamBridgeMode = __BRIDGE_MODE__; window.__pamBridgeToken = __BRIDGE_TOKEN__; return; }
window.__pamBridgeInstalled = true;
window.__pamBridgeMode = __BRIDGE_MODE__;
window.__pamBridgeToken = __BRIDGE_TOKEN__;
var ORIGIN = 'https://appassets.androidplatform.net';
function __pamTrustedOrigin() {
  try { return window.top === window && window.location.origin === ORIGIN; } catch (e) { return false; }
}
var pending = {}, seq = 0;
window.webkit = window.webkit || {};
window.webkit.messageHandlers = window.webkit.messageHandlers || {};
if (!window.webkit.messageHandlers.pam) {
  window.webkit.messageHandlers.pam = {
    postMessage: function(message) {
      return new Promise(function(resolve, reject) {
        if (!__pamTrustedOrigin()) { reject(new Error('untrusted_origin')); return; }
        var id = 'js_' + (++seq);
        pending[id] = { resolve: resolve, reject: reject };
        try {
          var payload = (typeof message === 'string') ? message : JSON.stringify(message);
          if (window.PamAndroidBridge && window.PamAndroidBridge.postMessage) {
            if (window.__pamBridgeMode === 'listener') {
              window.PamAndroidBridge.postMessage(JSON.stringify({ id: id, message: payload }));
            } else {
              window.PamAndroidBridge.postMessage(id, payload, window.__pamBridgeToken);
            }
          } else {
            delete pending[id]; reject(new Error('bridge_unavailable'));
          }
        } catch (e) { delete pending[id]; reject(e); }
      });
    }
  };
}
window.__pamBridgeReply = function(id, json) {
  var p = pending[id]; if (!p) return; delete pending[id];
  try { p.resolve(json === undefined ? null : JSON.parse(json)); } catch (e) { p.reject(e); }
};
if (window.__pamBridgeMode === 'listener' && window.PamAndroidBridge) {
  var __pamOnBridgeMessage = function(ev) {
    try {
      var d = ev && ev.data;
      var o = (typeof d === 'string') ? JSON.parse(d) : d;
      if (o && o.id) window.__pamBridgeReply(o.id, o.reply);
    } catch (e) { console.warn('[pam] native reply failed', e); }
  };
  try { window.PamAndroidBridge.onmessage = __pamOnBridgeMessage; } catch (e) {}
  try { if (window.PamAndroidBridge.addEventListener) window.PamAndroidBridge.addEventListener('message', __pamOnBridgeMessage); } catch (e) {}
}
var __pamPendingPushes = [];
function __pamDispatchPush(raw) {
  try {
    var frame = (typeof raw === 'string') ? JSON.parse(raw) : raw;
    var ch = frame && frame.channel, d = frame ? frame.data : null;
    var n = window.pamNative || {};
    if (ch === 'transport.event') { if (n.onTransportEvent) n.onTransportEvent(d); }
    else if (ch === 'transport.state') { if (n.onTransportState) n.onTransportState(d); }
    else if (ch === 'transport.hello') { if (n.onTransportHello) n.onTransportHello(d); }
    else if (ch === 'transport.session') { if (n.onTransportSession) n.onTransportSession(d); else if (n.setSession) n.setSession(d); }
    else if (ch === 'transport.http.data' || ch === 'transport.http.end' || ch === 'transport.http.error') { if (n.onTransportHttp) n.onTransportHttp(d); }
    else if (ch === 'transport.ws.open' || ch === 'transport.ws.message' || ch === 'transport.ws.close' || ch === 'transport.ws.error') { if (n.onTransportWs) n.onTransportWs(d); }
    else if (ch === 'ownmachine') {
      if (n.onOwnMachine) {
        if (d && d.payload !== undefined) {
          var ev = {}; for (var k in d.payload) ev[k] = d.payload[k]; ev.event = d.event || 'ownmachine.ssh.event';
          n.onOwnMachine(ev);
        } else n.onOwnMachine(d);
      }
    }
    else if (ch === 'file') { if (n.fileEvent) n.fileEvent(d); }
    else if (ch === 'update') { if (n.setUpdate) n.setUpdate(d); }
    else if (ch === 'update_status') { if (n.setUpdateStatus) n.setUpdateStatus(d); }
    else if (ch === 'permissions') { if (n.setPermissions) n.setPermissions(d); }
  } catch (e) { console.warn('[pam] native push failed', e); }
}
window.__pamBridgePush = function(raw) {
  var text = (typeof raw === 'string') ? raw : JSON.stringify(raw);
  if (!window.pamNative) { __pamPendingPushes.push(text); return; }
  __pamDispatchPush(text);
};
window.__pamFlushPushes = function() {
  if (!window.pamNative) return;
  var q = __pamPendingPushes; __pamPendingPushes = [];
  for (var i = 0; i < q.length; i++) __pamDispatchPush(q[i]);
};
window.__PAM_NATIVE__ = __BOOT__;
""".trim()
