// 远程 MCP 服务（飞书、Slack、Notion …）的浏览器登录：整个授权在手机上做，Core 只接收结果、保管令牌并负责续期。
// 为什么放在端上：Core 不在这台手机上，浏览器授权完跳回 127.0.0.1 时只有手机自己收得到；飞书这类服务又只接受回环回调。
// 和 Mac 壳 McpOAuthLogin.swift、sandbox-quantum/switch 的 oauth-flow.ts 同一套：本机 127.0.0.1 随机端口临时监听 /callback，
// 拉起系统浏览器，核对 state 后用授权码换令牌。发现与注册按 MCP 授权规范：401 的 WWW-Authenticate → 受保护资源元数据（RFC 9728）
// → 授权服务器元数据（RFC 8414）→ 动态注册（RFC 7591）→ PKCE（S256）。
// 成功回 login = {tokens, client, metadata, resource_metadata?}，调用方原样交 Core 的 connectors.login_save。
package dev.yoli.pam.ui

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import kotlinx.serialization.json.putJsonArray
import okhttp3.FormBody
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.net.InetAddress
import java.net.ServerSocket
import java.net.SocketTimeoutException
import java.net.URLDecoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.TimeUnit

object McpOAuthLogin {
    /** reason ∈ unsupported / registration / unreachable / denied / timeout / other，和 Mac 壳同一套 */
    class Failure(val reason: String) : Exception(reason)

    sealed class Outcome {
        data class Success(val login: JsonObject) : Outcome()
        data class Failed(val reason: String) : Outcome()
    }

    private const val CALLBACK_PATH = "/callback"
    private const val BROWSER_WAIT_MILLIS = 5 * 60_000L
    private val JSON_MEDIA_TYPE = "application/json".toMediaType()
    private val lenientJson = Json { ignoreUnknownKeys = true }

    suspend fun run(context: Context, baseHttp: OkHttpClient, serverUrl: String): Outcome {
        val server = runCatching { Uri.parse(serverUrl) }.getOrNull()
        if (server == null || server.scheme?.lowercase() != "https") return Outcome.Failed("unsupported")
        val http = baseHttp.newBuilder().callTimeout(20, TimeUnit.SECONDS).followRedirects(true).build()
        return try {
            Outcome.Success(perform(context, http, serverUrl))
        } catch (failure: Failure) {
            Outcome.Failed(failure.reason)
        } catch (error: java.io.IOException) {
            Outcome.Failed("unreachable")
        }
    }

