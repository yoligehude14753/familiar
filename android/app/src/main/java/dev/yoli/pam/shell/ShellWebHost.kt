// Android Option A 主壳：唯一主界面是 React WebView（web/dist 经 syncWebAssets 打进 assets，由 WebAssetLoader 挂在
// https://appassets.androidplatform.net/）。Kotlin 保留薄原生层：FGS、Graph/CoreClient、NodeExecutor、phone 自动化、
// 权限 / 应用锁 / 通知 / 文件落地 / SSH OwnMachine；旧的 Compose Chat/Settings 不再从 MainActivity 路由。
package dev.yoli.pam.shell

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Handler
import android.os.Looper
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
import dev.yoli.pam.ui.OpenRequest
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.put
import java.io.ByteArrayInputStream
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

private suspend fun clearWebStorageInWebView(webView: WebView): Boolean = suspendCancellableCoroutine { cont ->
    webView.post {
        val js = "(function(){try{" +
            "var rm=['pam.boot.v1','pam.main_session','pam.session','pam.first_send','pam.memory.from','pam.memory.search_q','pam.search_back','pam.settings.page','pam.open_agent_panel','pam.newside.prefill','pam.newgroup','pam.router.session'];" +
            "for(var i=0;i<rm.length;i++){if(rm[i]!=='pam.participant.v1'){try{localStorage.removeItem(rm[i])}catch(e){}}}" +
            "try{var keys=[];for(var j=0;j<localStorage.length;j++){var k=localStorage.key(j);if(k&&(k.indexOf('pam.draft.')===0||k.indexOf('pam.memory.draft.')===0))keys.push(k);}for(var m=0;m<keys.length;m++){try{localStorage.removeItem(keys[m])}catch(e){}}}catch(e){}" +
            "return localStorage.getItem('pam.boot.v1')===null;" +
            "}catch(e){return false}})()"
        webView.evaluateJavascript(js) { value ->
            try {
                CookieManager.getInstance().removeAllCookies(null)
                CookieManager.getInstance().flush()
                webView.clearCache(true)
                webView.clearHistory()
            } catch (_: RuntimeException) {
                // WebView 已销毁等边界情况：本地存储已清
            }
            if (cont.isActive) cont.resume(value == "true")
        }
    }
}

@Composable
fun ShellWebHost(
    modifier: Modifier = Modifier,
    firstOpen: Boolean = false,
    openRequests: StateFlow<OpenRequest?>? = null,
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
            bootCacheClearer = { webViewRef.get()?.let { clearWebStorageInWebView(it) } ?: false },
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
                    mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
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
                        // data:/blob:/javascript:/file:/content:/about: 与任何子帧离开壳源一律拦下
                        if (!request.isForMainFrame) return true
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
