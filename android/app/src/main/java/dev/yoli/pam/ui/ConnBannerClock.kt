// 连接横幅的时钟（ui/ConnBanner.kt）：原来每秒 tick++ 把整块 Banner 重排一次，状态没变也重排
// （D2 模拟器 ANR trace：ConnBannerKt$ConnBanner$1$1.invokeSuspend(ConnBanner.kt:53)，主线程 Input dispatching timed out）。
// 横幅真正会变样的时刻只有几个门槛——5 s 静默期结束、30 s 变成「暂时连不上」、300 s 升级期结束——
// 而「有没有网」该由系统推（ConnectivityManager.registerDefaultNetworkCallback），不该每秒问一次。
// 所以这里只回答两件事，都是纯函数（不碰 Android、不取资源，JVM 单测直接跑 ConnBannerClockTest）：
//   1) [connBannerWaited]：这次断线等了多久（只从 CoreClient.downSince 算，不随秒走）
//   2) [connBannerNextWakeMs]：下一次「看得见的变化」还差多少毫秒；null = 时间再走也不变，别定时醒
// [connBannerStage] 是 ConnBanner 早返回链的纯模型：醒来的判据就是「跨过门槛之后档位真的换了」。
package dev.yoli.pam.ui

import dev.yoli.pam.net.ConnState
import dev.yoli.pam.net.Restart

/** 横幅这一刻该长什么样：只由连接状态 / 等了多久 / 连上过没有 / 有没有网 / 计划内重启决定。
 *  与 ui/ConnBanner.kt 里的判断顺序一一对应（Hidden = 整块不显示）。 */
enum class ConnBannerStage {
    /** 不显示：已连接、5 s 静默期内、或首连遮罩盖着 */
    Hidden,

    /** 已连接、Core 即将重启：「服务即将重启…」（由 restarting 推送，不看时间） */
    RestartSoon,

    /** 计划内重启窗口内（CONN_UPGRADE_MS）：「Familiar 正在升级，马上回来」 */
    Upgrading,

    /** 没联网 */
    Offline,

    /** Core 明确拒绝（登录失效 / 换了 Core）：说重新登录，不说连不上 */
    Rejected,

    /** 暂时连不上：给「详情」「立即重试」 */
    Unreachable,

    /** 从没连上过：正在连接… */
    Connecting,

    /** 连上过又断：正在重新连接… */
    Reconnecting,
}

/** 这次断线已经等了多少毫秒（墙上时钟减 CoreClient.downSince；连着时为 0）。原来是 `System.currentTimeMillis() - since`，语义不变。 */
fun connBannerWaited(sinceMs: Long, nowMs: Long): Long =
    if (sinceMs <= 0L) 0L else (nowMs - sinceMs).coerceAtLeast(0L)

/** 所有会让横幅变样的时长门槛（升序）：5 s 静默期结束、30 s 连不上、300 s 升级期结束。改门槛时只改 ConnBanner.kt 的常量。 */
private val CONN_BANNER_STEPS = longArrayOf(CONN_QUIET_MS, CONN_UNREACHABLE_MS, CONN_UPGRADE_MS)

/** 这一刻横幅的档位（ui/ConnBanner.kt 判断顺序的纯模型）。[restarting] 只在 [Restart.Now] 且没过升级期时改档；Soon 只管已连接那条。 */
fun connBannerStage(conn: ConnState, waitedMs: Long, everUp: Boolean, online: Boolean, restarting: Restart?): ConnBannerStage = when {
    conn is ConnState.Connected -> if (restarting != null) ConnBannerStage.RestartSoon else ConnBannerStage.Hidden
    // 计划内重启断开的这段（CONN_UPGRADE_MS 内）不算连不上
    restarting == Restart.Now && waitedMs < CONN_UPGRADE_MS -> ConnBannerStage.Upgrading
    !online -> ConnBannerStage.Offline
    // 5 s 内连上不显示（公网入口连一次要 2–4 s）
    waitedMs < CONN_QUIET_MS -> ConnBannerStage.Hidden
    // Core 明确拒绝：不是「连不上」（connRejected 里的 ConnIssue.Rejected 由 Core 推送，不看时间）
    conn is ConnState.AuthFailed -> ConnBannerStage.Rejected
    connUnreachable(conn, waitedMs) -> ConnBannerStage.Unreachable
    !everUp -> ConnBannerStage.Connecting
    else -> ConnBannerStage.Reconnecting
}

/** 下一次横幅会变样的时刻还差多少毫秒；null = 这个状态下时间再走也不会变（调用方别再定时醒）。
 *  按门槛扫，只有跨过某个门槛后档位真的换了才算——所以每次醒来都对应一次可见变化，别的秒数不重组。 */
fun connBannerNextWakeMs(waitedMs: Long, conn: ConnState, everUp: Boolean, online: Boolean, restarting: Restart?): Long? {
    val here = connBannerStage(conn, waitedMs, everUp, online, restarting)
    for (step in CONN_BANNER_STEPS) {
        if (step <= waitedMs) continue
        if (connBannerStage(conn, step, everUp, online, restarting) != here) return step - waitedMs
    }
    return null
}
