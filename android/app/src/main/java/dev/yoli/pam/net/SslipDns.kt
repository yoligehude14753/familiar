// sslip.io 地址（如 core.203-0-113-7.sslip.io）本地直接解析出 IP，不查 sslip.io 的海外 DNS（国内常超时）；其他域名走系统 DNS。
// 用法：OkHttpClient.Builder().dns(SslipDns)
package dev.yoli.pam.net

import okhttp3.Dns
import java.net.InetAddress

object SslipDns : Dns {
    private val re = Regex("""(?:^|\.)(\d{1,3})-(\d{1,3})-(\d{1,3})-(\d{1,3})\.sslip\.io$""")

    override fun lookup(hostname: String): List<InetAddress> {
        val m = re.find(hostname.lowercase()) ?: return Dns.SYSTEM.lookup(hostname)
        val b = m.groupValues.drop(1).map { it.toInt() }
        if (b.any { it > 255 }) return Dns.SYSTEM.lookup(hostname)
        return listOf(InetAddress.getByAddress(hostname, ByteArray(4) { b[it].toByte() }))
    }
}
