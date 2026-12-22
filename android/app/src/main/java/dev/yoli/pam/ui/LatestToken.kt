// 「只认最新一次」的序号令牌：并发的重拉 / 回写，先发的后回来时不能覆盖后发的结果。
// 用法：val t = tok.next(); 请求…; if (tok.isCurrent(t)) 应用结果。
package dev.yoli.pam.ui

import java.util.concurrent.atomic.AtomicLong

internal class LatestToken {
    private val n = AtomicLong(0)
    fun next(): Long = n.incrementAndGet()
    fun isCurrent(t: Long): Boolean = n.get() == t
}
