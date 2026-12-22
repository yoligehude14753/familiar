// 哪些 App 的节点树读不全，接着使用现有截图路由。
package dev.yoli.pam.hands.vision

/** 节点树读不到字、要看截图的 App：这个进程里记着（[shared]），下次（包括接着做的那一件）在这个 App 上读到稀疏的屏就直接换截图，不先调模型试节点树。 */
class ShotFirst {
    companion object {
        const val TTL_MS = 6 * 3_600_000L
        val shared = ShotFirst()
    }

    private val seen = HashMap<String, Long>()

    @Synchronized fun mark(pkg: String?, now: Long = System.currentTimeMillis()) {
        if (!pkg.isNullOrBlank()) seen[pkg] = now
    }

    @Synchronized fun known(pkg: String?, now: Long = System.currentTimeMillis()): Boolean {
        val at = pkg?.let { seen[it] } ?: return false
        if (now - at <= TTL_MS) return true
        seen.remove(pkg)
        return false
    }

    @Synchronized fun clear() = seen.clear()
}
