package dev.yoli.pam.adb

import kotlinx.coroutines.CancellationException

/**
 * 找配对窗口的端口并配对，用户从不填端口。按顺序试，哪个配成就停：已知端口（无障碍读到的、mDNS 刚找到的）、mDNS 现查、扫本机端口。
 * 配对码不对（WRONG_CODE）说明端口找对了，直接抛给调用方；别的错换下一个候选；扫出来的端口失败不算数（多半是别的服务），全都不行按没找到处理。扫出来的端口没核对协议，所以每个只给 [probeTimeoutMs] 的握手时间。
 */
class AdbPairPort(
    private val finder: AdbServiceFinder,
    private val scan: suspend (Set<Int>) -> List<Int>,
    private val mdnsTimeoutMs: Long = 3_000,
    private val probeTimeoutMs: Int = 4_000,
) {
    suspend fun <T> pair(known: Int?, attempt: suspend (port: Int, timeoutMs: Int) -> T): T {
        val tried = HashSet<Int>()
        var last: AdbPairingException? = null
        val sources: List<suspend () -> List<Int>> = listOf(
            { listOfNotNull(known) },
            { finder.findPorts(AdbServiceTypes.PAIRING, mdnsTimeoutMs) },
            { scan(tried.toSet()) },
        )
        for ((i, source) in sources.withIndex()) {
            val ports = try {
                source()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                emptyList()
            }
            for (port in ports) {
                if (port !in 1..65535 || !tried.add(port)) continue
                try {
                    return attempt(port, if (i == 2) probeTimeoutMs else FULL_TIMEOUT_MS)
                } catch (e: AdbPairingException) {
                    if (e.reason == AdbPairingException.Reason.WRONG_CODE) throw e
                    if (i < 2) last = e
                }
            }
        }
        throw last ?: AdbPairingException(AdbPairingException.Reason.NOT_FOUND, "no pairing port found")
    }

    private companion object {
        const val FULL_TIMEOUT_MS = 15_000
    }
}