    private suspend fun perform(context: Context, http: OkHttpClient, serverUrl: String): JsonObject = withContext(Dispatchers.IO) {
        val challenge = probeChallenge(http, serverUrl)
        val resourceMetadata = protectedResourceMetadata(http, serverUrl, challenge.resourceMetadataUrl)
        val authorizationServer = (resourceMetadata?.get("authorization_servers") as? JsonArray)
            ?.firstOrNull()?.jsonPrimitive?.contentOrNull ?: origin(serverUrl)
            ?: throw Failure("unsupported")
        val metadata = authorizationServerMetadata(http, authorizationServer) ?: throw Failure("unsupported")
        val authorizationEndpoint = metadata.text("authorization_endpoint") ?: throw Failure("unsupported")
        val tokenEndpoint = metadata.text("token_endpoint")?.takeIf { it.startsWith("https://") } ?: throw Failure("unsupported")

        ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { listener ->
            val redirectUri = "http://127.0.0.1:${listener.localPort}$CALLBACK_PATH"
            val client = registerClient(http, metadata, authorizationServer, redirectUri)
            val clientId = client.text("client_id")?.takeIf { it.isNotEmpty() } ?: throw Failure("registration")

            val verifier = randomUrlSafe(48)
            val state = randomUrlSafe(32)
            val scope = challenge.scope ?: (resourceMetadata?.get("scopes_supported") as? JsonArray)
                ?.mapNotNull { it.jsonPrimitive.contentOrNull }?.joinToString(" ")
            val resource = resourceMetadata?.text("resource")

            val authorizationUrl = Uri.parse(authorizationEndpoint).buildUpon().apply {
                appendQueryParameter("response_type", "code")
                appendQueryParameter("client_id", clientId)
                appendQueryParameter("redirect_uri", redirectUri)
                appendQueryParameter("state", state)
                appendQueryParameter("code_challenge", codeChallenge(verifier))
                appendQueryParameter("code_challenge_method", "S256")
                if (!scope.isNullOrEmpty()) {
                    appendQueryParameter("scope", scope)
                    if (scope.split(" ").contains("offline_access")) appendQueryParameter("prompt", "consent")
                }
                if (resource != null) appendQueryParameter("resource", resource)
            }.build()

            val opened = runCatching {
                context.startActivity(Intent(Intent.ACTION_VIEW, authorizationUrl).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }.isSuccess
            if (!opened) throw Failure("other")

            val returned = withTimeoutOrNull(BROWSER_WAIT_MILLIS) { awaitCallback(listener) } ?: throw Failure("timeout")
            if (returned.containsKey("error")) throw Failure("denied")
            val code = returned["code"]?.takeIf { it.isNotEmpty() } ?: throw Failure("other")
            if (returned["state"] != state) throw Failure("other")

            val tokens = exchangeCode(http, code, verifier, client, redirectUri, tokenEndpoint, resource)
            buildJsonObject {
                put("tokens", tokens)
                put("client", client)
                put("metadata", metadata)
                if (resourceMetadata?.text("resource") != null) put("resource_metadata", resourceMetadata)
            }
        }
    }

    // ---------- 发现 ----------

    private data class Challenge(val resourceMetadataUrl: String?, val scope: String?)

    /** 不带令牌请求一次 MCP 服务，从 401 的 WWW-Authenticate 里取受保护资源元数据地址和要的权限范围（飞书靠这里给 offline_access） */
    private fun probeChallenge(http: OkHttpClient, serverUrl: String): Challenge {
        val body = """{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"Familiar","version":"1"}}}"""
        val request = Request.Builder().url(serverUrl)
            .header("Accept", "application/json, text/event-stream")
            .post(body.toRequestBody(JSON_MEDIA_TYPE)).build()
        return runCatching {
            http.newCall(request).execute().use { response ->
                val header = response.header("WWW-Authenticate")
                if (response.code != 401 || header == null) Challenge(null, null)
                else Challenge(authParameter(header, "resource_metadata"), authParameter(header, "scope"))
            }
        }.getOrDefault(Challenge(null, null))
    }

    /** WWW-Authenticate 里的一个参数：name="value" 或 name=value */
    fun authParameter(header: String, name: String): String? {
        val match = Regex("(?:^|[\\s,])${Regex.escape(name)}=(?:\"([^\"]*)\"|([^\\s,]+))").find(header) ?: return null
        return match.groupValues[1].ifEmpty { match.groupValues[2] }.ifEmpty { null }
    }

    private fun protectedResourceMetadata(http: OkHttpClient, serverUrl: String, advertised: String?): JsonObject? {
        val candidates = listOfNotNull(advertised, wellKnownUrl(serverUrl, "oauth-protected-resource"),
            origin(serverUrl)?.let { wellKnownUrl(it, "oauth-protected-resource") })
        return candidates.firstNotNullOfOrNull { url -> getJson(http, url)?.takeIf { it["authorization_servers"] is JsonArray } }
    }

    /** RFC 8414 / OIDC：路径插在 /.well-known/ 后面，再试拼在后面的老写法；有路径的授权服务器最后退回根上的元数据 */
    private fun authorizationServerMetadata(http: OkHttpClient, issuer: String): JsonObject? {
        val candidates = mutableListOf(wellKnownUrl(issuer, "oauth-authorization-server"), wellKnownUrl(issuer, "openid-configuration"))
        if (trimmedPath(issuer).isNotEmpty()) {
            candidates.add(issuer.trimEnd('/') + "/.well-known/openid-configuration")
            origin(issuer)?.let { candidates.add(wellKnownUrl(it, "oauth-authorization-server")) }
        }
        return candidates.filterNotNull().firstNotNullOfOrNull { url ->
            getJson(http, url)?.takeIf { it.text("authorization_endpoint") != null && it.text("token_endpoint") != null }
        }
    }

    // ---------- 注册与换令牌 ----------

    private fun registerClient(http: OkHttpClient, metadata: JsonObject, authorizationServer: String, redirectUri: String): JsonObject {
        val registrationEndpoint = metadata.text("registration_endpoint")
            ?: origin(authorizationServer)?.let { "$it/register" } ?: throw Failure("registration")
        val body = buildJsonObject {
            putJsonArray("redirect_uris") { add(JsonPrimitive(redirectUri)) }
            put("client_name", "Familiar")
            putJsonArray("grant_types") { add(JsonPrimitive("authorization_code")); add(JsonPrimitive("refresh_token")) }
            putJsonArray("response_types") { add(JsonPrimitive("code")) }
            put("token_endpoint_auth_method", "none")
        }
        val request = Request.Builder().url(registrationEndpoint).header("Accept", "application/json")
            .post(body.toString().toRequestBody(JSON_MEDIA_TYPE)).build()
        http.newCall(request).execute().use { response ->
            if (response.code !in 200..201) throw Failure("registration")
            return parseObject(response.body?.string()) ?: throw Failure("registration")
        }
    }

    private fun exchangeCode(http: OkHttpClient, code: String, verifier: String, client: JsonObject, redirectUri: String,
                             tokenEndpoint: String, resource: String?): JsonObject {
        val clientId = client.text("client_id").orEmpty()
        val form = FormBody.Builder()
            .add("grant_type", "authorization_code").add("code", code).add("redirect_uri", redirectUri)
            .add("client_id", clientId).add("code_verifier", verifier)
        if (resource != null) form.add("resource", resource)
        val request = Request.Builder().url(tokenEndpoint).header("Accept", "application/json")
        val secret = client.text("client_secret")
        if (!secret.isNullOrEmpty()) {
            if (client.text("token_endpoint_auth_method") == "client_secret_basic") {
                val credentials = "${Uri.encode(clientId)}:${Uri.encode(secret)}"
                request.header("Authorization", "Basic " + Base64.encodeToString(credentials.toByteArray(), Base64.NO_WRAP))
            } else {
                form.add("client_secret", secret)
            }
        }
        http.newCall(request.post(form.build()).build()).execute().use { response ->
            val tokens = if (response.code == 200) parseObject(response.body?.string()) else null
            if (tokens?.text("access_token").isNullOrEmpty()) throw Failure("other")
            return tokens!!
        }
    }

    // ---------- 本机回调 ----------

    /** 等浏览器跳回 http://127.0.0.1:<端口>/callback，回一页「可以关掉了」；别的路径一律 404、继续等 */
    private suspend fun awaitCallback(listener: ServerSocket): Map<String, String> = withContext(Dispatchers.IO) {
        listener.soTimeout = 1_000
        var received: Map<String, String>? = null
        while (received == null) {
            kotlinx.coroutines.yield()
            val socket = try { listener.accept() } catch (timeout: SocketTimeoutException) { continue }
            received = socket.use { connection ->
                connection.soTimeout = 10_000
                val requestLine = connection.getInputStream().bufferedReader().readLine().orEmpty()
                val target = requestLine.split(" ").getOrNull(1).orEmpty()
                val path = target.substringBefore('?')
                if (!requestLine.startsWith("GET ") || path != CALLBACK_PATH) {
                    writeResponse(connection, "404 Not Found", "")
                    return@use null
                }
                val parameters = target.substringAfter('?', "").split('&').filter { it.isNotEmpty() }.associate { pair ->
                    URLDecoder.decode(pair.substringBefore('='), "UTF-8") to URLDecoder.decode(pair.substringAfter('=', ""), "UTF-8")
                }
                val succeeded = !parameters.containsKey("error") && parameters.containsKey("code")
                writeResponse(connection, "200 OK", callbackPage(succeeded))
                parameters
            }
        }
        received ?: emptyMap()
    }

    private fun writeResponse(connection: java.net.Socket, status: String, body: String) {
        val payload = body.toByteArray(Charsets.UTF_8)
        val head = "HTTP/1.1 $status\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: ${payload.size}\r\n" +
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
        connection.getOutputStream().apply { write(head.toByteArray()); write(payload); flush() }
    }

    private fun callbackPage(succeeded: Boolean): String {
        val english = dev.yoli.pam.BuildConfig.FLAVOR == "global"
        val title = when {
            succeeded && english -> "Signed in"
            succeeded -> "登录完成"
            english -> "Couldn't sign in"
            else -> "没能登录"
        }
        val note = when {
            succeeded && english -> "You can close this page and go back to Familiar."
            succeeded -> "可以关掉这个页面，回到 Familiar 继续。"
            english -> "The service didn't grant access. Go back to Familiar and try again."
            else -> "这个服务没有授权成功，可以回到 Familiar 再试一次。"
        }
        return "<!doctype html><html><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">" +
            "<title>$title</title><style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;" +
            "background:#fffaf2;color:#49250f;font:16px/1.6 sans-serif}main{max-width:22rem;padding:2rem;text-align:center}" +
            "h1{margin:0 0 .75rem;font-size:1.25rem}p{margin:0;color:#70513e}</style></head>" +
            "<body><main><h1>$title</h1><p>$note</p></main></body></html>"
    }

    // ---------- 工具 ----------

    private fun getJson(http: OkHttpClient, url: String): JsonObject? = runCatching {
        http.newCall(Request.Builder().url(url).header("Accept", "application/json").get().build()).execute().use { response ->
            if (response.code == 200) parseObject(response.body?.string()) else null
        }
    }.getOrNull()

    private fun parseObject(text: String?): JsonObject? =
        text?.let { runCatching { lenientJson.parseToJsonElement(it) as? JsonObject }.getOrNull() }

    private fun JsonObject.text(key: String): String? = (this[key] as? JsonPrimitive)?.contentOrNull

    fun origin(url: String): String? {
        val uri = runCatching { Uri.parse(url) }.getOrNull() ?: return null
        val scheme = uri.scheme ?: return null
        val authority = uri.encodedAuthority ?: return null
        return "$scheme://$authority"
    }

    private fun trimmedPath(url: String): String = (Uri.parse(url).encodedPath ?: "").trimEnd('/')

    /** https://host/path → https://host/.well-known/<suffix>/path */
    fun wellKnownUrl(base: String, suffix: String): String? = origin(base)?.let { "$it/.well-known/$suffix${trimmedPath(base)}" }

    private fun randomUrlSafe(byteCount: Int): String {
        val bytes = ByteArray(byteCount).also { SecureRandom().nextBytes(it) }
        return Base64.encodeToString(bytes, Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP)
    }

    private fun codeChallenge(verifier: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray(Charsets.US_ASCII))
        return Base64.encodeToString(digest, Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP)
    }
}
