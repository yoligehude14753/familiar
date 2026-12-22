// 首屏缓存：聊天页、目标页这类「进去就要看到东西」的数据，上次拉到的那份存在本机，下次进来先画它、后台再刷新。
// 起因（2026-11-16 V3/V7 录屏）：启动后聊天页一直是灰骨架（要等连接握手 + sessions.list + chat.history 串行走完），进「目标」页又骨架约 5 秒；
// 两处每次都从空开始，哪怕十分钟前刚看过。
//
// 规则：
// - 按「这台 Familiar + 这个主人」分开存（scope = hostId|ownerId）：换 Familiar、换账号读不到上一个人的；登出 / 换 Familiar / 清会话时 clear() 全删。
// - 放 cacheDir：不进系统备份，用户在系统设置里「清除缓存」也只是回到没缓存的样子。
// - 读是同步的（首帧前就要）：内存里有直接给，没有读一次小文件；单份上限 MAX_BYTES，超了不存。写在后台线程，写失败静默。
// - 缓存只是「先画一帧」，从不当作真相：画出来以后一定会重新拉，拉到就覆盖；拉失败时旧内容留着（不比空白差）。
package dev.yoli.pam.net

import android.content.Context
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors

class ViewCache(private val dir: File, private val scopeOf: () -> String?) {
    constructor(ctx: Context, scopeOf: () -> String?) : this(File(ctx.cacheDir, DIR), scopeOf)

    private val mem = ConcurrentHashMap<String, String>()
    private val io = Executors.newSingleThreadExecutor { r -> Thread(r, "view-cache").apply { isDaemon = true } }

    /** 当前登录的这份缓存的归属；还没登录（没有会话）时为 null，读写都当不存在 */
    private fun scope(): String? = scopeOf()?.takeIf { it.isNotBlank() }

    fun get(key: String): String? {
        val sc = scope() ?: return null
        val mk = memKey(sc, key)
        mem[mk]?.let { return it }
        val f = file(sc, key)
        val text = runCatching { if (f.isFile && f.length() <= MAX_BYTES) f.readText() else null }.getOrNull() ?: return null
        mem[mk] = text
        return text
    }

    fun put(key: String, json: String) {
        val sc = scope() ?: return
        if (json.length > MAX_BYTES) { remove(key); return }
        val mk = memKey(sc, key)
        if (mem[mk] == json) return
        mem[mk] = json
        val f = file(sc, key)
        io.execute {
            runCatching {
                f.parentFile?.mkdirs()
                val tmp = File(f.parentFile, f.name + ".tmp")
                tmp.writeText(json)
                if (!tmp.renameTo(f)) { f.delete(); tmp.renameTo(f) }
            }
        }
    }

    fun remove(key: String) {
        val sc = scope() ?: return
        mem.remove(memKey(sc, key))
        val f = file(sc, key)
        io.execute { runCatching { f.delete() } }
    }

    /** 登出 / 换 Familiar / 清会话：全部删掉（所有 scope 的都删，不只当前这份） */
    fun clear() {
        mem.clear()
        io.execute { runCatching { dir.deleteRecursively() } }
    }

    /** 等排队的写盘 / 删除做完（单测用） */
    internal fun flush() { io.submit {}.get() }

    private fun memKey(scope: String, key: String) = "$scope\u0000$key"
    private fun file(scope: String, key: String) = File(dir, "${sha(scope)}_${key.replace(Regex("[^A-Za-z0-9._-]"), "_")}.json")

    private fun sha(s: String) = MessageDigest.getInstance("SHA-256").digest(s.toByteArray()).take(8).joinToString("") { "%02x".format(it) }

    companion object {
        private const val DIR = "view_cache"
        /** 单份上限：一页聊天历史（30 条，带过程）也远小于它；再大说明里面是大块内容，不值得先画 */
        const val MAX_BYTES = 1_500_000

        /** 缓存归属：这台 Familiar（hostId，老 Core 没有就空）+ 这个主人；换了任何一个都读不到旧的 */
        fun scopeOf(hostId: String, ownerId: String): String? =
            if (hostId.isBlank() && ownerId.isBlank()) null else "$hostId|$ownerId"

        // 缓存键（一处登记，避免各屏各写各的）
        const val CHAT_MAIN = "chat.history.main"
        /** 目标页首屏：goals.list 第一页（lite，每页 50）；其余页在后台取，不进缓存 */
        const val GOALS_P1 = "goals.list.lite.p1"
        const val GOAL_GROUPS = "goals.groups"
        const val GOALS_SYSTEM = "goals.system"
        const val TASKS = "tasks.list"
        /** 设置根页的行清单（settings.rows）：上次拉到的先画第一帧 */
        const val SETTINGS_ROWS = "settings.rows"
    }
}
