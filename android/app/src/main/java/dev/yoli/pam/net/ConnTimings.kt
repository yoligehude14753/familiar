// 连接时序常量与几个纯判断（三端同一组：web net.ts NET / helloTimeoutFor / raceAlternate、macOS ConnTimings.swift）。
// 2026-11-16 国内手机 / 办公室出口到中继和 Cloudflare 入口的实测：TLS 握手 p90 约 6 s、WS 升级 p90 约 7.7 s、health 成功率约 70%——
// 慢但能通的占相当一部分，15 s 的上限把它们砍掉；卡死的线路又不该白等。所以上限放长到 20 s，同时首选入口 1.5 s 还没握手成功就并发起第二条入口（happy eyeballs），
// 先 hello_ok 的为准、另一条取消：放长上限救「慢但能通」，并发第二条保证卡死的不多等。
// 以前三端各写各的：Android 一律 15 s、web 6 / 12 / 15 / 20 s、macOS 15 / 20 / 25 s。
// 纯 Kotlin，单测 net/ConnTimingsTest.kt。
package dev.yoli.pam.net

object ConnTimings {
    /** 连一条入口，从开连接到 hello_ok 的上限（局域网以外一律这个值，含中继、tailnet、国内明文公网入口） */
    const val HELLO_MS = 20_000L
    /** 局域网（http 私网地址 / 本机）：正常 < 0.1 s，连不上就该尽快换下一条 */
    const val HELLO_LAN_MS = 6_000L
    /** 首选入口这么久还没握手成功，并发起下一条入口；先 hello_ok 的为准，其余取消 */
    const val RACE_DELAY_MS = 1_500L
    /** 重连退避：封顶 15 s、抖动最多缩短 25%（proto/Backoff.kt） */
    const val BACKOFF_MAX_MS = 15_000L
    const val BACKOFF_JITTER = 0.25

    /** [base] 这条入口等 hello_ok 多久；[cap] = 调用方（测试）压低的总上限 */
    fun helloMs(base: String?, cap: Long = HELLO_MS): Long {
        val lan = base != null && AuthApi.urlKind(base).let { it == "lan" || it == "local" }
        return minOf(cap, if (lan) HELLO_LAN_MS else HELLO_MS)
    }

    /**
     * 默认网络的能力变了（onCapabilitiesChanged）要不要立刻重连一次：只有「刚刚通过验证」（能上外网了：Wi-Fi 认证完、蜂窝数据恢复、VPN 起来）
     * 且这时没连着才算——onAvailable 在网络刚连上、还没验证时就来了，那一次重连多半白跑；验证通过的这一刻才是能通的时候。
     * prevValidated：上一次回调里的验证状态（没有记录 = null，不算「刚刚通过」，由 onAvailable 管）。
     */
    fun kickOnValidated(prevValidated: Boolean?, validated: Boolean, connected: Boolean): Boolean =
        prevValidated == false && validated && !connected

    /** 本机 IPv4 地址集合变了（两次都有地址才算：没地址是断网，由 onLost 管）；[prev] null = 还没记录 */
    fun addressChanged(prev: List<String>?, now: List<String>): Boolean =
        prev != null && prev.isNotEmpty() && now.isNotEmpty() && prev.sorted() != now.sorted()
}
