// 0.4.0.1 冷启动崩溃：后台服务已把 Core 连上时拉起 App，InspirationViewModel 的 init 同步调 reload()，
// 而 gate 声明在 init 之后还是 null → NullPointerException（3af61ab8d 引入）。
// 这里用真实 CoreClient 连一台假 Core（已 Connected），再构造 ViewModel：构造不能抛。
package dev.yoli.pam.ui

import android.app.Application
import androidx.lifecycle.viewModelScope
import dev.yoli.pam.Graph
import dev.yoli.pam.net.AuthApi
import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.CoreClient
import dev.yoli.pam.net.Credentials
import dev.yoli.pam.proto.Backoff
import dev.yoli.pam.proto.FrameCodec
import dev.yoli.pam.proto.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonObject
import okhttp3.OkHttpClient
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class InspirationColdStartTest {
    private lateinit var server: MockWebServer
    private lateinit var scope: CoroutineScope

    private class Core : WebSocketListener() {
        override fun onMessage(webSocket: WebSocket, text: String) {
            when ((FrameCodec.json.parseToJsonElement(text) as JsonObject).str("type")) {
                "hello" -> webSocket.send("""{"type":"hello_ok","core_id":"heyi","seq":1}""")
                "ping" -> webSocket.send("""{"type":"pong"}""")
            }
        }
        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {}
    }

    @Before fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher()) // 等同 Main.immediate：launch 在构造里就地执行
        server = MockWebServer().also { it.start() }
        scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        ModuleStore.resetForTest(null)
    }

    @After fun tearDown() {
        scope.cancel(); runCatching { server.close() }
        ModuleStore.resetForTest(null)
        Dispatchers.resetMain()
    }

    /** 只塞 InspirationViewModel 构造会碰的两个字段（app、client），不拉起整个 Graph */
    private fun graphWith(client: CoreClient): Graph {
        val uc = Class.forName("sun.misc.Unsafe") // 编译期看不到 sun.misc（android.jar），走反射
        val unsafe = uc.getDeclaredField("theUnsafe").apply { isAccessible = true }.get(null)
        val g = uc.getMethod("allocateInstance", Class::class.java).invoke(unsafe, Graph::class.java) as Graph
        fun set(name: String, v: Any) = Graph::class.java.getDeclaredField(name).apply { isAccessible = true }.set(g, v)
        set("app", Application()); set("client", client)
        return g
    }

    @Test fun constructingWhileAlreadyConnectedDoesNotCrash() = runBlocking {
        server.enqueue(MockResponse().withWebSocketUpgrade(Core()))
        val base = AuthApi.normalize(server.url("/").toString())
        val client = CoreClient(OkHttpClient(), scope, credentials = {
            Credentials(server.url("/v1/ws").toString().replace("http", "ws"), "tok", "node-1", base = base)
        }, refreshAuth = { false }, seqStore = object : CoreClient.SeqStore { override var lastSeq: Long = 0 },
            backoff = Backoff(initialMs = 50, maxMs = 200))
        client.start()
        withTimeout(10_000) { client.state.first { it is ConnState.Connected } } // 后台服务先连上了
        ModuleStore.replace(FrameCodec.json.parseToJsonElement("""{"inspiration":{"enabled":true}}""") as JsonObject) // reload 只在灵感模块开着时才往下走

        // viewModelScope 里没接住的异常不会抛给构造方，而是交给线程的未捕获异常处理器（真机上就是进程崩溃）：这里截下来
        val crashes = java.util.concurrent.CopyOnWriteArrayList<Throwable>()
        val t = Thread.currentThread(); val old = t.uncaughtExceptionHandler
        t.uncaughtExceptionHandler = Thread.UncaughtExceptionHandler { _, e -> crashes += e }
        try {
            val vm = InspirationViewModel(graphWith(client)) // 修复前：init → reload() 读到 null 的 gate，NullPointerException
            assertTrue(ModuleStore.state.value.inspirationOn)
            vm.viewModelScope.cancel()
        } finally { t.uncaughtExceptionHandler = old; client.stop() }
        assertTrue("构造 InspirationViewModel 时崩了：$crashes", crashes.isEmpty())
    }
}
