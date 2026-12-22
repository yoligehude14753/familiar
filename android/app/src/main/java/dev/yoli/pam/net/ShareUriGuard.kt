// 从别的 App「分享到 Familiar」进来的文件地址先过这一道：Familiar 自己能读自己的私有目录和自己的 provider，
// 恶意 App 可以发一个指向它们的 file:// / content:// 地址，Familiar 读了就当附件自动上传到用户的 Core（登录凭证、日志都在里面）。
// 只认 content://（别人的 provider）和 file://（不在 Familiar 私有目录里的）。纯 Kotlin，调用方把 Uri 拆成字符串传进来。
package dev.yoli.pam.net

import java.io.File

object ShareUriGuard {
    fun allowed(scheme: String?, authority: String?, path: String?, ownPackage: String, privateRoots: List<String>): Boolean = when (scheme?.lowercase()) {
        "content" -> {
            val a = authority?.substringAfterLast('@')?.lowercase().orEmpty()
            a.isNotEmpty() && a != ownPackage.lowercase() && !a.startsWith(ownPackage.lowercase() + ".")
        }
        "file" -> {
            val p = path?.takeIf { it.startsWith("/") }?.let { runCatching { File(it).canonicalPath }.getOrNull() }
            p != null && !p.startsWith("/proc") && privateRoots.none { r ->
                val root = runCatching { File(r).canonicalPath }.getOrDefault(r)
                p == root || p.startsWith("$root/")
            }
        }
        else -> false
    }
}
