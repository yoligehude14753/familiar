// Option A shell routing + WebView hosting static invariants, and pure platform logic tests.
package dev.yoli.pam.shell

import dev.yoli.pam.ota.Updater
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class WebShellHostTest {
    private fun src(rel: String): String {
        val candidates = listOf(File("src/$rel"), File("app/src/$rel"), File("android/app/src/$rel"))
        return candidates.firstOrNull { it.isFile }?.readText() ?: error("missing source $rel")
    }

    private fun projectFile(rel: String): File {
        val candidates = listOf(File(rel), File("../$rel"), File("../../$rel"), File("android/app/$rel"))
        return candidates.firstOrNull { it.isFile } ?: error("missing $rel")
    }

    @Test fun mainActivityRoutesFirstOpenAndMainToUnifiedWebShell() {
        val a = src("main/java/dev/yoli/pam/MainActivity.kt")
        assertTrue("MainActivity renders ShellWebHost for FirstOpen", "Route.FirstOpen -> ShellWebHost(firstOpen = true" in a)
        assertTrue("MainActivity renders ShellWebHost for Main", "ShellWebHost(firstOpen = false" in a)
        assertFalse("MainScaffold no longer routed", "MainScaffold(" in a)
        assertFalse("native FirstOpenScreen no longer routed", "FirstOpenScreen(" in a)
        assertFalse("native ChatScreen not constructed by MainActivity", "ChatScreen(" in a)
        assertFalse("native SettingsScreen not constructed by MainActivity", "SettingsScreen(" in a)
        // 薄原生层保留：FGS 连接与通知/深链处理 + 权限/应用锁覆盖仍在
        assertTrue("CoreClient start kept", "g.client.start()" in a)
        assertTrue("FGS start kept", "CoreService.start(this)" in a)
        assertTrue("notification/deep link handling kept", "private fun handleIntent(" in a)
        assertTrue("app lock overlay kept", "AppLockGate" in a)
        assertTrue("permission ask host kept", "NodeAskHost()" in a)
    }

    @Test fun legacyMainScaffoldIsDeprecatedAndUnroutedAndAppDoesNotConstructIt() {
        val scaffold = src("main/java/dev/yoli/pam/ui/MainScaffold.kt")
        assertTrue("MainScaffold marked @Deprecated", "@Deprecated(" in scaffold)
        val app = src("main/java/dev/yoli/pam/App.kt")
        assertFalse("App does not construct MainScaffold", "MainScaffold(" in app)
        assertFalse("App does not construct ChatScreen", "ChatScreen(" in app)
        assertFalse("App does not construct SettingsScreen", "SettingsScreen(" in app)
        // phone 自动化层保留
        val node = src("main/java/dev/yoli/pam/node/NodeExecutor.kt")
        assertTrue("NodeExecutor remains", node.isNotBlank() && "class NodeExecutor" in node)
    }

    @Test fun gradleSyncWebAssetsStagesDistAndIsFlavorAware() {
        val g = projectFile("app/build.gradle.kts").readText()
        assertTrue("syncWebAssets task registered", "syncWebAssets" in g)
        assertTrue("cn stages web/dist", "web/dist" in g)
        assertTrue("global stages web/dist-en", "web/dist-en" in g)
        assertTrue("nogroup variant supported", "nogroup" in g)
        assertTrue("wired into generated assets", "generated/webAssets" in g)
        assertTrue("flavor assets wired", "getByName(\"cn\").assets.srcDir" in g && "getByName(\"global\").assets.srcDir" in g)
        assertTrue("graceful when web dist omitted", "不存在，跳过" in g)
        assertTrue("validates index.html", "index.html" in g && "version.json" in g)
    }

    @Test fun webShellHostUsesAssetLoaderAndJsBridgeShim() {
        val host = src("main/java/dev/yoli/pam/shell/ShellWebHost.kt")
        assertTrue("PamWebViewBridge JavascriptInterface", "class PamWebViewBridge" in host && "@JavascriptInterface" in host)
        assertTrue("injects bridge shim", "PamAndroidBridge" in host && "__pamBridgeReply" in host && "__pamBridgePush" in host)
        assertTrue("installs webkit message handler shim", "window.webkit.messageHandlers.pam" in host)
        assertTrue("injects __PAM_NATIVE__", "window.__PAM_NATIVE__" in host)
        assertTrue("push dispatches transport callbacks", "onTransportEvent" in host && "onTransportState" in host && "onTransportHello" in host)
        assertTrue("push dispatches ownmachine/file", "'ownmachine'" in host && "onOwnMachine" in host && "'file'" in host)
        assertTrue("loads appassets entry", "WebAssetServer.ENTRY_URL" in host)
        val assets = src("main/java/dev/yoli/pam/shell/WebAssetServer.kt")
        assertTrue("WebViewAssetLoader used", "WebViewAssetLoader" in assets)
        assertTrue("appassets domain", "appassets.androidplatform.net" in assets)
        assertTrue("boot cache key clears in webview", "pam.boot.v1" in host)
    }

    @Test fun updateStatusMappingCoversStatesAndInstallFailures() {
        assertEquals("idle", ShellPlatformLogic.updateStatus(Updater.Check.Idle, Updater.State.None).jStr("state"))
        assertEquals("checking", ShellPlatformLogic.updateStatus(Updater.Check.Checking, Updater.State.None).jStr("state"))
        assertEquals("latest", ShellPlatformLogic.updateStatus(Updater.Check.Latest, Updater.State.None).jStr("state"))
        assertEquals("downloading:1.2.3", ShellPlatformLogic.updateStatus(Updater.Check.Downloading("1.2.3", 40), Updater.State.None).let { it.jStr("state") + ":" + it.jStr("version") })
        assertEquals("failed", ShellPlatformLogic.updateStatus(Updater.Check.Failed, Updater.State.None).jStr("state"))
        assertEquals("off", ShellPlatformLogic.updateStatus(Updater.Check.Off("no_channel"), Updater.State.None).jStr("state"))
        val failed = ShellPlatformLogic.updateStatus(Updater.Check.InstallFailed(Updater.InstallError.Conflict), Updater.State.None)
        assertEquals("install_failed", failed.jStr("state"))
        assertEquals("conflict", failed.jStr("reason"))
        assertEquals("disabled", ShellPlatformLogic.updateStatus(Updater.Check.Off("disabled"), Updater.State.None).jStr("reason"))
        val newer = ShellPlatformLogic.updateStatus(Updater.Check.NewerInstalled("1.0", "0.9"), Updater.State.None)
        assertEquals("newer_installed", newer.jStr("state"))
        assertEquals("1.0", newer.jStr("installed"))
        assertEquals("0.9", newer.jStr("latest"))
    }

    @Test fun legacyScreensCompilationFixturesRemainButNoEntryFromMain() {
        // 向导/聊天源扫描测试依赖旧 Compose 文件仍编译（Wave 6 才删），但 MainActivity 已不引用
        assertTrue(File(listOf(File("src/main/java/dev/yoli/pam/ui/ChatScreen.kt"), File("app/src/main/java/dev/yoli/pam/ui/ChatScreen.kt")).first { it.isFile }.path).isFile)
        assertTrue(File(listOf(File("src/main/java/dev/yoli/pam/ui/SettingsScreen.kt"), File("app/src/main/java/dev/yoli/pam/ui/SettingsScreen.kt")).first { it.isFile }.path).isFile)
    }

    @Test fun webViewOriginIsolationAndBridgeHardening() {
        val host = src("main/java/dev/yoli/pam/shell/ShellWebHost.kt")
        val security = src("main/java/dev/yoli/pam/shell/ShellWebSecurity.kt")
        val platform = src("main/java/dev/yoli/pam/shell/PlatformBridge.kt")
        val assets = src("main/java/dev/yoli/pam/shell/WebAssetServer.kt")
        assertTrue("混合内容按绑定 Core 兼容放行", "MIXED_CONTENT_COMPATIBILITY_MODE" in host)
        assertFalse("不得保留 NEVER_ALLOW 挡掉 LAN Core 媒体", "MIXED_CONTENT_NEVER_ALLOW" in host)
        assertFalse("不得保留 ALWAYS_ALLOW 混合内容", "MIXED_CONTENT_ALWAYS_ALLOW" in host)
        assertTrue("优先用 WebMessageListener 限定源", "WebViewCompat.addWebMessageListener" in host && "ShellWebSecurity.ORIGIN" in host)
        assertTrue("校验 sourceOrigin / main frame", "isTrustedOrigin(sourceOrigin.toString())" in host && "isMainFrame" in host)
        assertTrue("JS shim 校验同源且非 iframe", "window.top === window" in host && "window.location.origin === ORIGIN" in host)
        assertTrue("拒绝远程子资源/远程 iframe", "blockedResponse()" in host && "isProxyableCoreUrl" in host)
        assertTrue("放行 B 站播放器子帧与资源", "isBilibiliPlayerUrl" in host && "isBilibiliResourceUrl" in host)
        assertTrue("只允许壳源主帧导航、外部仅安全 http(s)/mailto", "isSafeExternalUrl" in platform && "isSafeExternalUrl" in host)
        assertTrue("权限请求校验 origin 且支持摄像头/麦克风", "isTrustedOrigin(request.origin?.toString())" in host && "RESOURCE_VIDEO_CAPTURE" in host)
        assertTrue("index.html 带 CSP", "Content-Security-Policy" in assets && "default-src 'self'" in assets)
        assertTrue("CSP 补 blob: 与 B 站播放器", "frame-src 'self' blob:" in assets && "https://player.bilibili.com" in assets)
        assertTrue("安全逻辑只认 appassets https 源", "https://\$HOST" in security && "isTrustedShellUrl" in security)
        assertTrue("外部打开拒绝令牌", "carriesCredential" in security && "isSafeExternalUrl" in platform)
    }

    @Test fun transportLifecycleReplaysAndRefreshesBootstrap() {
        val host = src("main/java/dev/yoli/pam/shell/ShellWebHost.kt")
        val bridge = src("main/java/dev/yoli/pam/shell/NativeTransportBridge.kt")
        assertTrue("会话变更触发 bootstrap 重建", "onSessionChanged = { updateBootstrapRef.get()() }" in host)
        assertTrue("logout 清空旧 bootstrap", "assetServer.bootstrapScript = \"\"" in host)
        assertTrue("页面 ready 前缓冲推送", "pushQueue" in host && "flushPendingPushes" in host && "pageReadyRef" in host)
        assertTrue("页面 ready 重放当前连接", "transport.replayCurrentConnection()" in host)
        assertTrue("WebView 按 safeDrawing 留白", "windowInsetsPadding(WindowInsets.safeDrawing)" in host)
        assertTrue("lastHello 只在 connected 态有效，离开已连接态即清空且 start/replay 不重放旧 hello",
            "if (!isConnectedState(initial)) lastHello = null" in bridge &&
            "if (!isConnectedState(state)) lastHello = null" in bridge &&
            "if (!isConnectedState(st)) return" in bridge &&
            "if (!isConnectedState(host.statusSnapshot())) {" in bridge &&
            "lastHello = null" in bridge &&
            "if (isConnectedState(st)) lastHello?.let { pushHello(it) }" in bridge)
        assertTrue("事件环在 stop/clear 清空", "clearEventRing()" in bridge)
        assertTrue("事件环跨 Core 切换清空", "beforeBase != afterBase || beforeHost != afterHost" in bridge)
        assertTrue("候选登录不提前推送 session", "__pending_auth" in bridge && "if (!pending) pushSession(session)" in bridge)
        assertTrue("候选登录暂存完整凭据、session.save 确认后再提交", "pendingAuth = full" in bridge && "usingPending" in bridge &&
            "fn pendingMatches" !in bridge && "GraphTransportHost.pendingMatches" in bridge)
        assertTrue("换机提交后丢弃旧连接并重连", "coreChanged" in bridge && "graph.client.reconnectNow(user = true)" in bridge)
        assertTrue("跨 Core 不沿用旧 refresh/device_secret", "if (!sameCore) AuthApi.clearTicket()" in bridge)
        assertTrue("hello 透传原始 hello_ok 公开字段，仅剔除 type 与凭据控制面",
            "raw?.forEach { (k, v) -> if (k !in HELLO_PRIVATE_KEYS) put(k, v) }" in bridge &&
            listOf("type", "auth", "refresh_token", "device_secret", "access_token").all { it in bridge })
        val frames = src("main/java/dev/yoli/pam/proto/Frames.kt")
        assertTrue("非控制顶层帧统一透明转成 {event: type, payload: frame, seq: 0}",
            "CONTROL_TYPES" in frames &&
            listOf("hello_ok", "res", "event", "invoke", "invoke.cancel", "error", "ping", "pong", "bye").all { it in frames } &&
            "Frame.Event(type, obj, null, null)" in frames &&
            "\"event\", ev.event" in bridge && "\"payload\", ev.payload" in bridge && "\"seq\", ev.seq ?: 0L" in bridge)
        assertTrue("WebView 媒体代理走原生", "proxyCoreRequest" in bridge && "proxyResponseFrom" in host)
        assertTrue("WS 失败推 transport.ws.error", "\"transport.ws.error\"" in bridge)
        assertTrue("status 路由按实际连接地址", "actualTransportBase(graph.client.connectedBase, s?.coreUrl)" in bridge)
        assertTrue("auth cancel 可按 id 取消与 25s join 超时", "25_000" in bridge && "msg.jStr(\"id\")" in bridge)
    }

    @Test fun resetFirstOpenAndDeepLinkRoutingWired() {
        val platform = src("main/java/dev/yoli/pam/shell/PlatformBridge.kt")
        val activity = src("main/java/dev/yoli/pam/MainActivity.kt")
        val host = src("main/java/dev/yoli/pam/shell/ShellWebHost.kt")
        assertTrue("first_run 与 firstopen 已接入", "\"first_run\"" in src("main/java/dev/yoli/pam/shell/ShellContract.kt") &&
            "\"firstopen\"" in src("main/java/dev/yoli/pam/shell/ShellContract.kt"))
        assertTrue("reset 清内存票据与隧道", "AuthApi.clearTicket()" in platform && "Tunnel.set(null, null)" in platform)
        assertTrue("reset 走 onResetDevice 回调", "onResetDevice()" in platform && "onResetDevice = { resetActionRef.get()() }" in host)
        assertTrue("MainActivity 传 onShowFirstOpen", "onShowFirstOpen = { route = Route.FirstOpen }" in activity)
        assertTrue("通知路由保留并等 page ready", "ShellWebSecurity.openRequestHash" in host && "pendingOpen" in host && "pam:focus-composer" in host)
        assertTrue("深链加入成功后切主界面", "watchJoinCompletion" in activity && "joinCompleted" in activity)
        assertTrue("reset 清 WebView 存储/cookie/cache", "CookieManager.getInstance().removeAllCookies" in host && "clearCache(true)" in host)
    }

    @Test fun shellSourcesHaveNoBroadCatch() {
        val dir = File("src/main/java/dev/yoli/pam/shell").takeIf { it.isDirectory }
            ?: File("app/src/main/java/dev/yoli/pam/shell").takeIf { it.isDirectory }
            ?: File("android/app/src/main/java/dev/yoli/pam/shell")
        val re = Regex("""\bcatch\s*\(\s*\w+\s*:\s*(?:Throwable|Exception)\b""")
        val hits = dir.listFiles { f -> f.extension == "kt" }.orEmpty().flatMap { f ->
            re.findAll(f.readText()).map { "${f.name}:${it.value}" }
        }
        assertTrue("shell/*.kt 不应再出现宽泛 catch: $hits", hits.isEmpty())
    }

    @Test fun ownMachineSetupClearsPasswordClosureOnReadyCancelFinishAndForget() {
        val setup = src("main/java/dev/yoli/pam/ownmachine/OwnMachineSetup.kt")
        val bridge = src("main/java/dev/yoli/pam/shell/OwnMachineBridge.kt")
        assertTrue("READY 清 lastArgs", "phase = Phase.READY" in setup && "lastArgs = null" in setup)
        assertTrue("取消清 lastArgs", "catch (e: CancellationException)" in setup)
        assertTrue("finish/forgetPending 清 lastArgs", "fun finish(g: Graph)" in setup && "fun forgetPending(g: Graph)" in setup)
        assertTrue("ownmachine.ssh.finish 调 ops.finish()", "\"ownmachine.ssh.finish\" -> reply(ops.finish())" in bridge)
        assertTrue("错误码回归合约", "bad_input" !in bridge && "deprecated" !in bridge && "too_many" in bridge)
    }
}
