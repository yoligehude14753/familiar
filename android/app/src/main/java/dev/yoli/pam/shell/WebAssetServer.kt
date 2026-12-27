// WebView 资源服务器：把打包进 APK 的 web/dist（syncWebAssets 按渠道 staging）经 WebViewAssetLoader
// 挂在 https://appassets.androidplatform.net/（安全上下文，getUserMedia/ServiceWorker 语义正常）。
// index.html 在返回前注入统一的 JS 桥 shim（window.webkit.messageHandlers.pam.postMessage → Promise +
// window.__pamBridgeReply / __pamBridgePush + window.__PAM_NATIVE__），保证在 bundle 执行前就绪。
package dev.yoli.pam.shell

import android.content.Context
import android.net.Uri
import android.webkit.WebResourceResponse
import androidx.webkit.WebViewAssetLoader
import java.io.ByteArrayInputStream
import java.io.InputStream

class WebAssetServer(private val context: Context) {
    /** 由 ShellWebHost 在加载前更新（firstOpen / session 注入）。 */
    @Volatile var bootstrapScript: String = ""

    private val loader: WebViewAssetLoader = WebViewAssetLoader.Builder()
        .setDomain(DOMAIN)
        .addPathHandler("/", ::handlePath)
        .build()

    fun shouldInterceptRequest(uri: Uri): WebResourceResponse? = loader.shouldInterceptRequest(uri)

    private fun handlePath(path: String): WebResourceResponse? {
        val clean = path.substringBefore('?').substringBefore('#').trimStart('/').let {
            if (it.isEmpty() || it.endsWith('/')) it + "index.html" else it
        }
        if (clean.split('/').any { it == ".." || it.isEmpty() }) return null
        val assetPath = if (clean == "index.html" || clean == "" ) "index.html" else clean
        val stream: InputStream = try {
            context.assets.open(assetPath)
        } catch (_: java.io.IOException) {
            return null
        }
        val mime = mimeOf(assetPath)
        val encoding = if (mime.startsWith("text/") || mime == "application/javascript" || mime == "application/json" ||
            mime == "image/svg+xml" || mime == "application/manifest+json") "utf-8" else null
        if (assetPath == "index.html") {
            val html = stream.use { it.readBytes().toString(Charsets.UTF_8) }
            val injected = injectBeforeScripts(html, bootstrapScript)
            return WebResourceResponse(
                "text/html", "utf-8", 200, "OK",
                mapOf(
                    "Cache-Control" to "no-cache",
                    "Content-Security-Policy" to CSP,
                    "X-Content-Type-Options" to "nosniff",
                ),
                ByteArrayInputStream(injected.toByteArray(Charsets.UTF_8)),
            )
        }
        val headers = mapOf("Cache-Control" to if (assetPath.startsWith("assets/")) "public, max-age=31536000, immutable" else "no-cache")
        return WebResourceResponse(mime, encoding, 200, "OK", headers, stream)
    }

    private fun injectBeforeScripts(html: String, script: String): String {
        if (script.isBlank()) return html
        val tag = "<script>" + script.replace(Regex("(?i)</script"), "<\\/script") + "</script>"
        val lower = html.lowercase()
        val head = lower.indexOf("<head>")
        if (head >= 0) {
            val insertAt = head + "<head>".length
            return html.substring(0, insertAt) + tag + html.substring(insertAt)
        }
        return tag + html
    }

    companion object {
        const val DOMAIN = "appassets.androidplatform.net"
        const val ENTRY_URL = "https://$DOMAIN/index.html"
        /** 只允许壳源自身脚本/样式，禁止 object/base/form；Core 媒体/iframe 只允许 http(s) 且由 shouldInterceptRequest 白名单代理。 */
        const val CSP = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; " +
            "img-src 'self' data: blob: https: http:; media-src 'self' data: blob: https: http:; " +
            "font-src 'self' data:; connect-src 'self' https: http:; frame-src 'self' https: http:; " +
            "worker-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"

        fun mimeOf(name: String): String = when (name.substringAfterLast('.', "").lowercase()) {
            "html", "htm" -> "text/html"
            "js", "mjs" -> "application/javascript"
            "css" -> "text/css"
            "json" -> "application/json"
            "map" -> "application/json"
            "svg" -> "image/svg+xml"
            "png" -> "image/png"
            "jpg", "jpeg" -> "image/jpeg"
            "webp" -> "image/webp"
            "gif" -> "image/gif"
            "ico" -> "image/x-icon"
            "wasm" -> "application/wasm"
            "woff" -> "font/woff"
            "woff2" -> "font/woff2"
            "ttf" -> "font/ttf"
            "mp3" -> "audio/mpeg"
            "wav" -> "audio/wav"
            "mp4" -> "video/mp4"
            "webm" -> "video/webm"
            "txt" -> "text/plain"
            "xml" -> "application/xml"
            "webmanifest", "manifest" -> "application/manifest+json"
            else -> "application/octet-stream"
        }
    }
}
